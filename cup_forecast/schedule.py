"""Turn a fixture spreadsheet into a starter question board."""

import csv
from datetime import datetime
from math import isfinite
from pathlib import Path

from .data import Bundle, DataError, parse_utc, validate_bundle


def from_schedule(path: Path, captured_at: datetime | None) -> Bundle:
    fixtures = []
    questions = []
    snapshots = []
    try:
        with path.open(encoding="utf-8-sig", newline="") as file:
            table = csv.DictReader(file)
            required = {"id", "home", "away", "kickoff"}
            if not required.issubset(table.fieldnames or ()):
                raise DataError("schedule CSV requires id, home, away, and kickoff")
            for line, row in enumerate(table, start=2):
                fixture = {key: (row.get(key) or "").strip() for key in sorted(required)}
                for key in ("stage", "odds_home", "odds_away"):
                    if value := (row.get(key) or "").strip():
                        fixture[key] = value
                fixtures.append(fixture)
                questions.extend(_default_questions(fixture))
                model = {}
                if expected_goals := _rate_pair(row, "xg", (0, 12), line):
                    model["goal_rates"] = expected_goals
                if elo := _rate_pair(row, "elo", (0, 4000), line):
                    model["elo"] = elo
                if model:
                    if captured_at is None:
                        raise DataError("specify --captured-at when the schedule includes ratings")
                    if captured_at >= parse_utc(fixture["kickoff"]):
                        raise DataError(f"schedule row {line}: capture must be before kickoff")
                    snapshots.append({
                        "fixture_id": fixture["id"], "as_of": captured_at.isoformat(),
                        "stage": "pre_lineup", "model": model,
                    })
    except (csv.Error, OSError, UnicodeError) as exc:
        raise DataError(f"could not read schedule {path}: {exc}") from exc
    return validate_bundle({"fixtures": fixtures, "questions": questions, "snapshots": snapshots})


def _default_questions(fixture: dict[str, str]) -> list[dict]:
    fixture_id = fixture["id"]
    result = "Match Outcome"
    goals = "Goals & Scoring"
    entries = [
        ("home", f"Will {fixture['home']} win in regulation?", "match_result", result, {"outcome": "home"}),
        ("draw", "Will the match end level in regulation?", "match_result", result, {"outcome": "draw"}),
        ("away", f"Will {fixture['away']} win in regulation?", "match_result", result, {"outcome": "away"}),
        ("over-2-5", "Will there be at least three goals in regulation?", "total_goals", goals, {"threshold": 3}),
        ("btts", "Will both teams score in regulation?", "both_teams_score", goals, {}),
        ("half-time-0-0", "Will the score at half-time be 0–0?", "exact_score", goals,
         {"home_goals": 0, "away_goals": 0, "period": "first_half"}),
    ]
    return [
        {
            "id": f"{fixture_id}:{key}", "fixture_id": fixture_id, "text": text,
            "kind": kind, "category": category, **fields,
        }
        for key, text, kind, category, fields in entries
    ]


def _rate_pair(row: dict, suffix: str, bounds: tuple[int, int], line: int) -> dict[str, float]:
    values = {side: (row.get(f"{side}_{suffix}") or "").strip() for side in ("home", "away")}
    if not any(values.values()):
        return {}
    try:
        rates = {side: float(value) for side, value in values.items()}
    except ValueError as exc:
        raise DataError(f"schedule row {line}: supply both {suffix} ratings as numbers") from exc
    if any(not isfinite(value) or not bounds[0] <= value <= bounds[1] for value in rates.values()):
        raise DataError(f"schedule row {line}: {suffix} ratings must be between {bounds[0]} and {bounds[1]}")
    return rates
