"""Exercise the public results page with fictional forecast records."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tools.build_results import ROOT, render_results


def sample_results():
    return {
        "event": "Example Probability Cup",
        "ranking": {
            "place": 7, "entrants": 600, "rbp": 891.43, "settled_forecasts": 4,
            "avg_rbp_gap": 3.85, "gap_percentile": 88,
        },
        "source": "https://play.sportspredict.com/probability-events/example/performance-summary",
        "matches": [
            {
                "date": "2026-07-01",
                "home": "Northbridge",
                "away": "Seabrook",
                "label": "Quarterfinal",
                "settled_forecasts": 3,
                "rbp": 18.23,
                "forecasts": [
                    {"question": "Will it finish 0–0?", "probability": 0, "crowd": 12, "outcome": "NO", "rbp": 1.23},
                    {"question": "Will there be a goal?", "probability": 100, "crowd": None, "outcome": "YES", "rbp": None},
                ],
            },
            {
                "date": None,
                "home": "Eastfield",
                "away": "Westport",
                "rbp": None,
                "forecasts": [],
            },
        ],
    }


class ResultsPageTests(unittest.TestCase):
    def test_published_page_matches_full_settled_archive(self):
        data = json.loads((ROOT / "docs/results-data.json").read_text(encoding="utf-8"))
        matches = data["matches"]
        self.assertEqual(len(matches), data["ranking"]["matches_played"])
        self.assertEqual(sum(len(match["forecasts"]) for match in matches), data["ranking"]["settled_forecasts"])
        self.assertTrue(all(len(match["forecasts"]) == match["settled_forecasts"] for match in matches))
        self.assertEqual(
            (ROOT / "docs/results.md").read_text(encoding="utf-8"),
            render_results(data),
        )

    def test_personal_results_and_partial_coverage(self):
        page = render_results(sample_results())
        self.assertIn("# My Example Probability Cup results", page)
        self.assertIn("| Global finish | 7 of 600 |", page)
        self.assertIn("| Average RBP gap against the crowd | +3.85 per forecast |", page)
        self.assertIn("2 forecasts** across **2 match records", page)
        self.assertIn("SportsPredict reports 4 settled forecasts", page)
        self.assertIn("[Northbridge vs. Seabrook · Quarterfinal](#match-001) | 2 of 3 | +18.23", page)
        self.assertIn('<a name="match-001"></a>', page)
        self.assertIn("<details><summary>View 2 forecasts</summary>", page)
        self.assertIn("| Will it finish 0–0? | 0% | 12% | NO | +1.23 |", page)
        self.assertIn("| Will there be a goal? | 100% | — | YES | — |", page)
        self.assertIn("Question-level forecasts were unavailable for this match.", page)

    def test_source_values_cannot_change_table_markup(self):
        data = sample_results()
        data["matches"][0]["forecasts"][0]["question"] = "Goal | assist\n<script> & [link]"
        page = render_results(data)
        self.assertIn(r"Goal \| assist &lt;script&gt; &amp; \[link\]", page)

    def test_rejects_invalid_or_missing_personal_percentage(self):
        for value in (None, 101, -1, float("nan"), "75", True):
            with self.subTest(value=value):
                data = sample_results()
                data["matches"][0]["forecasts"][0]["probability"] = value
                with self.assertRaises(ValueError):
                    render_results(data)

    def test_command_preserves_previous_page_on_invalid_input(self):
        program = ROOT / "tools/build_results.py"
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            source = directory / "matches.json"
            destination = directory / "results.md"
            command = [sys.executable, str(program), "--input", str(source), "--out", str(destination)]
            source.write_text(json.dumps(sample_results()), encoding="utf-8")
            subprocess.run(command, cwd=directory, check=True)
            original = destination.read_text(encoding="utf-8")
            source.write_text("{", encoding="utf-8")
            failed = subprocess.run(command, cwd=directory, capture_output=True)
            self.assertNotEqual(failed.returncode, 0)
            self.assertEqual(destination.read_text(encoding="utf-8"), original)


if __name__ == "__main__":
    unittest.main()
