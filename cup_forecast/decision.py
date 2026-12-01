"""Produce a reviewable decision from a market anchor and independent estimates."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from statistics import median
from typing import Any, Protocol

from .markets import MarketEstimate, parse_timestamp


HIGH_CONFIDENCE_SPREAD = 0.05
MEDIUM_CONFIDENCE_SPREAD = 0.12
REVIEW_SPREAD = 0.20
MARKET_SHRINKAGE = {"low": 0.60, "medium": 0.30, "high": 0.0}
FLOAT_TOLERANCE = 1e-12


class StatisticalEstimate(Protocol):
    @property
    def probability(self) -> float: ...

    @property
    def reason(self) -> str: ...

    @property
    def notes(self) -> tuple[str, ...]: ...


@dataclass(frozen=True)
class Decision:
    probability: float | None
    baseline_probability: float | None
    baseline_kind: str
    confidence: str
    status: str
    reason: str
    notes: tuple[str, ...]
    sources: tuple[str, ...]
    estimates: dict[str, float]


@dataclass(frozen=True)
class _Research:
    reviewer: str
    probability: float
    as_of: datetime
    rationale: str
    source: str
    verified: bool
    override: bool


def _probability(value: object) -> float | None:
    if not isinstance(value, (float, int)) or isinstance(value, bool) or not 0 <= value <= 1:
        return None
    number = float(value)
    return number if isfinite(number) else None


def _research_before(
    question_id: object, rows: Sequence[Mapping[str, Any]], cutoff: datetime
) -> list[_Research]:
    latest: dict[str, _Research] = {}
    for row in rows:
        if row.get("question_id") != question_id:
            continue
        reviewer = row.get("reviewer")
        time = parse_timestamp(row.get("as_of"))
        probability = _probability(row.get("probability"))
        if not isinstance(reviewer, str) or not reviewer.strip() or time is None or time > cutoff:
            continue
        if probability is None:
            continue
        reviewer = reviewer.strip()
        key = reviewer.casefold()
        if key in latest and latest[key].as_of >= time:
            continue
        raw_rationale = row.get("rationale")
        rationale = raw_rationale.strip() if isinstance(raw_rationale, str) else ""
        raw_source = row.get("reference") or row.get("source")
        source = raw_source.strip() if isinstance(raw_source, str) else ""
        verified = row.get("verified") is True and bool(rationale)
        latest[key] = _Research(
            reviewer, probability, time, rationale, source, verified,
            verified and row.get("override") is True,
        )
    return sorted(latest.values(), key=lambda entry: (entry.as_of, entry.reviewer.casefold()))


def _confidence(
    market: MarketEstimate | None, independent_count: int, spread: float
) -> str:
    if market is not None and market.kind == "market_direct":
        if spread <= HIGH_CONFIDENCE_SPREAD + FLOAT_TOLERANCE:
            if independent_count or market.source_count >= 2:
                return "high"
        if spread <= MEDIUM_CONFIDENCE_SPREAD + FLOAT_TOLERANCE:
            return "medium"
    elif independent_count >= 2 or (market is not None and independent_count):
        if spread <= HIGH_CONFIDENCE_SPREAD + FLOAT_TOLERANCE:
            return "medium"
    return "low"


def choose(
    question: Mapping[str, Any],
    market: MarketEstimate | None,
    model: StatisticalEstimate | None,
    research: Sequence[Mapping[str, Any]],
    as_of: datetime,
) -> Decision:
    """Apply the confidence rule and hold a material disagreement for review.

    Verified research includes a rationale and a timestamp at or before the
    cutoff. A verified manual override records an explicit reviewer decision.
    """
    cutoff = parse_timestamp(as_of)
    if cutoff is None:
        raise ValueError("Forecast cutoff must include a timezone offset.")
    reviews = _research_before(question.get("id"), research, cutoff)
    estimates: dict[str, float] = {}
    notes = []
    sources = []
    independent = []
    baseline = None
    kind = "none"

    if market is not None:
        baseline = market.probability
        kind = market.kind
        estimates["market"] = baseline
        notes.append(market.reason)
        notes.extend(market.notes)
        sources.extend(market.sources)
    if model is not None:
        estimates["model"] = model.probability
        notes.append(model.reason)
        notes.extend(model.notes)
        independent.append(model.probability)
    for review in reviews:
        prefix = "research" if review.verified else "unverified_research"
        estimates[f"{prefix}:{review.reviewer}"] = review.probability
        label = "Verified" if review.verified else "Unverified"
        explanation = review.rationale or "No rationale provided."
        notes.append(f"{label} estimate from {review.reviewer}: {explanation}")
        if review.source:
            sources.append(review.source)
        if review.verified and not review.override:
            independent.append(review.probability)

    candidate = median(independent) if independent else None
    if market is None:
        baseline = model.probability if model is not None else candidate
        if model is not None:
            kind = "model"
        elif candidate is not None:
            kind = "verified_research"

    values = independent.copy()
    if market is not None:
        values.append(market.probability)
    spread = max(values) - min(values) if values else 0.0
    if market is not None:
        spread = max(spread, market.spread)
    confidence = _confidence(market, len(independent), spread)

    override = next((review for review in reversed(reviews) if review.override), None)
    if override is not None:
        result = override.probability
        state = "forecast"
        reason = f"Verified manual override by {override.reviewer}: {override.rationale}"
    else:
        if market is not None and candidate is not None:
            factor = MARKET_SHRINKAGE[confidence]
            proposed = (1 - factor) * candidate + factor * market.probability
            reason = (
                f"Moved the estimate {factor:.0%} of the way toward the market."
                if factor else "Kept the model and review estimate within the agreement band."
            )
        elif market is not None:
            proposed = market.probability
            reason = market.reason
        elif candidate is not None:
            proposed = candidate
            reason = (
                model.reason if model is not None and len(independent) == 1
                else "Used the median of the model and verified reviews."
            )
        else:
            proposed = None
            reason = "No eligible market, model, or verified research evidence."

        if proposed is not None and spread >= REVIEW_SPREAD - FLOAT_TOLERANCE:
            estimates["proposed"] = proposed
            notes.append(reason)
            result = None
            state = "needs_review"
            reason = f"Eligible estimates differ by {spread:.1%} of the full probability scale."
        else:
            result = proposed
            state = "forecast" if proposed is not None else "needs_review"

    return Decision(
        probability=result,
        baseline_probability=baseline,
        baseline_kind=kind,
        confidence=confidence,
        status=state,
        reason=reason,
        notes=tuple(dict.fromkeys(notes)),
        sources=tuple(dict.fromkeys(sources)),
        estimates=estimates,
    )
