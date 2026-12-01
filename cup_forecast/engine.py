"""Build one point-in-time forecast card per selected fixture."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .data import Bundle, DataError, choose_snapshot, parse_utc
from .decision import choose
from .markets import goal_anchors, market_baseline
from .models import estimate


@dataclass(frozen=True)
class Forecast:
    fixture_id: str
    question_id: str
    question: str
    category: str
    kind: str
    cutoff: str
    snapshot_time: str | None
    forecast_stage: str | None
    probability: float | None
    baseline: float | None
    baseline_kind: str
    market_probability: float | None
    model_probability: float | None
    model_only_probability: float | None
    confidence: str
    status: str
    reason: str
    notes: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()
    estimates: dict[str, float] | None = None


@dataclass(frozen=True)
class FixtureCard:
    fixture: dict[str, Any]
    cutoff: datetime
    snapshot: dict[str, Any] | None
    forecasts: tuple[Forecast, ...]
    goal_anchors: dict[str, float]
    unopened_questions: int = 0


def forecast_cards(
    bundle: Bundle,
    *,
    as_of: datetime | None = None,
    fixture_id: str | None = None,
    stage: str = "latest",
    minutes_before_kickoff: int = 0,
) -> tuple[FixtureCard, ...]:
    """Price each fixture with information available at its own cutoff."""
    if minutes_before_kickoff < 0:
        raise DataError("minutes before kickoff must be zero or greater")
    if as_of is not None and as_of.utcoffset() is None:
        raise DataError("as-of must include a timezone")
    questions_by_fixture = defaultdict(list)
    for question in bundle.questions:
        questions_by_fixture[question["fixture_id"]].append(question)
    fixtures = [f for f in bundle.fixtures if fixture_id is None or f["id"] == fixture_id]
    if fixture_id is not None and not fixtures:
        raise DataError(f"unknown fixture {fixture_id!r}")

    cards = []
    lead = timedelta(minutes=minutes_before_kickoff) or timedelta(microseconds=1)
    for fixture in sorted(fixtures, key=lambda f: (parse_utc(f["kickoff"]), f["id"])):
        cutoff = parse_utc(fixture["kickoff"]) - lead
        if as_of is not None:
            cutoff = min(cutoff, as_of)
        snapshot = choose_snapshot(bundle, fixture["id"], cutoff, stage=stage)
        quotes = snapshot.get("markets", []) if snapshot else []
        anchors = goal_anchors(quotes, cutoff)
        board = questions_by_fixture[fixture["id"]]
        available = [
            question for question in board
            if "opens_at" not in question or parse_utc(question["opens_at"]) <= cutoff
        ]
        forecasts = tuple(
            _forecast_question(question, snapshot, anchors, cutoff)
            for question in available
        )
        cards.append(FixtureCard(fixture, cutoff, snapshot, forecasts, anchors, len(board) - len(available)))
    return tuple(cards)


def _forecast_question(
    question: dict[str, Any],
    snapshot: dict[str, Any] | None,
    anchors: dict[str, float],
    cutoff: datetime,
) -> Forecast:
    keys = {
        "fixture_id": question["fixture_id"],
        "question_id": question["id"],
        "question": question["text"],
        "category": question.get("category") or question["kind"],
        "kind": question["kind"],
        "cutoff": cutoff.isoformat(),
        "snapshot_time": snapshot["as_of"] if snapshot else None,
        "forecast_stage": snapshot.get("stage", "pre_lineup") if snapshot else None,
    }
    reason = None
    if question.get("settlement", "confirmed") != "confirmed":
        reason = "Confirm the settlement definition before choosing a probability."
    elif snapshot is None:
        reason = "No evidence snapshot was available at this cutoff."
    else:
        reason = _check_settlement(question, snapshot.get("model", {}))

    if reason:
        return Forecast(
            **keys, probability=None, baseline=None, baseline_kind="none",
            market_probability=None, model_probability=None, model_only_probability=None,
            confidence="low",
            status="needs_review", reason=reason,
        )

    # The question may include historical results for convenience. They stay
    # outside the inputs passed to pricing and the decision rule.
    proposition = {
        key: value for key, value in question.items()
        if key not in {"result", "outcome_value", "field_brier", "crowd_probability"}
    }
    market = market_baseline(proposition, snapshot.get("markets", []), cutoff)
    inputs = snapshot.get("model", {})
    model_only = estimate(proposition, inputs)
    model = model_only
    if anchors and (market is None or market.kind != "market_direct"):
        model = estimate(proposition, inputs, anchors) or model_only
    decision = choose(proposition, market, model, snapshot.get("research", []), cutoff)
    return Forecast(
        **keys,
        probability=decision.probability,
        baseline=decision.baseline_probability,
        baseline_kind=decision.baseline_kind,
        market_probability=market.probability if market else None,
        model_probability=model.probability if model else None,
        model_only_probability=model_only.probability if model_only else None,
        confidence=decision.confidence,
        status=decision.status,
        reason=decision.reason,
        notes=tuple(decision.notes),
        sources=tuple(decision.sources),
        estimates=dict(decision.estimates),
    )


def _check_settlement(question: dict[str, Any], model: dict[str, Any]) -> str | None:
    events = question.get("events")
    mentions_shots = (
        question.get("event") == "shots" or question.get("other_event") == "shots"
        or (isinstance(events, list) and "shots" in events)
    )
    if mentions_shots and not isinstance(question.get("include_blocked"), bool):
        return "Specify whether blocked attempts count toward total shots."
    player_id = question.get("player_id")
    lineups = model.get("lineups")
    if isinstance(player_id, str) and isinstance(lineups, dict) and lineups.get(player_id) == "out":
        if question.get("settles_if_absent") is not True:
            return "The player is confirmed out. Check whether the question is void."
    return None
