import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

from cup_forecast.decision import choose
from cup_forecast.markets import MarketEstimate


CUTOFF = datetime(2026, 7, 19, 19, 10, tzinfo=timezone.utc)
QUESTION = {"id": "q"}


def research(probability, **fields):
    return {
        "question_id": "q", "reviewer": "Independent review", "probability": probability,
        "as_of": "2026-07-19T19:00:00Z", "rationale": "Checked the question and official match logs.",
        "verified": True, **fields,
    }


def model(probability):
    return SimpleNamespace(probability=probability, reason="Count model.", notes=())


class DecisionTests(unittest.TestCase):
    def test_medium_confidence_shrinks_toward_market_by_thirty_percent(self):
        market = MarketEstimate(0.50, "Direct market.", ("Book A",))
        result = choose(QUESTION, market, model(0.60), [], CUTOFF)
        self.assertEqual(result.status, "forecast")
        self.assertEqual(result.confidence, "medium")
        self.assertAlmostEqual(result.probability, 0.57)

    def test_high_confidence_keeps_corroborated_estimate(self):
        market = MarketEstimate(0.50, "Direct market.", ("Book A",))
        result = choose(QUESTION, market, model(0.54), [], CUTOFF)
        self.assertEqual(result.confidence, "high")
        self.assertAlmostEqual(result.probability, 0.54)

    def test_low_confidence_pulls_more_strongly_toward_proxy(self):
        market = MarketEstimate(0.50, "Adjacent proxy.", ("Book A",), kind="market_adjacent")
        result = choose(QUESTION, market, model(0.60), [], CUTOFF)
        self.assertEqual(result.confidence, "low")
        self.assertAlmostEqual(result.probability, 0.54)

    def test_large_disagreement_produces_a_reviewable_draft(self):
        market = MarketEstimate(0.50, "Direct market.", ("Book A",))
        result = choose(QUESTION, market, model(0.70), [], CUTOFF)
        self.assertEqual(result.status, "needs_review")
        self.assertIsNone(result.probability)
        self.assertAlmostEqual(result.estimates["proposed"], 0.58)

    def test_verified_override_retains_preceding_evidence(self):
        market = MarketEstimate(0.50, "Direct market.", ("Book A",))
        row = research(0.12, override=True, reference="Lineup report")
        result = choose(QUESTION, market, model(0.82), [row], CUTOFF)
        self.assertEqual(result.status, "forecast")
        self.assertEqual(result.probability, 0.12)
        self.assertEqual(result.estimates["model"], 0.82)
        self.assertIn("Lineup report", result.sources)

    def test_future_unverified_and_superseded_reviews_do_not_affect_prediction(self):
        rows = [
            research(0.20, as_of="2026-07-19T18:50:00Z"),
            research(0.29),
            research(0.91, as_of="2026-07-19T19:30:00Z", override=True),
            research(0.90, reviewer="Unreviewed", verified=False),
            research(0.93, reviewer="Unexplained", rationale="", override=True),
        ]
        result = choose(QUESTION, None, None, rows, CUTOFF)
        self.assertEqual(result.probability, 0.29)
        self.assertEqual(result.baseline_kind, "verified_research")
        self.assertEqual(result.estimates["unverified_research:Unreviewed"], 0.90)
        self.assertNotIn(0.91, result.estimates.values())

    def test_missing_evidence_never_becomes_a_placeholder(self):
        result = choose(QUESTION, None, None, [], CUTOFF)
        self.assertEqual(result.status, "needs_review")
        self.assertIsNone(result.probability)


if __name__ == "__main__":
    unittest.main()
