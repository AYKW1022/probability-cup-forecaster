"""Import pre-match soccer prices from The Odds API v4."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import json
import math
import re
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .data import Bundle, DataError, Record, choose_snapshot, parse_utc, validate_bundle


API_HOST = "https://api.the-odds-api.com"
PROVIDER = "the-odds-api"
KICKOFF_TOLERANCE = timedelta(minutes=30)


def fetch_odds(sport_key: str, regions: str, api_key: str) -> object:
    """Get live and upcoming prices from a soccer league using a read-only request."""
    if not re.fullmatch(r"soccer_[a-z0-9_]+", sport_key):
        raise DataError("The Odds API sport key must identify a soccer league.")
    region_codes = [code.strip() for code in regions.split(",")]
    if any(not re.fullmatch(r"[a-z][a-z0-9]*", code) for code in region_codes):
        raise DataError("The Odds API regions must be comma-separated region codes.")
    if not api_key.strip() or "\n" in api_key or "\r" in api_key:
        raise DataError("Set a valid The Odds API key.")

    query = urlencode({
        "regions": ",".join(region_codes),
        "markets": "h2h,totals",
        "oddsFormat": "decimal",
        "dateFormat": "iso",
    })
    request = Request(f"{API_HOST}/v4/sports/{sport_key}/odds/?{query}",
                      headers={"Accept": "application/json"})
    # Keep the key out of URLs and avoid forwarding it if a redirect occurs.
    request.add_unredirected_header("X-Api-Key", api_key.strip())
    try:
        with urlopen(request, timeout=20) as response:
            return json.load(response)
    except HTTPError as error:
        error.close()
        raise DataError(f"The Odds API returned HTTP {error.code}.") from None
    except OSError:
        raise DataError("Could not reach The Odds API.") from None
    except (UnicodeError, ValueError):
        raise DataError("The Odds API response was not valid JSON.") from None


def import_odds(
    bundle: Bundle,
    response: object,
    *,
    captured_at: datetime,
) -> tuple[Bundle, int]:
    """Append full pre-kickoff snapshots containing new bookmaker prices."""
    if captured_at.utcoffset() is None:
        raise DataError("Odds capture time must include a time zone.")
    if not isinstance(response, list):
        raise DataError("The Odds API capture must be an event array.")

    events: dict[tuple[str, str], list[tuple[datetime, Record]]] = defaultdict(list)
    for event in _objects(response):
        sport_key = event.get("sport_key")
        if isinstance(sport_key, str) and not sport_key.startswith("soccer_"):
            continue
        home, away = _normalized(event.get("home_team")), _normalized(event.get("away_team"))
        kickoff = _time(event.get("commence_time"))
        if home and away and home != away and kickoff is not None:
            events[home, away].append((kickoff, event))

    questions_by_fixture: dict[str, list[Record]] = defaultdict(list)
    for question in bundle.questions:
        questions_by_fixture[question["fixture_id"]].append(question)

    fixture_matches = {}
    for fixture in bundle.fixtures:
        kickoff = parse_utc(fixture["kickoff"])
        if captured_at >= kickoff:
            continue
        home = _normalized(fixture.get("odds_home", fixture["home"]))
        away = _normalized(fixture.get("odds_away", fixture["away"]))
        matches = [
            (event_time, event)
            for event_time, event in events[home, away]
            if abs(event_time - kickoff) <= KICKOFF_TOLERANCE
        ]
        if len(matches) != 1:
            continue
        event_time, event = matches[0]
        if captured_at >= event_time:
            continue
        fixture_matches[fixture["id"]] = event

    # A duplicated fixture in the schedule must not inherit the same event.
    match_counts = Counter(id(event) for event in fixture_matches.values())
    snapshots = list(bundle.snapshots)
    additions = 0
    for fixture_id, event in fixture_matches.items():
        if match_counts[id(event)] != 1:
            continue
        prior = choose_snapshot(bundle, fixture_id, captured_at) or {}
        quotes = _event_quotes(event, questions_by_fixture[fixture_id], captured_at)
        merged, added = _merge_quotes(prior.get("markets", []), quotes)
        if not added:
            continue
        snapshot = {key: value for key, value in prior.items() if key != "id"}
        snapshot.update(
            fixture_id=fixture_id,
            as_of=captured_at.astimezone(timezone.utc).isoformat(),
            markets=merged,
        )
        snapshots.append(snapshot)
        additions += added

    if not additions:
        return bundle, 0

    updated = validate_bundle({
        "fixtures": list(bundle.fixtures),
        "questions": list(bundle.questions),
        "snapshots": snapshots,
    })
    return updated, additions


def _event_quotes(event: Record, questions: list[Record], captured_at: datetime) -> list[Record]:
    quotes = []
    for bookmaker in _objects(event.get("bookmakers")):
        book_key = _normalized(bookmaker.get("key"))
        if not book_key:
            continue
        title = bookmaker.get("title")
        source = title.strip() if isinstance(title, str) and title.strip() else book_key
        source_kind = "sportsbook"
        if book_key == "pinnacle":
            source_kind = "sharp"
        elif book_key.startswith("betfair_ex") or "exchange" in source.casefold():
            source_kind = "exchange"
        for market in _objects(bookmaker.get("markets")):
            timestamp = _time(market.get("last_update", bookmaker.get("last_update")))
            if timestamp is None or timestamp > captured_at:
                continue
            key = market.get("key")
            if key == "h2h":
                prices = _exact_prices(market.get("outcomes"), {
                    _normalized(event["home_team"]): "home",
                    "draw": "draw",
                    _normalized(event["away_team"]): "away",
                })
                market_key = "match_result"
            elif key == "totals":
                outcomes = [row for row in _objects(market.get("outcomes")) if row.get("point") == 2.5]
                prices = _exact_prices(outcomes, {"over": "over", "under": "under"})
                market_key = "total_goals_2_5"
            else:
                continue
            if prices is None:
                continue

            common = {
                "provider": PROVIDER,
                "provider_book": book_key,
                "provider_market": market_key,
                "source": source,
                "source_kind": source_kind,
                "as_of": timestamp.isoformat(),
                "period": "regulation",
                "odds_format": "decimal",
                "prices": prices,
            }
            quotes.append({**common, "market_key": market_key})
            for question in questions:
                target = _target_outcome(question, market_key)
                if target is not None:
                    quotes.append({**common, "question_id": question["id"], "outcome": target})
    return quotes


def _target_outcome(question: Record, market_key: str) -> str | None:
    if question.get("settlement", "confirmed") != "confirmed":
        return None
    if question.get("period", "regulation") != "regulation":
        return None
    if market_key == "match_result" and question["kind"] == "match_result":
        outcome = question.get("outcome")
        return outcome if outcome in ("home", "draw", "away") else None
    if market_key != "total_goals_2_5" or question["kind"] != "total_goals":
        return None
    if question.get("side", "total") != "total" or type(question.get("threshold")) is not int:
        return None
    threshold = question["threshold"]
    direction = question.get("direction", "at_least")
    if direction == "at_least" and threshold == 3:
        return "over"
    if direction == "at_most" and threshold == 2:
        return "under"
    return None


def _exact_prices(outcomes: object, labels: dict[str, str]) -> dict[str, float] | None:
    rows = _objects(outcomes)
    if len(rows) != len(labels) or (isinstance(outcomes, list) and len(rows) != len(outcomes)):
        return None
    prices = {}
    for row in rows:
        label = labels.get(_normalized(row.get("name")))
        price = row.get("price")
        if label is None or label in prices or type(price) not in (int, float):
            return None
        try:
            if price <= 1 or not math.isfinite(price):
                return None
        except OverflowError:
            return None
        prices[label] = float(price)
    return prices


def _merge_quotes(existing: list[Record], candidates: list[Record]) -> tuple[list[Record], int]:
    current = {}
    for quote in existing:
        key = _quote_key(quote)
        if key is not None:
            timestamp = parse_utc(quote["as_of"])
            if key not in current or timestamp > current[key]:
                current[key] = timestamp

    updates = {}
    disputed = set()
    for quote in candidates:
        key = _quote_key(quote)
        if key is None:
            continue
        timestamp = parse_utc(quote["as_of"])
        if key in current and timestamp <= current[key]:
            continue
        prior = updates.get(key)
        if prior is None or timestamp > prior[0]:
            updates[key] = timestamp, quote
            disputed.discard(key)
        elif timestamp == prior[0] and prior[1]["prices"] != quote["prices"]:
            disputed.add(key)

    updates = {key: pair[1] for key, pair in updates.items() if key not in disputed}
    kept = [quote for quote in existing if _quote_key(quote) not in updates]
    return kept + list(updates.values()), len(updates)


def _quote_key(quote: Record) -> tuple[str, str, str | None] | None:
    book = quote.get("provider_book")
    market = quote.get("provider_market")
    if quote.get("provider") != PROVIDER or not isinstance(book, str) or not isinstance(market, str):
        return None
    return book, market, quote.get("question_id")


def _normalized(value: object) -> str:
    return value.strip().casefold() if isinstance(value, str) else ""


def _time(value: object) -> datetime | None:
    if isinstance(value, str):
        try:
            return parse_utc(value)
        except DataError:
            pass
    return None


def _objects(value: object) -> list[Record]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []
