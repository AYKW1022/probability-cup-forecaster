import math
import unittest
from datetime import datetime, timezone

from cup_forecast.markets import fair_prices, goal_anchors, market_baseline


CUTOFF = datetime(2026, 7, 19, 19, 10, tzinfo=timezone.utc)
GAME_TIME = "2026-07-19T19:00:00Z"


def quote(source, prices, **fields):
    return {
        "source": source,
        "as_of": GAME_TIME,
        "question_id": "q",
        "prices": prices,
        **fields,
    }


class MarketTests(unittest.TestCase):
    def test_decimal_and_american_odds_remove_margin(self):
        self.assertAlmostEqual(fair_prices({"yes": 2.00, "no": 2.00})["yes"], 0.5)
        values = fair_prices({"over": -150, "under": 130}, "american")
        self.assertAlmostEqual(values["over"], 0.6 / (0.6 + 100 / 230))
        self.assertAlmostEqual(sum(values.values()), 1.0)

    def test_one_sided_odds_and_incomplete_result_are_rejected(self):
        rows = [quote("A", {"yes": 2.20}), quote("B", {"home": 2.20, "draw": 4.0})]
        question = {"id": "q", "kind": "match_result", "outcome": "home"}
        self.assertIsNone(market_baseline(question, rows, CUTOFF))

    def test_declared_push_and_regulation_prices_cannot_price_different_events(self):
        rows = [
            quote("A", {"yes": 2.1, "no": 1.8}, push_possible=True),
            quote("B", {"home": 2.1, "draw": 3.9, "away": 4.2}, market_key="match_result"),
        ]
        self.assertIsNone(market_baseline({"id": "q", "kind": "advance", "side": "home"}, rows, CUTOFF))

    def test_uses_only_latest_eligible_quote_from_each_source(self):
        rows = [
            quote("A", {"yes": 0.60, "no": 0.40}, odds_format="probability"),
            quote(
                "A", {"yes": 0.40, "no": 0.60}, odds_format="probability",
                as_of="2026-07-19T18:59:00Z",
            ),
            quote(
                "A", {"yes": 0.80, "no": 0.20}, odds_format="probability",
                as_of="2026-07-19T19:30:00Z",
            ),
        ]
        result = market_baseline({"id": "q"}, rows, CUTOFF)
        self.assertAlmostEqual(result.probability, 0.60)
        self.assertEqual(result.source_count, 1)

    def test_exact_market_is_preferred_and_outlier_is_excluded(self):
        rows = [
            quote("A", {"over": 1.90, "under": 1.90}, relation="adjacent", threshold=4),
            quote("A", {"yes": 0.52, "no": 0.48}, odds_format="probability"),
            quote("B", {"yes": 0.53, "no": 0.47}, odds_format="probability"),
            quote("C", {"yes": 0.90, "no": 0.10}, odds_format="probability"),
        ]
        result = market_baseline({"id": "q", "threshold": 5}, rows, CUTOFF)
        self.assertAlmostEqual(result.probability, 0.525)
        self.assertEqual(result.sources, ("A", "B"))
        self.assertEqual(result.kind, "market_direct")
        self.assertIn("outlying", " ".join(result.notes))

    def test_adjacent_count_inverts_quoted_tail(self):
        mean = 1.75
        over = 1 - math.exp(-mean) * (1 + mean)
        rows = [
            quote(
                "A", {"over": over, "under": 1 - over}, odds_format="probability",
                relation="adjacent", threshold=2, event="shots_on_target",
            ),
        ]
        question = {"id": "q", "event": "shots_on_target", "threshold": 1}
        result = market_baseline(question, rows, CUTOFF)
        self.assertAlmostEqual(result.probability, 1 - math.exp(-mean))
        self.assertEqual(result.kind, "market_adjacent")
        self.assertIsNone(market_baseline({**question, "event": "corners"}, rows, CUTOFF))

    def test_exact_under_uses_complementary_integer_threshold(self):
        rows = [quote("A", {"over": 0.60, "under": 0.40}, odds_format="probability", threshold=3)]
        question = {"id": "q", "threshold": 2, "direction": "at_most"}
        self.assertAlmostEqual(market_baseline(question, rows, CUTOFF).probability, 0.40)

    def test_unsupported_adjacent_dispersion_leaves_the_question_unpriced(self):
        rows = [
            quote("A", {"over": 1.90, "under": 1.90}, relation="adjacent", threshold=2, dispersion=1e-8),
        ]
        self.assertIsNone(market_baseline({"id": "q", "threshold": 1}, rows, CUTOFF))

    def test_time_bands_interpolate_after_normalization(self):
        rows = [
            quote(
                "A", {"early": 0.323, "next": 0.135, "late": 0.342, "none": 0.20},
                odds_format="probability", relation="timing",
                bands={"early": [0, 20], "next": [20, 30], "late": [30, 90], "none": None},
            ),
        ]
        result = market_baseline({"id": "q", "kind": "first_goal_before", "minute": 22}, rows, CUTOFF)
        self.assertAlmostEqual(result.probability, 0.35)
        self.assertEqual(result.kind, "market_timing")

    def test_goal_anchors_preserve_a_coherent_three_way_market(self):
        rows = [
            quote("Pinnacle", {"home": 2.0, "draw": 3.4, "away": 4.0}, market_key="match_result"),
            quote("B", {"home": 2.2, "draw": 3.2, "away": 4.0}, market_key="match_result"),
            quote("A", {"over": 2.0, "under": 2.0}, market_key="total_goals_2_5"),
            quote("C", {"home": 1.5, "draw": 4.0, "away": 6.0},
                  market_key="match_result", period="first_half"),
        ]
        anchors = goal_anchors(rows, CUTOFF)
        self.assertAlmostEqual(anchors["home_win"] + anchors["draw"] + anchors["away_win"], 1.0)
        self.assertAlmostEqual(anchors["over_2_5"], 0.5)
        self.assertAlmostEqual(anchors["home_win"], goal_anchors(rows[:-1], CUTOFF)["home_win"])


if __name__ == "__main__":
    unittest.main()
