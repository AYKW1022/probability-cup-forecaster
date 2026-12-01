"""Write portable forecast cards and the audit records behind them."""

import csv
from dataclasses import asdict
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from .data import DataError
from .engine import FixtureCard


FORECAST_FIELDS = (
    "fixture_id", "question_id", "question", "category", "kind", "cutoff",
    "snapshot_time", "forecast_stage", "p_yes", "baseline", "baseline_kind",
    "market_probability", "model_probability", "model_only_probability", "confidence", "status", "reason",
)
COVERAGE_FIELDS = (
    "fixture_id", "kickoff", "snapshot_time", "questions", "unopened_questions",
    "forecasts", "needs_review", "status",
)


def write_cards(cards: tuple[FixtureCard, ...], destination: Path) -> None:
    """Publish every file from the same run or leave the previous run intact."""
    destination = destination.resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent, prefix=".cup-forecast-") as temp:
        pending = Path(temp) / "run"
        pending.mkdir()
        lines = ["# Forecast cards", ""]
        covered = sum(row.status == "forecast" for card in cards for row in card.forecasts)
        total = sum(len(card.forecasts) for card in cards)
        lines.extend([f"{len(cards)} fixtures · {covered} of {total} questions priced", ""])
        with (
            (pending / "forecasts.csv").open("w", encoding="utf-8", newline="") as forecasts,
            (pending / "coverage.csv").open("w", encoding="utf-8", newline="") as coverage,
            (pending / "audit.jsonl").open("w", encoding="utf-8") as audit,
        ):
            forecast_writer = csv.DictWriter(forecasts, fieldnames=FORECAST_FIELDS, lineterminator="\n")
            coverage_writer = csv.DictWriter(coverage, fieldnames=COVERAGE_FIELDS, lineterminator="\n")
            forecast_writer.writeheader()
            coverage_writer.writeheader()
            for card in cards:
                _write_card(card, forecast_writer, coverage_writer, audit, lines)
        (pending / "report.md").write_text("\n".join(lines), encoding="utf-8")
        if destination.exists():
            _check_identical_run(pending, destination)
        else:
            try:
                pending.rename(destination)
            except FileExistsError:
                _check_identical_run(pending, destination)


def _write_card(card: FixtureCard, forecasts, coverage, audit, lines: list[str]) -> None:
    fixture = card.fixture
    total = len(card.forecasts)
    priced = sum(row.status == "forecast" for row in card.forecasts)
    status = "no_questions"
    if card.unopened_questions:
        status = "board_unopened"
    if total:
        status = "complete" if priced == total and not card.unopened_questions else "partial"
    snapshot_time = card.snapshot["as_of"] if card.snapshot else None

    coverage.writerow({
        "fixture_id": _csv_value(fixture["id"]),
        "kickoff": fixture["kickoff"],
        "snapshot_time": snapshot_time,
        "questions": total,
        "unopened_questions": card.unopened_questions,
        "forecasts": priced,
        "needs_review": total - priced,
        "status": status,
    })
    lines.extend([
        f"## {_markdown(fixture['home'])} vs. {_markdown(fixture['away'])}",
        "",
        f"Kickoff {_markdown(fixture['kickoff'])} · Cutoff {card.cutoff.isoformat()}",
        "",
    ])
    if not card.forecasts:
        message = "The question board was still closed at the cutoff." if card.unopened_questions else (
            "No question board was supplied for this fixture."
        )
        lines.extend([message, ""])
        return
    lines.extend([
        "| Question | YES | Baseline | Confidence | Reason |",
        "| --- | ---: | ---: | --- | --- |",
    ])
    for row in card.forecasts:
        record = asdict(row)
        record["p_yes"] = record.pop("probability")
        record["snapshot_id"] = card.snapshot.get("id") if card.snapshot else None
        record["goal_anchors"] = card.goal_anchors
        forecasts.writerow({key: _csv_value(record.get(key)) for key in FORECAST_FIELDS})
        audit.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")
        yes = "Review" if row.status == "needs_review" else _percent(row.probability)
        lines.append(
            f"| {_markdown(row.question)} | {yes} | {_percent(row.baseline)} "
            f"| {_markdown(row.confidence)} | {_markdown(row.reason)} |"
        )
    lines.append("")


def _check_identical_run(pending: Path, destination: Path) -> None:
    if destination.is_dir():
        expected = {item.name for item in pending.iterdir()}
        if {item.name for item in destination.iterdir()} == expected and all(
            (destination / name).is_file()
            and (pending / name).read_bytes() == (destination / name).read_bytes()
            for name in expected
        ):
            return
    raise DataError(f"output already exists at {destination}; choose a new run folder")


def _csv_value(value: str | float | None) -> str | float | None:
    if isinstance(value, float):
        return round(value, 6)
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def _markdown(value: str) -> str:
    return re.sub(r"([\\|])", r"\\\1", " ".join(value.split()))


def _percent(value: float | None) -> str:
    return "—" if value is None else f"{100 * value:.1f}%"
