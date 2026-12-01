"""Command-line entry point for the forecasting workflow."""

import argparse
from dataclasses import asdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys

from .data import DataError, choose_snapshot, load_bundle, parse_utc, validate_bundle
from .engine import forecast_cards
from .evaluation import evaluate, load_results
from .odds_api import fetch_odds, import_odds
from .reporting import write_cards
from .research import make_brief
from .schedule import from_schedule


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Price a football question board and keep the evidence.")
    commands = parser.add_subparsers(dest="command", required=True)

    forecast = commands.add_parser("forecast", help="Price one fixture or the entire schedule.")
    _add_forecast_arguments(forecast)
    forecast.add_argument("--out", required=True, type=Path, help="New forecast output folder.")

    replay = commands.add_parser("replay", help="Score archived forecasts against settled outcomes.")
    _add_forecast_arguments(replay)
    replay.add_argument("--outcomes", required=True, type=Path)
    replay.add_argument("--out", type=Path, help="JSON report path. Defaults to stdout.")

    brief = commands.add_parser("brief", help="Prepare an independent research brief for one fixture.")
    _add_input(brief)
    brief.add_argument("--fixture", required=True)
    brief.add_argument("--as-of", type=parse_utc)
    brief.add_argument("--out", type=Path, help="Markdown output path. Defaults to stdout.")

    reviews = commands.add_parser("add-reviews", help="Add reviewed forecasts to a new evidence snapshot.")
    _add_input(reviews)
    reviews.add_argument("--fixture", required=True)
    reviews.add_argument("--file", required=True, type=Path, help="JSON array of reviewer assessments.")
    reviews.add_argument("--captured-at", required=True, type=parse_utc)
    reviews.add_argument("--out", required=True, type=Path, help="New bundle file.")

    odds = commands.add_parser("import-odds", help="Add Odds API match-winner and goal-total prices.")
    _add_input(odds)
    source = odds.add_mutually_exclusive_group(required=True)
    source.add_argument("--response", type=Path, help="Previously captured Odds API response JSON.")
    source.add_argument("--sport-key", help="Fetch an active league from The Odds API.")
    odds.add_argument("--regions", default="uk,eu", help="Odds API region codes for a live request.")
    odds.add_argument("--captured-at", type=parse_utc, help="Capture timestamp for a saved response.")
    odds.add_argument("--out", required=True, type=Path, help="New bundle file.")

    starter = commands.add_parser("from-schedule", help="Build a bundle and six core questions per fixture.")
    starter.add_argument("--schedule", required=True, type=Path, help="CSV with the fixture list.")
    starter.add_argument("--captured-at", type=parse_utc, help="Timestamp of any optional xG and Elo ratings.")
    starter.add_argument("--out", required=True, type=Path, help="New bundle file.")
    return parser


def _add_input(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--input", required=True, type=Path, help="Fixture, question, and evidence bundle.")


def _add_forecast_arguments(parser: argparse.ArgumentParser) -> None:
    _add_input(parser)
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--all", action="store_true", help="Process every fixture.")
    selection.add_argument("--fixture", help="Process one fixture ID.")
    parser.add_argument("--stage", choices=("latest", "pre_lineup", "lineups"), default="latest")
    parser.add_argument("--as-of", type=parse_utc, help="Optional timestamp to cap every fixture cutoff.")
    parser.add_argument("--minutes-before-kickoff", type=int, default=0)


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "from-schedule":
            bundle = from_schedule(args.schedule, args.captured_at)
            _write_text(args.out, _json_text(asdict(bundle)))
            print(f"Added {len(bundle.fixtures)} fixtures and {len(bundle.questions)} questions · {args.out}")
            return 0
        bundle = load_bundle(args.input)
        if args.command == "add-reviews":
            _add_reviews(args, bundle)
        elif args.command == "import-odds":
            _import_odds(args, bundle)
        elif args.command == "brief":
            (card,) = forecast_cards(
                bundle, fixture_id=args.fixture, as_of=args.as_of or datetime.now(timezone.utc),
            )
            _write_text(args.out, make_brief(card))
        else:
            as_of = args.as_of
            if as_of is None and args.command == "forecast":
                as_of = datetime.now(timezone.utc)
            cards = forecast_cards(
                bundle, fixture_id=args.fixture, as_of=as_of, stage=args.stage,
                minutes_before_kickoff=args.minutes_before_kickoff,
            )
            if args.command == "replay":
                report = evaluate(cards, load_results(args.outcomes))
                _write_text(args.out, _json_text(report))
            else:
                write_cards(cards, args.out)
                count = sum(row.status == "forecast" for card in cards for row in card.forecasts)
                print(f"{len(cards)} fixture cards · {count} priced questions · {args.out / 'report.md'}")
    except (DataError, OSError, UnicodeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


def _read_json(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (ValueError, OSError, UnicodeError) as error:
        raise DataError(f"could not read {path}: {error}") from error


def _add_reviews(args, bundle) -> None:
    fixture = next((item for item in bundle.fixtures if item["id"] == args.fixture), None)
    if fixture is None:
        raise DataError(f"unknown fixture {args.fixture!r}")
    if args.captured_at >= parse_utc(fixture["kickoff"]):
        raise DataError("review snapshots must be captured before kickoff")
    reviews = _read_json(args.file)
    if not isinstance(reviews, list):
        raise DataError("review file must contain a JSON array")
    previous = choose_snapshot(bundle, args.fixture, args.captured_at) or {}
    snapshot = {
        "fixture_id": args.fixture,
        "as_of": args.captured_at.isoformat(),
        "stage": previous.get("stage", "pre_lineup"),
        "markets": list(previous.get("markets", [])),
        "model": previous.get("model", {}),
        "research": [*previous.get("research", []), *reviews],
    }
    document = asdict(bundle)
    document = {key: list(rows) for key, rows in document.items()}
    document["snapshots"].append(snapshot)
    updated = validate_bundle(document)
    _write_text(args.out, _json_text(asdict(updated)))
    print(f"Added {len(reviews)} reviews · {args.out}")


def _import_odds(args, bundle) -> None:
    if args.response:
        if args.captured_at is None:
            raise DataError("--captured-at is required with --response")
        response = _read_json(args.response)
        captured_at = args.captured_at
    else:
        if args.captured_at is not None:
            raise DataError("a live capture is timestamped when the response arrives")
        api_key = os.getenv("ODDS_API_KEY")
        if not api_key:
            raise DataError("set ODDS_API_KEY to fetch live odds")
        response = fetch_odds(args.sport_key, args.regions, api_key)
        captured_at = datetime.now(timezone.utc)
    updated, added = import_odds(bundle, response, captured_at=captured_at)
    _write_text(args.out, _json_text(asdict(updated)))
    print(f"Added {added} quotes · {args.out}")


def _json_text(document: object) -> str:
    try:
        return json.dumps(document, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    except ValueError as error:
        raise DataError("output contains a non-finite value") from error


def _write_text(path: Path | None, content: str) -> None:
    if path is None:
        print(content, end="")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as output:
        output.write(content)


if __name__ == "__main__":
    raise SystemExit(main())
