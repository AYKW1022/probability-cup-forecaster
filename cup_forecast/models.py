"""Transparent probability models for the supported football question types."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from itertools import accumulate
import math
import operator
from typing import Any, Callable, Iterator, Mapping


GOAL_KINDS = frozenset({
    "match_result", "total_goals", "team_goals", "both_teams_score",
    "winning_margin", "exact_score", "advance", "goal_in_each_half",
    "same_goals_both_halves", "either_team_scores_twice_in_half",
    "first_goal_before",
})
COUNT_KINDS = frozenset({"count", "count_compare", "both_teams_count", "event_time"})
PLAYER_KINDS = frozenset({"player_count", "player_score_or_assist"})
SPECIAL_KINDS = frozenset({"substitute_score_or_assist", "first_event", "any_event", "binary"})
SUPPORTED_KINDS = GOAL_KINDS | COUNT_KINDS | PLAYER_KINDS | SPECIAL_KINDS

OUTCOME_COMPARISONS = {"home": operator.gt, "draw": operator.eq, "away": operator.lt}
COUNT_COMPARISONS = {"gt": operator.gt, "ge": operator.ge, "lt": operator.lt,
                     "le": operator.le, "eq": operator.eq}
MAX_COUNT_RATE = 250
MAX_SUPPORT = 10_000
TAIL_TOLERANCE = 1e-12


@dataclass(frozen=True)
class ModelEstimate:
    probability: float
    reason: str
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class GoalProfile:
    home: float
    away: float
    rho: float
    first_half_share: float
    label: str


@dataclass(frozen=True)
class CountProfile:
    home: float
    away: float
    dispersion: float | None = None
    notes: tuple[str, ...] = ()


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _number(value: Any, low: float, high: float) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        return None
    if low <= value <= high and math.isfinite(value):
        return float(value)
    return None


def _threshold(question: Mapping[str, Any], default: int | None = None) -> int | None:
    value = question.get("threshold", default)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _unit(value: float) -> float:
    return min(1.0, max(0.0, value))


def _mass_terms(mean: float, dispersion: float | None) -> Iterator[float]:
    """Yield consecutive Poisson or negative-binomial masses by recurrence."""
    if mean == 0:
        yield 1.0
        return
    if dispersion is None:
        mass = math.exp(-mean)
        for count in range(MAX_SUPPORT):
            yield mass
            mass *= mean / (count + 1)
    else:
        log_success = -math.log1p(mean / dispersion)
        mass = math.exp(dispersion * log_success)
        failure = mean / (mean + dispersion)
        for count in range(MAX_SUPPORT):
            yield mass
            mass *= ((count + dispersion) / (count + 1)) * failure


def count_tail(mean: float, threshold: int, dispersion: float | None = None) -> float:
    """Return P(count >= threshold). NB variance is mean + mean² / dispersion."""
    if _number(mean, 0, MAX_COUNT_RATE) is None:
        raise ValueError(f"count mean must be between 0 and {MAX_COUNT_RATE}")
    if not isinstance(threshold, int) or isinstance(threshold, bool):
        raise ValueError("count threshold must be an integer")
    if dispersion is not None and _number(dispersion, 0.1, 1e6) is None:
        raise ValueError("negative-binomial dispersion must be between 0.1 and 1000000")
    if threshold <= 0:
        return 1.0
    masses = _mass_terms(mean, dispersion)
    return _unit(1.0 - math.fsum(mass for _, mass in zip(range(threshold), masses)))


@lru_cache(maxsize=512)
def _pmf(mean: float, dispersion: float | None = None) -> tuple[float, ...]:
    masses = []
    accumulated = 0.0
    for mass in _mass_terms(mean, dispersion):
        masses.append(mass)
        accumulated += mass
        if accumulated >= 1.0 - TAIL_TOLERANCE:
            break
    # Include the numerical tail so complements and partitions add to one.
    masses[-1] += max(0.0, 1.0 - math.fsum(masses))
    return tuple(masses)


@lru_cache(maxsize=512)
def _scorelines(home: float, away: float,
                requested_rho: float) -> tuple[tuple[int, int, float], ...]:
    # All four correction factors must stay positive for any input rates.
    low = -0.99 / max(home, away) if max(home, away) else -1.0
    high = min(0.99, 0.99 / (home * away)) if home * away else 0.99
    rho = max(low, min(high, requested_rho))
    factors = {(0, 0): 1 - home * away * rho, (0, 1): 1 + home * rho,
               (1, 0): 1 + away * rho, (1, 1): 1 - rho}
    home_pmf, away_pmf = _pmf(home), _pmf(away)
    return tuple(
        (h, a, ph * pa * factors.get((h, a), 1.0))
        for h, ph in enumerate(home_pmf)
        for a, pa in enumerate(away_pmf)
    )


def _grid_probability(home: float, away: float, rho: float,
                      predicate: Callable[[int, int], bool]) -> float:
    return _unit(math.fsum(p for h, a, p in _scorelines(home, away, rho) if predicate(h, a)))


def _inverse_increasing(function: Callable[[float], float], target: float,
                        low: float, high: float) -> float:
    for _ in range(30):
        midpoint = (low + high) / 2
        if function(midpoint) < target:
            low = midpoint
        else:
            high = midpoint
    return (low + high) / 2


@lru_cache(maxsize=256)
def _fit_goals(home: float | None, away: float | None, rho: float,
               over: float | None, home_win: float | None, away_win: float | None,
               draw: float | None, weight: float) -> tuple[float, float] | None:
    if home_win is None and away_win is not None and draw is not None:
        home_win = _number(1 - away_win - draw, 0, 1)
    if away_win is None and home_win is not None and draw is not None:
        away_win = _number(1 - home_win - draw, 0, 1)
    win_gap = home_win - away_win if home_win is not None and away_win is not None else None

    if home is None or away is None:
        if over is None or win_gap is None:
            return None
        total = _inverse_increasing(lambda mean: count_tail(mean, 3), over, 0.05, 16)
        share = 0.5
    else:
        total = home + away
        share = home / total if total else 0.5
        if over is not None:
            market_total = _inverse_increasing(lambda mean: count_tail(mean, 3), over, 0.05, 16)
            total = (1 - weight) * total + weight * market_total

    if win_gap is not None and total > 0:
        def implied_gap(fraction: float) -> float:
            return math.fsum(
                p if h > a else -p
                for h, a, p in _scorelines(total * fraction, total * (1 - fraction), rho)
                if h != a
            )

        market_share = _inverse_increasing(implied_gap, win_gap, 0.01, 0.99)
        share_weight = 1.0 if home is None or away is None else weight
        share = (1 - share_weight) * share + share_weight * market_share
    return total * share, total * (1 - share)


def _form_rates(model: Mapping[str, Any]) -> tuple[float, float] | None:
    """Estimate team attack and defence from recent, lineup-matched xG."""
    form = _mapping(model.get("recent_form"))
    league_rate = _number(form.get("league_goals_per_team"), 0.1, 8)
    half_life = _number(form.get("half_life_matches", 4), 0.1, 100)
    prior_matches = _number(form.get("prior_matches", 4), 0, 100)
    home_factor = _number(form.get("home_advantage", 1), 0.1, 3)
    if None in (league_rate, half_life, prior_matches, home_factor):
        return None

    def team_form(matches: Any) -> tuple[float, float] | None:
        if not isinstance(matches, (list, tuple)):
            return None
        attack = defence = league_rate * prior_matches
        weight_sum = prior_matches
        used = 0
        for index, raw in enumerate(matches):
            row = _mapping(raw)
            overlap = _number(row.get("lineup_overlap", 11), 0, 11)
            xg_for = _number(row.get("xg_for"), 0, 15)
            xg_against = _number(row.get("xg_against"), 0, 15)
            opposition_attack = _number(row.get("opponent_attack", 1), 0.25, 4)
            opposition_defence = _number(row.get("opponent_defence", 1), 0.25, 4)
            if None in (overlap, xg_for, xg_against, opposition_attack, opposition_defence):
                continue
            if overlap < 7:
                continue
            weight = 2 ** (-index / half_life)
            attack += weight * xg_for / opposition_defence
            defence += weight * xg_against / opposition_attack
            weight_sum += weight
            used += 1
        if not used:
            return None
        return attack / weight_sum, defence / weight_sum

    home, away = team_form(form.get("home")), team_form(form.get("away"))
    if home is None or away is None:
        return None
    home_attack, home_defence = home
    away_attack, away_defence = away
    return (
        min(12.0, home_attack * away_defence / league_rate * home_factor),
        min(12.0, away_attack * home_defence / league_rate),
    )


def _goal_profile(model: Mapping[str, Any], anchors: Mapping[str, float]) -> GoalProfile | None:
    rates = _mapping(model.get("goal_rates"))
    home = _number(rates.get("home"), 0, 12)
    away = _number(rates.get("away"), 0, 12)
    label = "supplied expected goals"
    if home is None or away is None:
        recent_form = _form_rates(model)
        if recent_form is not None:
            home, away = recent_form
            label = "recency-weighted xG form with a league prior"
    if home is None or away is None:
        elo = _mapping(model.get("elo"))
        home_elo = _number(elo.get("home"), 0, 4000)
        away_elo = _number(elo.get("away"), 0, 4000)
        if home_elo is not None and away_elo is not None:
            advantage = _number(elo.get("home_advantage", 0), -400, 400)
            total = _number(elo.get("total_goals", 2.55), 0.05, 12)
            if advantage is not None and total is not None:
                share = 1 / (1 + 10 ** ((away_elo - home_elo - advantage) / 400))
                home, away = total * share, total * (1 - share)
                label = "Elo goal-share proxy"
    rho = _number(model.get("dixon_coles_rho", -0.08), -0.99, 0.99)
    share = _number(rates.get("first_half_share", model.get("first_half_share", 0.45)), 0, 1)
    weight = _number(model.get("market_goal_weight", 0.8), 0, 1)
    if rho is None or share is None or weight is None:
        return None
    anchor_values = tuple(_number(anchors.get(key), 0, 1)
                          for key in ("over_2_5", "home_win", "away_win", "draw"))
    fitted = _fit_goals(home, away, rho, *anchor_values, weight)
    if fitted is None:
        return None
    if home is None or away is None:
        label = "implied from win and totals markets"
    elif fitted != (home, away) and any(value is not None for value in anchor_values) and weight:
        label += ", anchored to win and/or totals markets"
    return GoalProfile(*fitted, rho, share, label)


def _period_share(period: Any, first_half_share: float) -> float | None:
    if not isinstance(period, str):
        return None
    return {
        "regulation": 1.0,
        "first_half": first_half_share,
        "second_half": 1.0 - first_half_share,
    }.get(period)


def _scoreline_predicate(question: Mapping[str, Any]) -> Callable[[int, int], bool] | None:
    kind = question["kind"]
    side = question.get("side")
    if kind == "match_result":
        outcome = question.get("outcome")
        return OUTCOME_COMPARISONS.get(outcome) if isinstance(outcome, str) else None
    if kind == "both_teams_score":
        return lambda h, a: h > 0 and a > 0
    if kind == "exact_score":
        home_goals, away_goals = question.get("home_goals"), question.get("away_goals")
        if not all(type(value) is int and value >= 0 for value in (home_goals, away_goals)):
            return None
        return lambda h, a: h == home_goals and a == away_goals
    threshold = _threshold(question)
    direction = question.get("direction", "at_least")
    if threshold is None or direction not in ("at_least", "at_most"):
        return None
    compare = operator.ge if direction == "at_least" else operator.le
    if kind == "total_goals":
        return lambda h, a: compare(h + a, threshold)
    if side not in ("home", "away"):
        return None
    if kind == "winning_margin":
        return lambda h, a: compare(h - a if side == "home" else a - h, threshold)
    return lambda h, a: compare(h if side == "home" else a, threshold)


def _estimate_goals(question: Mapping[str, Any], model: Mapping[str, Any],
                    goals: GoalProfile) -> ModelEstimate | None:
    kind = question["kind"]
    home, away, rho = goals.home, goals.away, goals.rho
    note = f"Goal means {home:.2f} home and {away:.2f} away ({goals.label})."
    if kind == "advance":
        side = question.get("side")
        shootout_home = _number(model.get("penalty_home_win", 0.5), 0, 1)
        if side not in ("home", "away") or shootout_home is None:
            return None
        shootout_win = shootout_home if side == "home" else 1 - shootout_home
        wins = OUTCOME_COMPARISONS[side]
        in_regulation = _grid_probability(home, away, rho, wins)
        regulation_tie = _grid_probability(home, away, rho, operator.eq)
        in_extra_time = _grid_probability(home / 3, away / 3, 0, wins)
        extra_time_tie = _grid_probability(home / 3, away / 3, 0, operator.eq)
        probability = in_regulation + regulation_tie * (
            in_extra_time + extra_time_tie * shootout_win
        )
        return ModelEstimate(probability, "Regulation, extra time, and shootout tree.",
                             (note, f"Shootout win input for this side {shootout_win:.0%}.",
                              "Extra time uses one-third of regulation goal rates."))

    if kind in {"goal_in_each_half", "same_goals_both_halves",
                "either_team_scores_twice_in_half"}:
        first = goals.first_half_share
        total = home + away
        if kind == "goal_in_each_half":
            probability = count_tail(total * first, 1) * count_tail(total * (1 - first), 1)
        elif kind == "same_goals_both_halves":
            probability = math.fsum(a * b for a, b in zip(_pmf(total * first), _pmf(total * (1 - first))))
        else:
            probability = 1 - math.prod(
                1 - count_tail(mean * fraction, 2)
                for mean in (home, away) for fraction in (first, 1 - first)
            )
        return ModelEstimate(probability, "Independent half-by-half Poisson goal rates.", (note,))

    if kind == "first_goal_before":
        end = _number(question.get("end_minute"), 0, 90)
        if end is None:
            return None
        fraction, timing_note = _timing_share(model, "goals", 0, end, goals.first_half_share)
        return ModelEstimate(count_tail((home + away) * fraction, 1),
                             "Poisson chance of at least one goal in the time window.",
                             (note, timing_note))

    period = question.get("period", "regulation")
    fraction = _period_share(period, goals.first_half_share)
    predicate = _scoreline_predicate(question)
    if fraction is None or predicate is None:
        return None
    probability = _grid_probability(home * fraction, away * fraction,
                                    rho if period == "regulation" else 0, predicate)
    method = "Dixon–Coles regulation scoreline grid." if period == "regulation" else (
        "Poisson scoreline grid for the specified half."
    )
    return ModelEstimate(probability, method, (note,))


def _timing_share(model: Mapping[str, Any], event: str, start: float, end: float,
                  first_half_share: float) -> tuple[float, str]:
    profile = _mapping(_mapping(model.get("event_timing")).get(event))
    minutes = profile.get("minutes")
    shares = profile.get("cumulative")
    if isinstance(minutes, (list, tuple)) and isinstance(shares, (list, tuple)):
        points = [(_number(minute, 0, 90), _number(share, 0, 1))
                  for minute, share in zip(minutes, shares)]
        valid = (
            len(points) == len(minutes) == len(shares) and len(points) >= 2
            and points[0] == (0.0, 0.0) and points[-1] == (90.0, 1.0)
            and all(minute is not None and share is not None for minute, share in points)
        )
        if valid and all(a < b and sa <= sb for ((a, sa), (b, sb)) in zip(points, points[1:])):
            note = "Interpolated the supplied cumulative timing profile."
        else:
            points = []
    else:
        points = []
    if not points:
        points = [(0.0, 0.0), (45.0, first_half_share), (90.0, 1.0)]
        note = "Assumed a constant rate within each half."

    def cumulative(minute: float) -> float:
        for (left, lo), (right, hi) in zip(points, points[1:]):
            if minute <= right:
                return lo + (hi - lo) * (minute - left) / (right - left)
        return 1.0

    return cumulative(end) - cumulative(start), note


def _count_profile(model: Mapping[str, Any], event: Any,
                   goals: GoalProfile | None) -> CountProfile | None:
    if not isinstance(event, str):
        return None
    if event == "goals" and goals is not None:
        return CountProfile(goals.home, goals.away)
    counts = _mapping(_mapping(model.get("team_counts")).get(event))
    home = _number(counts.get("home"), 0, MAX_COUNT_RATE / 2)
    away = _number(counts.get("away"), 0, MAX_COUNT_RATE / 2)
    dispersion = _number(counts.get("dispersion"), 0.1, 1e6)
    if home is None or away is None or ("dispersion" in counts and dispersion is None):
        return None
    notes = []
    sample = _number(counts.get("sample_size"), 0, 1e6)
    strength = _number(counts.get("prior_strength", 5), 0, 1e6)
    prior_home = _number(counts.get("base_rate_home"), 0, MAX_COUNT_RATE / 2)
    prior_away = _number(counts.get("base_rate_away"), 0, MAX_COUNT_RATE / 2)
    if None not in (sample, strength, prior_home, prior_away) and sample + strength > 0:
        home = (sample * home + strength * prior_home) / (sample + strength)
        away = (sample * away + strength * prior_away) / (sample + strength)
        notes.append(f"Pooled team averages with the supplied prior ({sample:g} vs {strength:g} games).")
    referee = _number(counts.get("referee_average"), 0, MAX_COUNT_RATE)
    referee_weight = _number(counts.get("referee_weight", 0.25), 0, 1)
    if referee is not None and referee_weight and home + away:
        total = (1 - referee_weight) * (home + away) + referee_weight * referee
        home_share = home / (home + away)
        home, away = total * home_share, total * (1 - home_share)
        notes.append(f"Blended {referee_weight:.0%} toward the supplied referee average.")
    return CountProfile(home, away, dispersion, tuple(notes))


def _question_event(question: Mapping[str, Any], field: str = "event") -> str | None:
    event = question.get(field)
    if event == "shots":
        include_blocked = question.get("include_blocked")
        if include_blocked is False:
            return "shots_unblocked"
        if include_blocked is not True:
            return None
    return event if isinstance(event, str) else None


def _cdf_at(cumulative: tuple[float, ...], index: int) -> float:
    if index < 0:
        return 0.0
    return cumulative[index] if index < len(cumulative) else 1.0


def _count_probability(mean: float, threshold: int, direction: str,
                       dispersion: float | None) -> float:
    if direction == "at_most":
        return 1 - count_tail(mean, threshold + 1, dispersion)
    return count_tail(mean, threshold, dispersion)


def _total_probability(home: float, away: float, threshold: int, direction: str,
                       dispersion: float | None) -> float:
    if dispersion is None:
        return _count_probability(home + away, threshold, direction, None)
    upper = threshold if direction == "at_most" else threshold - 1
    away_cdf = tuple(accumulate(_pmf(away, dispersion)))
    at_most = _unit(math.fsum(
        mass * _cdf_at(away_cdf, upper - count)
        for count, mass in enumerate(_pmf(home, dispersion))
    ))
    return at_most if direction == "at_most" else 1 - at_most


def _compare_counts(first: float, second: float, comparison: str,
                    dispersion: float | None) -> float:
    second_pmf = _pmf(second, dispersion)
    second_cdf = tuple(accumulate(second_pmf))
    if comparison == "eq":
        return math.fsum(a * b for a, b in zip(_pmf(first, dispersion), second_pmf))
    if comparison in ("lt", "le"):
        return 1 - _compare_counts(first, second, "ge" if comparison == "lt" else "gt", dispersion)
    adjustment = 1 if comparison == "gt" else 0
    return _unit(math.fsum(
        mass * _cdf_at(second_cdf, count - adjustment)
        for count, mass in enumerate(_pmf(first, dispersion))
    ))


def _estimate_counts(question: Mapping[str, Any], model: Mapping[str, Any],
                     goals: GoalProfile | None) -> ModelEstimate | None:
    event, kind = _question_event(question), question["kind"]
    if event is None:
        return None
    counts = _count_profile(model, event, goals)
    count_settings = _mapping(_mapping(model.get("team_counts")).get(event))
    front_loaded = goals.first_half_share if event == "goals" and goals is not None else 0.5
    first_half_share = _number(count_settings.get("first_half_share", front_loaded), 0, 1)
    if counts is None or first_half_share is None:
        return None
    timing_notes = ()
    if kind == "event_time":
        start = _number(question.get("start_minute", 0), 0, 90)
        end = _number(question.get("end_minute"), 0, 90)
        if start is None or end is None or end < start:
            return None
        fraction, timing_note = _timing_share(model, event, start, end, first_half_share)
        timing_notes = (timing_note,)
    else:
        fraction = _period_share(question.get("period", "regulation"), first_half_share)
        if fraction is None:
            return None
    home, away = counts.home * fraction, counts.away * fraction
    dispersion = counts.dispersion
    side = question.get("side", "total")
    if kind == "count_compare":
        comparison = question.get("operator", "gt")
        if side not in ("home", "away") or not isinstance(comparison, str) or comparison not in COUNT_COMPARISONS:
            return None
        first, second = (home, away) if side == "home" else (away, home)
        probability = _compare_counts(first, second, comparison, dispersion)
    else:
        threshold = _threshold(question, 1 if kind == "event_time" else None)
        direction = question.get("direction", "at_least")
        if threshold is None or direction not in ("at_least", "at_most"):
            return None
        if kind == "both_teams_count":
            probability = _count_probability(home, threshold, direction, dispersion) * (
                _count_probability(away, threshold, direction, dispersion)
            )
        elif side == "total":
            probability = _total_probability(home, away, threshold, direction, dispersion)
        elif side in ("home", "away"):
            probability = _count_probability(home if side == "home" else away,
                                             threshold, direction, dispersion)
        else:
            return None
    distribution = "Negative-binomial" if dispersion is not None else "Poisson"
    reason = f"{distribution} count model ({home:.2f} home, {away:.2f} away)."
    notes = counts.notes + timing_notes
    if side == "total" or kind in {"count_compare", "both_teams_count"}:
        notes += ("Team counts are modeled independently.",)
    return ModelEstimate(probability, reason, notes)


def _player_event_rate(player: Mapping[str, Any], event: Any) -> float | None:
    rates = _mapping(player.get("events_per90"))
    rate = _number(rates.get(event), 0, MAX_COUNT_RATE / 2)
    if rate is None and event == "score_or_assist":
        goals = _number(rates.get("goals"), 0, MAX_COUNT_RATE / 2)
        assists = _number(rates.get("assists"), 0, MAX_COUNT_RATE / 2)
        if goals is not None and assists is not None:
            rate = goals + assists
    return rate


def _estimate_player(question: Mapping[str, Any], model: Mapping[str, Any]) -> ModelEstimate | None:
    player_id = question.get("player_id")
    if not isinstance(player_id, str):
        return None
    player = _mapping(_mapping(model.get("player_rates")).get(player_id))
    lineup = _mapping(model.get("lineups")).get(player_id)
    kind = question["kind"]
    event = "score_or_assist" if kind == "player_score_or_assist" else _question_event(question)
    threshold = _threshold(question, 1 if kind == "player_score_or_assist" else None)
    direction = question.get("direction", "at_least")
    if event is None or threshold is None or direction not in ("at_least", "at_most"):
        return None
    if lineup == "out":
        # An absent player has zero events only if the question settles instead of voiding.
        if question.get("settles_if_absent") is not True:
            return None
        return ModelEstimate(_count_probability(0, threshold, direction, None),
                             "Player confirmed out and the question settles at zero events.")
    rate = _player_event_rate(player, event)
    start_chance = 1.0 if lineup == "starting" else 0.0 if lineup == "bench" else (
        _number(player.get("start_probability"), 0, 1)
    )
    starter_minutes = _number(player.get("starter_minutes", 75), 0, 90)
    bench_minutes = _number(player.get("bench_minutes", 20), 0, 90)
    bench_appearance = _number(player.get("bench_appearance_probability", 1.0), 0, 1)
    event_dispersions = _mapping(player.get("dispersion"))
    raw_dispersion = event_dispersions.get(event) if event_dispersions else player.get("dispersion")
    dispersion = _number(raw_dispersion, 0.1, 1e6)
    if (None in (rate, start_chance, starter_minutes, bench_minutes, bench_appearance)
            or (raw_dispersion is not None and dispersion is None)):
        return None
    period = question.get("period", "regulation")
    if period in ("first_half", "second_half"):
        early_bench_minutes = _number(player.get("bench_first_half_minutes", 0),
                                      0, min(45, bench_minutes))
        if early_bench_minutes is None:
            return None
        if period == "first_half":
            starter_minutes, bench_minutes = min(45, starter_minutes), early_bench_minutes
        else:
            starter_minutes = max(0, starter_minutes - 45)
            bench_minutes -= early_bench_minutes
    elif period != "regulation":
        return None
    starter = _count_probability(rate * starter_minutes / 90, threshold, direction, dispersion)
    substitute = _count_probability(rate * bench_minutes / 90, threshold, direction, dispersion)
    plays_from_bench = (1 - start_chance) * bench_appearance
    plays = start_chance + plays_from_bench
    probability = start_chance * starter + plays_from_bench * substitute
    notes = [
        f"{start_chance:.0%} start chance, {starter_minutes:g} starting minutes, "
        f"{bench_minutes:g} substitute minutes."
    ]
    if question.get("settles_if_absent") is False:
        if plays == 0:
            return None
        probability /= plays
        notes.append("Conditioned on the player appearing because an absence voids the question.")
    else:
        probability += (1 - plays) * _count_probability(0, threshold, direction, None)
    distribution = "Negative-binomial" if dispersion is not None else "Poisson"
    return ModelEstimate(probability, f"{distribution} player rate mixed over playing-time scenarios.",
                         tuple(notes))


def _event_intensity(model: Mapping[str, Any], event: Any, goals: GoalProfile | None,
                     side: Any = "total") -> float | None:
    if not isinstance(event, str):
        return None
    explicit = _number(_mapping(model.get("event_rates")).get(event), 0, MAX_COUNT_RATE)
    if explicit is not None and side == "total":
        return explicit
    profile = _count_profile(model, event, goals)
    if profile is None or side not in ("home", "away", "total"):
        return None
    return {"home": profile.home, "away": profile.away, "total": profile.home + profile.away}[side]


def _estimate_special(question: Mapping[str, Any], model: Mapping[str, Any],
                      goals: GoalProfile | None) -> ModelEstimate | None:
    kind = question["kind"]
    if kind == "substitute_score_or_assist":
        side = question.get("side", "total")
        rates = _mapping(model.get("substitute_rates"))
        home = _number(rates.get("home"), 0, MAX_COUNT_RATE / 2)
        away = _number(rates.get("away"), 0, MAX_COUNT_RATE / 2)
        mean = home if side == "home" else away if side == "away" else (
            home + away if side == "total" and home is not None and away is not None else None
        )
        if mean is not None:
            return ModelEstimate(count_tail(mean, 1), "Poisson count from the supplied substitute rate.")
    if kind == "first_event":
        event, other_event = _question_event(question), _question_event(question, "other_event")
        if event is None or other_event is None or (
                event == other_event and question.get("side", "total") == question.get("other_side", "total")
        ):
            return None
        first = _event_intensity(model, event, goals, question.get("side", "total"))
        second = _event_intensity(model, other_event, goals, question.get("other_side", "total"))
        fraction = _number(question.get("duration_minutes", 90), 0, 90)
        if first is None or second is None or fraction is None:
            return None
        total = first + second
        window = fraction / 90
        probability = first / total * (-math.expm1(-total * window)) if total else 0.0
        notes = ("No qualifying event settles as NO.",)
        if question.get("requires_both_events") is True:
            probability -= math.exp(-second * window) * (-math.expm1(-first * window))
            notes += ("Both event types must occur during the window.",)
        return ModelEstimate(_unit(probability), "Competing Poisson event rates.", notes)
    if kind == "any_event":
        events = question.get("events")
        if not isinstance(events, (list, tuple)) or not events or not all(
                isinstance(event, str) and event for event in events):
            return None
        base_rates = _mapping(model.get("event_base_rates"))
        probabilities = []
        for event in dict.fromkeys(events):
            if event == "shots":
                event = _question_event({"event": event, "include_blocked": question.get("include_blocked")})
                if event is None:
                    return None
            probability = _number(base_rates.get(event), 0, 1)
            if probability is None:
                rate = _event_intensity(model, event, goals)
                if rate is None:
                    return None
                probability = count_tail(rate, 1)
            probabilities.append(probability)
        return ModelEstimate(1 - math.prod(1 - p for p in probabilities),
                             "Union of supplied event rates, assuming independence.")
    return None


def estimate(question: Mapping[str, Any], model: Mapping[str, Any],
             anchors: Mapping[str, float] | None = None) -> ModelEstimate | None:
    """Price a typed question from evidence available before its deadline."""
    kind = question.get("kind")
    if not isinstance(kind, str) or kind not in SUPPORTED_KINDS:
        return None
    goals = None
    if kind in GOAL_KINDS or kind in {"count", "count_compare", "both_teams_count",
                                      "event_time", "first_event", "any_event"}:
        goals = _goal_profile(model, anchors or {})
    result = None
    if kind in GOAL_KINDS and goals is not None:
        result = _estimate_goals(question, model, goals)
    elif kind in COUNT_KINDS:
        result = _estimate_counts(question, model, goals)
    elif kind in PLAYER_KINDS:
        result = _estimate_player(question, model)
    elif kind in SPECIAL_KINDS:
        result = _estimate_special(question, model, goals)
    if result is not None:
        return result
    question_id = question.get("id")
    historical = None
    if isinstance(question_id, str):
        historical = _number(_mapping(model.get("base_rates")).get(question_id), 0, 1)
    if historical is not None:
        return ModelEstimate(historical, "Supplied historical rate for this exact question.")
    return None
