"""Translate observable, timestamped market odds into fair probability anchors."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from math import isfinite
from statistics import median
from typing import Any

from .data import DataError, parse_utc
from .models import MAX_COUNT_RATE, count_tail


@dataclass(frozen=True)
class MarketEstimate:
    probability: float
    reason: str
    sources: tuple[str, ...]
    notes: tuple[str, ...] = ()
    kind: str = "market_direct"
    spread: float = 0.0
    source_count: int = 1


@dataclass(frozen=True)
class _Price:
    values: dict[str, float]
    source: str
    source_group: str
    observed_at: datetime
    weight: float
    age_hours: float
    note: str = ""


PAIRED_OUTCOMES = ({"yes", "no"}, {"over", "under"})
RESULT_OUTCOMES = {"home", "draw", "away"}
SOURCE_WEIGHTS = {"sharp": 1.5, "exchange": 1.3, "prediction_market": 0.8}
BOOK_WEIGHTS = {"pinnacle": 1.6, "betfair": 1.6, "betfair exchange": 1.6}
QUOTE_HALF_LIFE_HOURS = 48.0


def parse_timestamp(value: object) -> datetime | None:
    """Return a UTC timestamp, rejecting values without an explicit offset."""
    if isinstance(value, str):
        try:
            return parse_utc(value)
        except DataError:
            return None
    if not isinstance(value, datetime) or value.utcoffset() is None:
        return None
    try:
        return value.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def _number(value: object) -> float | None:
    if not isinstance(value, (int, float, str)) or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if isfinite(number) else None


def fair_prices(prices: Mapping[str, Any], odds_format: str = "decimal") -> dict[str, float] | None:
    """Proportionally remove the margin from prices on an exhaustive market.

    Callers establish exhaustiveness before using this function. Probability
    quotes are normalized the same way as two-sided exchange prices.
    """
    if not isinstance(prices, Mapping) or len(prices) < 2:
        return None
    if not isinstance(odds_format, str):
        return None
    odds_format = odds_format.casefold()
    implied = {}
    for label, value in prices.items():
        if not isinstance(label, str) or label in implied:
            return None
        number = _number(value)
        if number is None:
            return None
        if odds_format == "decimal" and number > 1:
            probability = 1 / number
        elif odds_format == "american" and abs(number) >= 100:
            if number > 0:
                probability = 100 / (number + 100)
            else:
                probability = abs(number) / (abs(number) + 100)
        elif odds_format == "probability" and 0 < number < 1:
            probability = number
        else:
            return None
        implied[label] = probability
    total = sum(implied.values())
    return {label: probability / total for label, probability in implied.items()}


def _prices(quote: Mapping[str, Any]) -> dict[str, float] | None:
    if quote.get("exhaustive") is False or quote.get("push_possible") is True:
        return None
    return fair_prices(quote.get("prices", {}), quote.get("odds_format", "decimal"))


def _price_at_cutoff(
    quote: Mapping[str, Any], as_of: datetime, values: dict[str, float], note: str = ""
) -> _Price | None:
    observed_at = parse_timestamp(quote.get("as_of"))
    source = quote.get("source")
    if observed_at is None or observed_at > as_of or not isinstance(source, str) or not source.strip():
        return None
    source = source.strip()
    source_group = str(quote.get("source_group") or source).strip().casefold()
    base_weight = BOOK_WEIGHTS.get(
        source.casefold(),
        SOURCE_WEIGHTS.get(str(quote.get("source_kind", "")).casefold(), 1.0),
    )
    hours_old = (as_of - observed_at).total_seconds() / 3600
    weight = base_weight * 2 ** (-hours_old / QUOTE_HALF_LIFE_HOURS)
    reference = quote.get("reference")
    if isinstance(reference, str) and reference.strip():
        source = f"{source} ({reference.strip()})"
    return _Price(values, source, source_group, observed_at, weight, hours_old, note)


def _latest_by_source(prices: Sequence[_Price]) -> list[_Price]:
    latest: dict[str, _Price] = {}
    for price in prices:
        prior = latest.get(price.source_group)
        if prior is None or price.observed_at > prior.observed_at:
            latest[price.source_group] = price
    return list(latest.values())


def _remove_outliers(prices: list[_Price]) -> tuple[list[_Price], int]:
    if len(prices) < 3:
        return prices, 0
    keys = prices[0].values
    centers = {key: median(price.values[key] for price in prices) for key in keys}
    distances = [max(abs(price.values[key] - centers[key]) for key in keys) for price in prices]
    tolerance = max(0.08, 3 * median(distances))
    kept = [price for price, distance in zip(prices, distances) if distance <= tolerance]
    return kept, len(prices) - len(kept)


def _average(prices: Sequence[_Price]) -> dict[str, float]:
    total = sum(price.weight for price in prices)
    if total == 0:
        # This can occur only when every snapshot is far older than the half-life.
        return {key: sum(price.values[key] for price in prices) / len(prices)
                for key in prices[0].values}
    return {key: sum(price.values[key] * price.weight for price in prices) / total
            for key in prices[0].values}


def _matches_event(question: Mapping[str, Any], quote: Mapping[str, Any]) -> bool:
    kind = question.get("kind")
    period = question.get("period", "regulation")
    market_key = quote.get("market_key")
    if market_key == "match_result" and (kind != "match_result" or period != "regulation"):
        return False
    if market_key == "total_goals_2_5":
        threshold = (question.get("direction", "at_least"), question.get("threshold"))
        if kind != "total_goals" or period != "regulation" or threshold not in (
            ("at_least", 3), ("at_most", 2),
        ):
            return False
    defaults = {"period": "regulation", "side": "total"}
    keys = ("period", "side", "event", "player_id", "include_blocked")
    for key in keys:
        if key in quote and quote[key] != question.get(key, defaults.get(key)):
            return False
    return True


def _direct(
    question: Mapping[str, Any], quote: Mapping[str, Any], values: Mapping[str, float]
) -> tuple[float | None, str]:
    keys = set(values)
    if keys not in (*PAIRED_OUTCOMES, RESULT_OUTCOMES) and quote.get("exhaustive") is not True:
        return None, ""
    threshold = question.get("threshold")
    direction = question.get("direction", "at_least")
    if keys == {"over", "under"} and direction == "at_most" and type(threshold) is int:
        threshold += 1
    if "threshold" in quote and quote["threshold"] != threshold:
        return None, ""
    if "direction" in quote and quote["direction"] != direction:
        return None, ""
    target = quote.get("outcome")
    if keys == RESULT_OUTCOMES:
        if question.get("kind") == "advance":
            return None, ""
        if question.get("kind") == "match_result":
            expected = question.get("outcome")
            if target is not None and target != expected:
                return None, ""
            target = expected
    if keys == {"over", "under"}:
        expected = "under" if direction == "at_most" else "over"
        if target is not None and target != expected:
            return None, ""
        target = expected
    if target is None:
        if keys == {"yes", "no"}:
            target = "yes"
        else:
            target = question.get("outcome", question.get("side"))
    return (values.get(target), "") if isinstance(target, str) else (None, "")


def _adjacent(
    question: Mapping[str, Any], quote: Mapping[str, Any], values: Mapping[str, float]
) -> tuple[float | None, str]:
    # For an O/U 4.5 price, the quoted over threshold is five. The model
    # recovers the rate from that tail and reprices the requested threshold.
    quoted = quote.get("threshold")
    requested = question.get("threshold")
    if set(values) != {"over", "under"}:
        return None, ""
    if type(quoted) is not int or type(requested) is not int or not 1 <= quoted <= MAX_COUNT_RATE:
        return None, ""
    direction = question.get("direction", "at_least")
    if direction not in ("at_least", "at_most") or not 0 <= requested <= MAX_COUNT_RATE:
        return None, ""
    raw_dispersion = quote.get("dispersion")
    dispersion = _number(raw_dispersion)
    if raw_dispersion is not None and dispersion is None:
        return None, ""
    target = values["over"]
    lower, upper = 0.0, float(MAX_COUNT_RATE)
    try:
        highest_tail = count_tail(upper, quoted, dispersion)
    except ValueError:
        return None, ""
    if highest_tail < target:
        return None, ""
    for _ in range(36):
        mean = (lower + upper) / 2
        if count_tail(mean, quoted, dispersion) < target:
            lower = mean
        else:
            upper = mean
    mean = (lower + upper) / 2
    name = "negative binomial" if dispersion is not None else "Poisson"
    if direction == "at_most":
        probability = 1 - count_tail(mean, requested + 1, dispersion)
    else:
        probability = count_tail(mean, requested, dispersion)
    return probability, f"Translated the quoted {quoted}+ threshold with a {name} count model."


def _timing(
    question: Mapping[str, Any], quote: Mapping[str, Any], values: Mapping[str, float]
) -> tuple[float | None, str]:
    if question.get("kind") != "first_goal_before":
        return None, ""
    minute = _number(question.get("minute", question.get("end_minute")))
    bands = quote.get("bands")
    if not isinstance(bands, Mapping) or set(bands) != set(values) or minute is None or not 0 <= minute <= 90:
        return None, ""
    intervals = []
    no_event = 0
    for label, band in bands.items():
        if band is None:
            no_event += 1
            continue
        if not isinstance(band, (list, tuple)) or len(band) != 2:
            return None, ""
        start, end = map(_number, band)
        if start is None or end is None or end <= start:
            return None, ""
        intervals.append((start, end, values[label]))
    if not intervals or no_event != 1:
        return None, ""
    last_end = 0.0
    probability = 0.0
    for start, end, mass in sorted(intervals):
        if start != last_end:
            return None, ""
        fraction = min(1.0, max(0.0, (minute - start) / (end - start)))
        probability += mass * fraction
        last_end = end
    if last_end != 90:
        return None, ""
    return probability, "Normalized the first-goal time bands and interpolated within the cutoff band."


def market_baseline(
    question: Mapping[str, Any], quotes: Sequence[Mapping[str, Any]], as_of: datetime
) -> MarketEstimate | None:
    """Prefer a fair direct market, then a timing or adjacent-line proxy."""
    cutoff = parse_timestamp(as_of)
    if cutoff is None or not isinstance(question.get("id"), str):
        return None
    candidates: dict[str, list[_Price]] = {"direct": [], "timing": [], "adjacent": []}
    pricing = {"direct": _direct, "timing": _timing, "adjacent": _adjacent}
    for quote in quotes:
        if quote.get("question_id") != question["id"] or not _matches_event(question, quote):
            continue
        relation = quote.get("relation", "direct")
        if not isinstance(relation, str) or relation not in pricing:
            continue
        values = _prices(quote)
        if values is None:
            continue
        probability, note = pricing[relation](question, quote, values)
        if probability is None:
            continue
        price = _price_at_cutoff(quote, cutoff, {"yes": probability}, note)
        if price is not None:
            candidates[relation].append(price)

    for relation, prices in candidates.items():
        if not prices:
            continue
        unique = _latest_by_source(prices)
        kept, excluded = _remove_outliers(unique)
        notes = list(dict.fromkeys(price.note for price in kept if price.note))
        if excluded:
            notes.append(f"Excluded {excluded} outlying market quote(s).")
        if any(price.age_hours >= 48 for price in kept):
            notes.append("One or more market quotes were at least 48 hours old and downweighted.")
        samples = [price.values["yes"] for price in kept]
        answer = _average(kept)["yes"]
        adjective = "direct" if relation == "direct" else f"{relation} proxy"
        reason = f"De-vigged {adjective} market prices from {len(kept)} independent source(s)."
        return MarketEstimate(
            probability=answer,
            reason=reason,
            sources=tuple(price.source for price in kept),
            notes=tuple(notes),
            kind=f"market_{relation}",
            spread=max(samples) - min(samples),
            source_count=len(kept),
        )
    return None


def goal_anchors(quotes: Sequence[Mapping[str, Any]], as_of: datetime) -> dict[str, float]:
    """Return coherent fair 1X2 and over-2.5 probabilities for regulation."""
    cutoff = parse_timestamp(as_of)
    if cutoff is None:
        return {}
    result_prices = []
    totals_prices = []
    for quote in quotes:
        if quote.get("period", "regulation") != "regulation" or quote.get("relation", "direct") != "direct":
            continue
        key = quote.get("market_key")
        if key not in ("match_result", "total_goals_2_5"):
            continue
        values = _prices(quote)
        if values is None:
            continue
        if key == "match_result" and set(values) == RESULT_OUTCOMES:
            output = {"home_win": values["home"], "draw": values["draw"], "away_win": values["away"]}
            bucket = result_prices
        elif key == "total_goals_2_5" and set(values) in PAIRED_OUTCOMES:
            # An under-2.5 yes/no market must label "no" as the over outcome.
            outcome = quote.get("over_outcome", "over" if "over" in values else "yes")
            if not isinstance(outcome, str) or outcome not in values:
                continue
            output = {"over_2_5": values[outcome]}
            bucket = totals_prices
        else:
            continue
        price = _price_at_cutoff(quote, cutoff, output)
        if price is not None:
            bucket.append(price)
    combined = {}
    for prices in (result_prices, totals_prices):
        if prices:
            combined.update(_average(_remove_outliers(_latest_by_source(prices))[0]))
    return combined
