"""Load a forecast bundle and pick the snapshot available at a cutoff."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
from pathlib import Path
from typing import Any, NoReturn


Record = dict[str, Any]
SNAPSHOT_STAGES = frozenset({"pre_lineup", "lineups"})


class DataError(ValueError):
    """The input could not be used as a forecast bundle."""


@dataclass(frozen=True)
class Bundle:
    """Validated input records, kept in file order."""

    fixtures: tuple[Record, ...]
    questions: tuple[Record, ...]
    snapshots: tuple[Record, ...]


def parse_utc(value: str) -> datetime:
    """Parse a timezone-aware ISO timestamp and return it in UTC."""
    if not isinstance(value, str):
        raise DataError("Expected an ISO timestamp with a time zone.")
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.utcoffset() is None:
            raise ValueError("Missing time zone")
        return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError) as error:
        raise DataError(f"Invalid timestamp {value!r}. Use a time zone, such as Z.") from error


def load_bundle(path: str | Path) -> Bundle:
    """Read a JSON file, check record IDs and chronology, and fill defaults."""
    path = Path(path)
    try:
        document = json.loads(
            path.read_text(encoding="utf-8-sig"),
            object_pairs_hook=_unique_keys,
            parse_constant=_invalid_number,
            parse_float=_finite_float,
        )
        return validate_bundle(document)
    except (OSError, ValueError) as error:
        raise DataError(f"{path}: {error}") from error


def choose_snapshot(
    bundle: Bundle,
    fixture_id: str,
    cutoff: datetime,
    *,
    stage: str = "latest",
) -> Record | None:
    """Pick the most recent eligible snapshot, breaking ties by file order."""
    if cutoff.utcoffset() is None:
        raise DataError("Snapshot cutoff must include a time zone.")
    if stage != "latest" and stage not in SNAPSHOT_STAGES:
        raise DataError(f"Unknown snapshot stage {stage!r}.")

    chosen = None
    chosen_at = None
    for snapshot in bundle.snapshots:
        if snapshot["fixture_id"] != fixture_id:
            continue
        if stage != "latest" and snapshot["stage"] != stage:
            continue
        timestamp = parse_utc(snapshot["as_of"])
        if timestamp <= cutoff and (chosen_at is None or chosen_at <= timestamp):
            chosen = snapshot
            chosen_at = timestamp
    return chosen


def validate_bundle(document: Any) -> Bundle:
    """Validate a decoded bundle and fill its missing optional fields."""
    if not isinstance(document, dict):
        raise DataError("Bundle must be a JSON object.")

    fixtures = _records(document.get("fixtures"), "fixtures")
    questions = _records(document.get("questions"), "questions")
    snapshots = _records(document.get("snapshots", []), "snapshots")

    fixture_ids = set()
    for index, fixture in enumerate(fixtures):
        location = f"fixtures[{index}]"
        fixture_id = _required_string(fixture, "id", location)
        _unique_id(fixture_ids, fixture_id, location)
        _required_string(fixture, "home", location)
        _required_string(fixture, "away", location)
        _timestamp(fixture, "kickoff", location)
        if "stage" in fixture:
            _required_string(fixture, "stage", location)

    question_ids = set()
    question_fixtures = {}
    for index, question in enumerate(questions):
        location = f"questions[{index}]"
        question_id = _required_string(question, "id", location)
        _unique_id(question_ids, question_id, location)
        fixture_id = _fixture_reference(question, fixture_ids, location)
        question_fixtures[question_id] = fixture_id
        _required_string(question, "text", location)
        _required_string(question, "kind", location)
        if "category" in question:
            _required_string(question, "category", location)
        if "opens_at" in question:
            _timestamp(question, "opens_at", location)
        question.setdefault("settlement", "confirmed")
        _required_string(question, "settlement", location)
        result = question.get("result")
        if result is not None and (type(result) is not int or result not in (0, 1)):
            raise DataError(f"{location}.result must be 0, 1 or null.")

    snapshot_ids = set()
    for index, snapshot in enumerate(snapshots):
        location = f"snapshots[{index}]"
        if "id" in snapshot:
            snapshot_id = _required_string(snapshot, "id", location)
            _unique_id(snapshot_ids, snapshot_id, location)
        fixture_id = _fixture_reference(snapshot, fixture_ids, location)
        timestamp = _timestamp(snapshot, "as_of", location)
        snapshot.setdefault("stage", "pre_lineup")
        if _required_string(snapshot, "stage", location) not in SNAPSHOT_STAGES:
            raise DataError(f"{location}.stage must be pre_lineup or lineups.")
        snapshot.setdefault("model", {})
        if not isinstance(snapshot["model"], dict):
            raise DataError(f"{location}.model must be a JSON object.")

        for collection in ("markets", "research"):
            rows = snapshot.setdefault(collection, [])
            for row_index, row in enumerate(_records(rows, f"{location}.{collection}")):
                row_location = f"{location}.{collection}[{row_index}]"
                _validate_evidence(
                    row, row_location, collection, fixture_id, question_fixtures, timestamp
                )

    return Bundle(tuple(fixtures), tuple(questions), tuple(snapshots))


def _validate_evidence(
    row: Record,
    location: str,
    collection: str,
    fixture_id: str,
    question_fixtures: dict[str, str],
    snapshot_at: datetime,
) -> None:
    evidence_at = _timestamp(row, "as_of", location)
    if evidence_at > snapshot_at:
        raise DataError(f"{location}.as_of is later than its enclosing snapshot.")

    if collection == "research" or row.get("question_id") is not None:
        question_id = _required_string(row, "question_id", location)
        if question_fixtures.get(question_id) != fixture_id:
            raise DataError(f"{location}.question_id must reference a question for {fixture_id!r}.")

    if collection == "research":
        _required_string(row, "reviewer", location)
        probability = row.get("probability")
        if type(probability) not in (int, float) or not 0 <= probability <= 1:
            raise DataError(f"{location}.probability must be a number between 0 and 1.")
        if "verified" in row and not isinstance(row["verified"], bool):
            raise DataError(f"{location}.verified must be true or false.")


def _records(value: Any, location: str) -> list[Record]:
    if not isinstance(value, list):
        raise DataError(f"{location} must be an array.")
    for index, row in enumerate(value):
        if not isinstance(row, dict):
            raise DataError(f"{location}[{index}] must be a JSON object.")
    return value


def _required_string(record: Record, field: str, location: str) -> str:
    value = record.get(field)
    if not isinstance(value, str) or not value.strip():
        raise DataError(f"{location}.{field} must be a non-empty string.")
    return value


def _fixture_reference(record: Record, fixture_ids: set[str], location: str) -> str:
    fixture_id = _required_string(record, "fixture_id", location)
    if fixture_id not in fixture_ids:
        raise DataError(f"{location}.fixture_id refers to an unknown fixture {fixture_id!r}.")
    return fixture_id


def _unique_id(seen: set[str], value: str, location: str) -> None:
    if value in seen:
        raise DataError(f"{location}.id duplicates {value!r}.")
    seen.add(value)


def _timestamp(record: Record, field: str, location: str) -> datetime:
    value = _required_string(record, field, location)
    try:
        return parse_utc(value)
    except DataError as error:
        raise DataError(f"{location}.{field}: {error}") from error


def _unique_keys(pairs: list[tuple[str, Any]]) -> Record:
    record = {}
    for key, value in pairs:
        if key in record:
            raise DataError(f"Duplicate JSON field {key!r}.")
        record[key] = value
    return record


def _invalid_number(value: str) -> NoReturn:
    raise DataError(f"Non-finite JSON number {value!r}.")


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        _invalid_number(value)
    return number
