"""Exercise the documented CLI and point-in-time selection end to end."""

import csv
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from cup_forecast.data import load_bundle, validate_bundle
from cup_forecast.engine import forecast_cards
from cup_forecast.evaluation import Result, evaluate
from cup_forecast.reporting import write_cards


ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.work = Path(self.directory.name)
        self.example = EXAMPLES / "tournament.json"

    def command(self, *args, expected=0):
        result = subprocess.run(
            [sys.executable, "-m", "cup_forecast", *(str(arg) for arg in args)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, expected, result.stderr)
        return result

    def test_all_fixtures_and_lineup_refresh(self):
        run = self.work / "all"
        self.command("forecast", "--all", "--input", self.example, "--out", run)
        with (run / "coverage.csv").open() as file:
            coverage = list(csv.DictReader(file))
        self.assertEqual(len(coverage), 4)
        self.assertEqual(coverage[-1]["status"], "no_questions")
        self.assertEqual(sum(int(row["forecasts"]) for row in coverage), 12)

        audit = [json.loads(line) for line in (run / "audit.jsonl").read_text().splitlines()]
        rows = {row["question_id"]: row for row in audit}
        self.assertIsNone(rows["nb-review"]["p_yes"])
        self.assertEqual(rows["nb-review"]["status"], "needs_review")
        self.assertEqual(rows["nb-player"]["forecast_stage"], "lineups")
        self.assertTrue(any("0% start chance" in note for note in rows["nb-player"]["notes"]))

        preview = self.work / "preview"
        self.command("forecast", "--fixture", "northbridge-seabrook", "--stage", "pre_lineup",
                     "--input", self.example, "--out", preview)
        early = {
            row["question_id"]: row for row in [
                json.loads(line) for line in (preview / "audit.jsonl").read_text().splitlines()
            ]
        }
        self.assertGreater(early["nb-player"]["p_yes"], rows["nb-player"]["p_yes"])
        self.assertEqual(early["nb-player"]["snapshot_id"], "nb-preview")

        self.command("forecast", "--all", "--input", self.example, "--out", run)
        conflict = self.command("forecast", "--fixture", "northbridge-seabrook",
                                "--input", self.example, "--out", run, expected=1)
        self.assertIn("output already exists", conflict.stderr)
        self.assertTrue((preview / "report.md").is_file())

    def test_brief_reviews_and_odds_import(self):
        brief = self.command("brief", "--fixture", "northbridge-seabrook", "--input", self.example)
        self.assertIn("nb-first-goal", brief.stdout)
        self.assertIn('"verified": false', brief.stdout)

        reviewed = self.work / "reviewed.json"
        self.command("add-reviews", "--fixture", "northbridge-seabrook", "--input", self.example,
                     "--file", EXAMPLES / "review.json", "--captured-at", "2026-07-01T18:26:00Z",
                     "--out", reviewed)
        card, = forecast_cards(load_bundle(reviewed), fixture_id="northbridge-seabrook")
        timing = next(row for row in card.forecasts if row.question_id == "nb-first-goal")
        self.assertIn("research:timing-market-check", timing.estimates)

        with_odds = self.work / "with-odds.json"
        self.command("import-odds", "--input", self.example, "--response", EXAMPLES / "odds-response.json",
                     "--captured-at", "2026-07-03T18:31:00Z", "--out", with_odds)
        card, = forecast_cards(load_bundle(with_odds), fixture_id="oakvale-redford")
        self.assertEqual(set(card.goal_anchors), {"home_win", "draw", "away_win", "over_2_5"})
        self.assertEqual(card.snapshot["stage"], "lineups")

    def test_build_bundle_from_schedule_and_forecast_generated_questions(self):
        generated = self.work / "generated.json"
        self.command("from-schedule", "--schedule", EXAMPLES / "fixtures.csv",
                     "--captured-at", "2026-07-01T16:00:00Z", "--out", generated)
        bundle = load_bundle(generated)
        self.assertEqual(len(bundle.fixtures), 3)
        self.assertEqual(len(bundle.questions), 18)
        cards = forecast_cards(bundle)
        self.assertTrue(all(row.status == "forecast" for card in cards for row in card.forecasts))
        first_match = {row.question_id.split(":")[-1]: row.probability for row in cards[0].forecasts}
        self.assertAlmostEqual(sum(first_match[key] for key in ("home", "draw", "away")), 1.0)

    def test_replay_scores_only_eligible_questions(self):
        report = self.command("replay", "--input", self.example, "--all",
                              "--minutes-before-kickoff", 60,
                              "--outcomes", EXAMPLES / "outcomes.json")
        early = json.loads(report.stdout)
        self.assertEqual(early["fixtures"], 4)
        self.assertLess(early["scored_questions"], early["settled_questions"])
        self.assertEqual(early["paired_model_only"]["questions"], early["scored_questions"])

    def test_104_fixtures_and_strictly_pre_kickoff_evidence(self):
        document = {"fixtures": [], "questions": [], "snapshots": []}
        results = {}
        for index in range(104):
            fixture_id = f"fixture-{index:03}"
            question_id = f"question-{index:03}"
            document["fixtures"].append({
                "id": fixture_id, "home": "Home", "away": "Away",
                "kickoff": "2026-07-01T19:00:00Z", "stage": "group",
            })
            document["questions"].append({
                "id": question_id, "fixture_id": fixture_id, "text": "Will a penalty be scored?",
                "kind": "binary",
            })
            document["snapshots"].extend([
                {"fixture_id": fixture_id, "as_of": "2026-07-01T18:45:00Z",
                 "model": {"base_rates": {question_id: 0.20}}},
                {"fixture_id": fixture_id, "as_of": "2026-07-01T19:00:00Z",
                 "model": {"base_rates": {question_id: 1.0}}},
            ])
            results[question_id] = Result(0, 0.05, None)
        cards = forecast_cards(validate_bundle(document))
        write_cards(cards, self.work / "all-104")
        self.assertEqual(len(cards), 104)
        self.assertTrue(all(card.forecasts[0].probability == 0.20 for card in cards))
        report = evaluate(cards, results)
        self.assertEqual(report["mean_brier"], 0.04)
        self.assertEqual(report["paired_model_only"]["match_bootstrap_95"], [0.0, 0.0])
        self.assertEqual(report["relative_brier_points"]["total"], 104.0)

    def test_unconfirmed_shot_scope_blocks_an_exact_quote(self):
        document = json.loads(self.example.read_text())
        question = next(item for item in document["questions"] if item["id"] == "nb-shots")
        question.pop("include_blocked")
        question.update(kind="any_event", events=["shots", "cards"])
        question.pop("event")
        document["snapshots"][1]["markets"].append({
            "question_id": "nb-shots", "as_of": "2026-07-01T18:10:00Z",
            "source": "Book", "prices": {"yes": 1.25, "no": 5.0},
        })
        card, = forecast_cards(validate_bundle(document), fixture_id="northbridge-seabrook")
        shot_forecast = next(row for row in card.forecasts if row.question_id == "nb-shots")
        self.assertEqual(shot_forecast.status, "needs_review")
        self.assertIsNone(shot_forecast.probability)

    def test_void_player_and_unopened_question_are_excluded(self):
        document = json.loads(self.example.read_text())
        question = next(item for item in document["questions"] if item["id"] == "nb-player")
        question["settles_if_absent"] = False
        document["snapshots"][1]["model"]["lineups"]["nb-9"] = "out"
        document["snapshots"][1]["markets"].append({
            "question_id": "nb-player", "as_of": "2026-07-01T18:10:00Z",
            "source": "Book", "prices": {"yes": 2.0, "no": 2.0},
        })
        unopened = next(item for item in document["questions"] if item["id"] == "nb-review")
        unopened["opens_at"] = "2026-07-01T19:00:00Z"
        card, = forecast_cards(validate_bundle(document), fixture_id="northbridge-seabrook")
        rows = {row.question_id: row for row in card.forecasts}
        self.assertIsNone(rows["nb-player"].probability)
        self.assertNotIn("nb-review", rows)
        self.assertEqual(card.unopened_questions, 1)

    def test_conflicting_market_outcome_cannot_price_the_other_team(self):
        document = json.loads(self.example.read_text())
        for item in document["snapshots"][1]["markets"]:
            if item["question_id"] == "nb-win":
                item["outcome"] = "away"
        card, = forecast_cards(validate_bundle(document), fixture_id="northbridge-seabrook")
        row = next(row for row in card.forecasts if row.question_id == "nb-win")
        self.assertIsNone(row.market_probability)
        self.assertIsNotNone(row.model_only_probability)


if __name__ == "__main__":
    unittest.main()
