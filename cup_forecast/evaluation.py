"""Score archived forecast cards against a separate settlement file."""

from collections import defaultdict
from dataclasses import dataclass
import json
from math import isfinite
from pathlib import Path
from random import Random
from statistics import mean
from typing import Any

from .data import DataError
from .engine import FixtureCard, Forecast


ROUND_MULTIPLIERS = {"group": 1, "knockout": 2, "final": 3}


@dataclass(frozen=True)
class Result:
    outcome: int
    field_brier: float | None
    multiplier: float | None


@dataclass(frozen=True)
class ScoredForecast:
    forecast: Forecast
    probability: float
    outcome: int
    field_brier: float | None
    multiplier: float

    @property
    def brier(self) -> float:
        return (self.probability - self.outcome) ** 2


def load_results(path: Path) -> dict[str, Result]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise DataError(f"could not read settlement file {path}: {exc}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise DataError("settlement file must have a 'results' array")

    results = {}
    for index, row in enumerate(payload["results"], start=1):
        if not isinstance(row, dict):
            raise DataError(f"settlement row {index} must be an object")
        question_id = row.get("question_id")
        if not isinstance(question_id, str) or not question_id.strip() or question_id in results:
            raise DataError(f"settlement row {index} has a missing or duplicate question_id")
        outcome = row.get("outcome")
        if type(outcome) is not int or outcome not in (0, 1):
            raise DataError(f"{question_id}: settlement outcome must be 0 or 1")
        field_brier = row.get("field_brier")
        if field_brier is not None and not _valid_number(field_brier, 0, 1):
            raise DataError(f"{question_id}: field_brier must be between 0 and 1")
        multiplier = row.get("multiplier")
        if multiplier is not None and not _valid_number(multiplier, 0, float("inf"), positive=True):
            raise DataError(f"{question_id}: multiplier must be finite and positive")
        results[question_id] = Result(outcome, field_brier, multiplier)
    return results


def _valid_number(value: object, lower: float, upper: float, *, positive: bool = False) -> bool:
    return (
        type(value) in (int, float)
        and lower <= value <= upper
        and (not positive or value > 0)
        and isfinite(value)
    )


def evaluate(cards: tuple[FixtureCard, ...], results: dict[str, Result]) -> dict[str, Any]:
    """Use an identical question subset for each paired baseline comparison."""
    scored = []
    settled = 0
    for card in cards:
        multiplier = ROUND_MULTIPLIERS.get(card.fixture.get("stage"), 1)
        for forecast in card.forecasts:
            result = results.get(forecast.question_id)
            if result is None:
                continue
            settled += 1
            if forecast.status != "forecast" or forecast.probability is None:
                continue
            scored.append(ScoredForecast(
                forecast, forecast.probability, result.outcome,
                result.field_brier, result.multiplier or multiplier,
            ))

    by_category = defaultdict(list)
    for row in scored:
        by_category[row.forecast.category].append(row)
    relative_points = [
        100 * row.multiplier * (row.field_brier - row.brier)
        for row in scored if row.field_brier is not None
    ]

    return {
        "fixtures": len(cards),
        "settled_questions": settled,
        "scored_questions": len(scored),
        "coverage": _round(len(scored) / settled) if settled else None,
        "mean_brier": _round(mean(row.brier for row in scored)) if scored else None,
        "paired_market": _compare(scored, "market_probability"),
        "paired_model_only": _compare(scored, "model_only_probability"),
        "relative_brier_points": {
            "questions": len(relative_points),
            "total": _round(sum(relative_points)) if relative_points else None,
        },
        "probability_buckets": _probability_buckets(scored),
        "by_category": {
            category: {
                "questions": len(rows),
                "mean_brier": _round(mean(row.brier for row in rows)),
                "paired_market": _compare(rows, "market_probability"),
            }
            for category, rows in sorted(by_category.items())
        },
    }


def _compare(rows: list[ScoredForecast], baseline: str) -> dict[str, Any]:
    paired = [
        (row.forecast.fixture_id, row.brier, (probability - row.outcome) ** 2)
        for row in rows if (probability := getattr(row.forecast, baseline)) is not None
    ]
    if not paired:
        return {
            "questions": 0, "forecast_brier": None, "baseline_brier": None,
            "brier_delta": None, "match_bootstrap_95": None,
        }
    return {
        "questions": len(paired),
        "forecast_brier": _round(mean(forecast for _, forecast, _ in paired)),
        "baseline_brier": _round(mean(reference for _, _, reference in paired)),
        "brier_delta": _round(mean(forecast - reference for _, forecast, reference in paired)),
        "match_bootstrap_95": _bootstrap_by_fixture(paired),
    }


def _bootstrap_by_fixture(paired: list[tuple[str, float, float]]) -> list[float] | None:
    deltas = defaultdict(list)
    for fixture_id, forecast, reference in paired:
        deltas[fixture_id].append(forecast - reference)
    if len(deltas) < 10:
        return None
    clusters = [(sum(values), len(values)) for values in deltas.values()]
    rng = Random(0)
    samples = []
    for _ in range(1000):
        draw = rng.choices(clusters, k=len(clusters))
        samples.append(sum(total for total, _ in draw) / sum(count for _, count in draw))
    samples.sort()
    return [_round(samples[25]), _round(samples[974])]


def _probability_buckets(rows: list[ScoredForecast]) -> list[dict[str, Any]]:
    buckets = defaultdict(list)
    for row in rows:
        buckets[min(int(row.probability * 10), 9)].append(row)
    return [
        {
            "range": f"{index * 10}-{(index + 1) * 10}%",
            "questions": len(bucket),
            "mean_probability": _round(mean(row.probability for row in bucket)),
            "observed_yes_rate": _round(mean(row.outcome for row in bucket)),
        }
        for index, bucket in sorted(buckets.items())
    ]


def _round(number: float) -> float:
    return round(number, 6)
