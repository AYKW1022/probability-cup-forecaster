from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cup_forecast.data import DataError, choose_snapshot, load_bundle, parse_utc


def sample() -> dict:
    return {
        "fixtures": [
            {"id": "f1", "home": "North", "away": "South", "kickoff": "2026-06-18T19:00:00Z"},
            {"id": "f2", "home": "East", "away": "West", "kickoff": "2026-06-18T20:00:00Z"},
        ],
        "questions": [{"id": "q1", "fixture_id": "f1", "text": "Over two?", "kind": "team_goals"}],
        "snapshots": [
            {"id": "early", "fixture_id": "f1", "as_of": "2026-06-18T17:00:00Z"},
            {
                "id": "confirmed",
                "fixture_id": "f1",
                "as_of": "2026-06-18T20:00:00+02:00",
                "stage": "lineups",
            },
            {"id": "tie", "fixture_id": "f1", "as_of": "2026-06-18T18:00:00Z"},
            {"id": "future", "fixture_id": "f1", "as_of": "2026-06-18T18:59:01Z"},
            {"id": "other", "fixture_id": "f2", "as_of": "2026-06-18T18:50:00Z"},
        ],
    }


class BundleTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name) / "bundle.json"

    def load(self, document):
        self.path.write_text(json.dumps(document), encoding="utf-8")
        return load_bundle(self.path)

    def test_parse_utc_normalizes_zone_and_rejects_naive(self):
        expected = datetime(2026, 6, 18, 17, 0, tzinfo=timezone.utc)
        self.assertEqual(parse_utc("2026-06-18T19:00:00+02:00"), expected)
        with self.assertRaises(DataError):
            parse_utc("2026-06-18T19:00:00")

    def test_defaults_preserve_model_fields(self):
        document = sample()
        document["questions"][0]["threshold"] = 3
        bundle = self.load(document)
        self.assertEqual(bundle.questions[0]["settlement"], "confirmed")
        self.assertEqual(bundle.questions[0]["threshold"], 3)
        self.assertEqual(bundle.snapshots[0]["stage"], "pre_lineup")
        self.assertEqual(bundle.snapshots[0]["markets"], [])
        self.assertEqual(bundle.snapshots[0]["model"], {})

    def test_picks_eligible_snapshot_by_fixture_cutoff_and_stage(self):
        bundle = self.load(sample())
        cutoff = parse_utc("2026-06-18T18:59:00Z")
        self.assertEqual(choose_snapshot(bundle, "f1", cutoff)["id"], "tie")
        self.assertEqual(choose_snapshot(bundle, "f1", cutoff, stage="lineups")["id"], "confirmed")
        self.assertEqual(choose_snapshot(bundle, "f2", cutoff)["id"], "other")
        early = parse_utc("2026-06-18T17:00:00Z")
        self.assertEqual(choose_snapshot(bundle, "f1", early)["id"], "early")
        self.assertIsNone(choose_snapshot(bundle, "f1", early, stage="lineups"))

    def test_missing_evidence_is_valid(self):
        document = sample()
        del document["snapshots"]
        bundle = self.load(document)
        self.assertIsNone(choose_snapshot(bundle, "f1", parse_utc("2026-06-18T18:00:00Z")))

    def test_duplicate_ids_and_unknown_fixture_fail(self):
        document = sample()
        document["questions"].append(dict(document["questions"][0]))
        with self.assertRaisesRegex(DataError, r"questions\[1\]\.id duplicates"):
            self.load(document)

        document = sample()
        document["questions"][0]["fixture_id"] = "f99"
        with self.assertRaisesRegex(DataError, "unknown fixture"):
            self.load(document)

    def test_future_evidence_cannot_leak_through_snapshot(self):
        document = sample()
        document["snapshots"][0]["markets"] = [
            {"question_id": "q1", "as_of": "2026-06-18T17:01:00Z"},
        ]
        with self.assertRaisesRegex(DataError, "later than its enclosing snapshot"):
            self.load(document)

    def test_research_must_reference_question_for_this_fixture(self):
        document = sample()
        document["snapshots"][-1]["research"] = [
            {
                "question_id": "q1",
                "as_of": "2026-06-18T18:50:00Z",
                "reviewer": "model-a",
                "probability": 0.48,
            },
        ]
        with self.assertRaisesRegex(DataError, "must reference a question for 'f2'"):
            self.load(document)

    def test_nonfinite_numbers_and_duplicate_fields_fail_at_decode(self):
        for invalid in ('{"model": NaN}', '{"model": 1e999}', '{"model": 1, "model": 2}'):
            with self.subTest(invalid=invalid):
                self.path.write_text(invalid, encoding="utf-8")
                with self.assertRaises(DataError):
                    load_bundle(self.path)

    def test_missing_file_has_context(self):
        with self.assertRaisesRegex(DataError, "bundle.json"):
            load_bundle(self.path)


if __name__ == "__main__":
    unittest.main()
