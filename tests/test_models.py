import math
import unittest

from cup_forecast.models import count_tail, estimate


class CountDistributionTests(unittest.TestCase):
    def test_poisson_and_negative_binomial_reference_tails(self):
        self.assertAlmostEqual(count_tail(2, 3), 1 - 5 * math.exp(-2))
        self.assertAlmostEqual(count_tail(2, 2, dispersion=1), (2 / 3) ** 2)
        self.assertEqual(count_tail(0, 1), 0)
        self.assertEqual(count_tail(0, 0), 1)
        with self.assertRaises(ValueError):
            count_tail(float("nan"), 3)

    def test_negative_binomial_team_total_composes_both_distributions(self):
        inputs = {"team_counts": {"cards": {"home": 2, "away": 2, "dispersion": 1}}}
        question = {"kind": "count", "event": "cards", "side": "total", "threshold": 5}
        forecast = estimate(question, inputs)
        self.assertAlmostEqual(forecast.probability, count_tail(4, 5, dispersion=2))

    def test_count_comparison_partitions_win_draw_loss(self):
        inputs = {"team_counts": {"corners": {"home": 5.1, "away": 3.2, "dispersion": 4}}}
        question = {"kind": "count_compare", "event": "corners", "side": "home"}
        home, tie, away = (
            estimate({**question, "operator": comparison}, inputs).probability
            for comparison in ("gt", "eq", "lt")
        )
        self.assertAlmostEqual(home + tie + away, 1)
        self.assertGreater(home, away)

    def test_shots_regression_keeps_blocked_and_unblocked_rates_separate(self):
        question = {"kind": "count", "event": "shots", "threshold": 20}
        counted = {"team_counts": {"shots": {"home": 15, "away": 11}}}
        excluded = {"team_counts": {**counted["team_counts"],
                                    "shots_unblocked": {"home": 10, "away": 8.5}}}
        self.assertIsNone(estimate(question, excluded))
        self.assertIsNone(estimate({**question, "include_blocked": False}, counted))
        all_shots = estimate({**question, "include_blocked": True}, excluded)
        unblocked = estimate({**question, "include_blocked": False}, excluded)
        self.assertAlmostEqual(all_shots.probability, count_tail(26, 20))
        self.assertAlmostEqual(unblocked.probability, count_tail(18.5, 20))
        self.assertGreater(all_shots.probability, unblocked.probability)

    def test_counts_can_pool_a_team_rate_with_its_prior(self):
        inputs = {"team_counts": {"cards": {
            "home": 4, "away": 3, "base_rate_home": 2, "base_rate_away": 3,
            "sample_size": 5, "prior_strength": 5,
        }}}
        question = {"kind": "count", "event": "cards", "side": "home", "threshold": 3}
        forecast = estimate(question, inputs)
        self.assertAlmostEqual(forecast.probability, count_tail(3, 3))
        self.assertTrue(any("prior" in note for note in forecast.notes))


class GoalModelTests(unittest.TestCase):
    def test_regulation_grid_is_coherent_and_uses_low_score_correction(self):
        inputs = {"goal_rates": {"home": 1.5, "away": 0.9}, "dixon_coles_rho": -0.12}
        win_draw_loss = [estimate({"kind": "match_result", "outcome": outcome}, inputs).probability
                         for outcome in ("home", "draw", "away")]
        nil_nil = estimate({"kind": "exact_score", "home_goals": 0, "away_goals": 0}, inputs)
        self.assertAlmostEqual(sum(win_draw_loss), 1)
        self.assertAlmostEqual(nil_nil.probability, math.exp(-2.4) * (1 + 1.5 * 0.9 * 0.12))
        self.assertGreater(win_draw_loss[0], win_draw_loss[2])

    def test_prices_can_supply_market_implied_rates(self):
        anchors = {"over_2_5": 0.56, "home_win": 0.61, "away_win": 0.15}
        over = estimate({"kind": "total_goals", "threshold": 3}, {}, anchors)
        home = estimate({"kind": "match_result", "outcome": "home"}, {}, anchors)
        away = estimate({"kind": "match_result", "outcome": "away"}, {}, anchors)
        self.assertAlmostEqual(over.probability, 0.56, places=7)
        self.assertAlmostEqual(home.probability - away.probability, 0.46, places=7)

    def test_advancement_split_accounts_for_extra_time_and_penalties(self):
        inputs = {"goal_rates": {"home": 1.2, "away": 1.2}, "penalty_home_win": 0.55}
        regulation = estimate({"kind": "match_result", "outcome": "home"}, inputs)
        home_advances = estimate({"kind": "advance", "side": "home"}, inputs)
        away_advances = estimate({"kind": "advance", "side": "away"}, inputs)
        self.assertGreater(home_advances.probability, regulation.probability)
        self.assertGreater(home_advances.probability, 0.5)
        self.assertAlmostEqual(home_advances.probability + away_advances.probability, 1)

    def test_event_window_interpolates_supplied_cumulative_profile(self):
        inputs = {"goal_rates": {"home": 1.4, "away": 1.1}, "event_timing": {
            "goals": {"minutes": [0, 20, 45, 90], "cumulative": [0, 0.2, 0.5, 1]},
        }}
        forecast = estimate({"kind": "first_goal_before", "end_minute": 22}, inputs)
        self.assertAlmostEqual(forecast.probability, 1 - math.exp(-2.5 * 0.224))

    def test_recent_form_skips_dissimilar_lineups(self):
        inputs = {"recent_form": {
            "league_goals_per_team": 1.4, "prior_matches": 0,
            "home": [{"xg_for": 15, "xg_against": 0, "lineup_overlap": 6},
                     {"xg_for": 1.8, "xg_against": 1.1, "lineup_overlap": 8}],
            "away": [{"xg_for": 0.9, "xg_against": 1.5, "lineup_overlap": 9}],
        }}
        forecast = estimate({"kind": "total_goals", "threshold": 3}, inputs)
        self.assertAlmostEqual(forecast.probability, count_tail((1.8 * 1.5 + 0.9 * 1.1) / 1.4, 3))
        self.assertIn("recency-weighted xG", forecast.notes[0])


class PlayerAndRareEventTests(unittest.TestCase):
    def setUp(self):
        self.player = {"p1": {"start_probability": 0.75, "starter_minutes": 80,
                              "bench_minutes": 22, "events_per90": {"shots_on_target": 1.6}}}
        self.question = {"kind": "player_count", "event": "shots_on_target",
                         "player_id": "p1", "threshold": 1}

    def test_confirmed_bench_overrides_pregame_start_probability(self):
        early = estimate(self.question, {"player_rates": self.player})
        later = estimate(self.question, {"player_rates": self.player, "lineups": {"p1": "bench"}})
        self.assertLess(later.probability, early.probability)
        self.assertAlmostEqual(later.probability, 1 - math.exp(-1.6 * 22 / 90))

    def test_confirmed_absence_respects_settlement(self):
        inputs = {"lineups": {"p1": "out"}}
        self.assertIsNone(estimate(self.question, inputs))
        settles = estimate({**self.question, "settles_if_absent": True}, inputs)
        self.assertEqual(settles.probability, 0)

    def test_void_rules_condition_on_appearing(self):
        self.player["p1"]["bench_appearance_probability"] = 0.4
        inputs = {"player_rates": self.player, "lineups": {"p1": "bench"}}
        settles = estimate({**self.question, "settles_if_absent": True}, inputs)
        voids = estimate({**self.question, "settles_if_absent": False}, inputs)
        self.assertAlmostEqual(settles.probability, 0.4 * voids.probability)

    def test_half_specific_player_forecast_uses_eligible_minutes(self):
        inputs = {"player_rates": self.player, "lineups": {"p1": "starting"}}
        first = estimate({**self.question, "period": "first_half"}, inputs)
        second = estimate({**self.question, "period": "second_half"}, inputs)
        self.assertAlmostEqual(first.probability, count_tail(1.6 * 45 / 90, 1))
        self.assertAlmostEqual(second.probability, count_tail(1.6 * 35 / 90, 1))

    def test_race_events_account_for_neither_occurring(self):
        question = {"kind": "first_event", "event": "card", "other_event": "goal",
                    "duration_minutes": 45}
        inputs = {"event_rates": {"card": 1.8, "goal": 2.2}}
        probability = 1.8 / 4 * (1 - math.exp(-2))
        self.assertAlmostEqual(estimate(question, inputs).probability, probability)
        with_both_events = estimate({**question, "requires_both_events": True}, inputs)
        self.assertAlmostEqual(with_both_events.probability,
                               probability - math.exp(-1.1) * (1 - math.exp(-0.9)))

    def test_binary_rate_requires_supplied_evidence(self):
        question = {"id": "monitor", "kind": "binary"}
        self.assertIsNone(estimate(question, {}))
        self.assertEqual(estimate(question, {"base_rates": {"monitor": 0.39}}).probability, 0.39)

    def test_any_event_combines_probabilities_without_double_counting(self):
        inputs = {"event_base_rates": {"penalties": 0.25, "red_cards": 0.2}}
        question = {"kind": "any_event", "events": ["penalties", "red_cards"]}
        self.assertAlmostEqual(estimate(question, inputs).probability, 1 - 0.75 * 0.8)


if __name__ == "__main__":
    unittest.main()
