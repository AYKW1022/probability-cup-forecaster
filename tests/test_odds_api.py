from copy import deepcopy
from io import BytesIO
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse

from cup_forecast.data import DataError, choose_snapshot, parse_utc, validate_bundle
from cup_forecast.markets import goal_anchors, market_baseline
from cup_forecast.odds_api import fetch_odds, import_odds


CAPTURED_AT = parse_utc("2026-06-18T18:00:00Z")


def bundle():
    return validate_bundle({
        "fixtures": [{
            "id": "f1",
            "home": "North",
            "away": "South",
            "odds_home": "North City",
            "kickoff": "2026-06-18T19:00:00Z",
        }],
        "questions": [
            {"id": "win", "fixture_id": "f1", "text": "Home win?",
             "kind": "match_result", "outcome": "home"},
            {"id": "over", "fixture_id": "f1", "text": "Three or more goals?",
             "kind": "total_goals", "threshold": 3},
            {"id": "under", "fixture_id": "f1", "text": "Two or fewer goals?",
             "kind": "total_goals", "threshold": 2, "direction": "at_most"},
            {"id": "half", "fixture_id": "f1", "text": "Leading at the half?",
             "kind": "match_result", "outcome": "home", "period": "first_half"},
            {"id": "other-line", "fixture_id": "f1", "text": "Four or more goals?",
             "kind": "total_goals", "threshold": 4},
            {"id": "unclear", "fixture_id": "f1", "text": "Home win?",
             "kind": "match_result", "outcome": "home", "settlement": "ambiguous"},
        ],
        "snapshots": [{
            "id": "lineup-post",
            "fixture_id": "f1",
            "as_of": "2026-06-18T17:00:00Z",
            "stage": "lineups",
            "model": {"goal_rates": {"home": 1.6, "away": 0.9}},
            "markets": [{
                "question_id": "win", "source": "Desk", "prices": {"yes": 1.7, "no": 2.1},
                "as_of": "2026-06-18T16:55:00Z",
            }],
            "research": [{
                "question_id": "win", "reviewer": "Model A", "probability": 0.55,
                "as_of": "2026-06-18T16:56:00Z",
            }],
        }],
    })


def feed():
    return [{
        "id": "provider-id",
        "sport_key": "soccer_league",
        "commence_time": "2026-06-18T19:10:00Z",
        "home_team": "NORTH CITY",
        "away_team": "South",
        "bookmakers": [{
            "key": "pinnacle",
            "title": "Pinnacle",
            "last_update": "2026-06-18T17:50:00Z",
            "markets": [
                {
                    "key": "h2h",
                    "last_update": "2026-06-18T17:55:00Z",
                    "outcomes": [
                        {"name": "North City", "price": 1.9},
                        {"name": "South", "price": 4.5},
                        {"name": "Draw", "price": 3.6},
                    ],
                },
                {
                    "key": "totals",
                    "outcomes": [
                        {"name": "Over", "point": 2.5, "price": 2.0},
                        {"name": "Under", "point": 2.5, "price": 1.9},
                        {"name": "Over", "point": 3.5, "price": 2.5},
                    ],
                },
            ],
        }],
    }]


class OddsImportTests(unittest.TestCase):
    def test_imports_exact_props_and_anchors_while_preserving_full_snapshot(self):
        base = bundle()
        updated, count = import_odds(base, feed(), captured_at=CAPTURED_AT)
        self.assertEqual(count, 5)
        self.assertEqual(len(base.snapshots), 1)
        snapshot = choose_snapshot(updated, "f1", CAPTURED_AT)
        self.assertEqual(snapshot["stage"], "lineups")
        self.assertEqual(snapshot["model"], base.snapshots[0]["model"])
        self.assertEqual(snapshot["research"], base.snapshots[0]["research"])
        self.assertEqual(snapshot["markets"][0]["source"], "Desk")
        quotes = snapshot["markets"][1:]
        self.assertEqual({q["market_key"] for q in quotes if "market_key" in q},
                         {"match_result", "total_goals_2_5"})
        target_quotes = {q["question_id"]: q for q in quotes if "question_id" in q}
        self.assertEqual({key: row["outcome"] for key, row in target_quotes.items()},
                         {"win": "home", "over": "over", "under": "under"})
        self.assertEqual(target_quotes["win"]["source_kind"], "sharp")
        self.assertEqual(target_quotes["win"]["prices"], {"home": 1.9, "draw": 3.6, "away": 4.5})
        self.assertEqual(parse_utc(target_quotes["win"]["as_of"]), parse_utc("2026-06-18T17:55:00Z"))
        self.assertEqual(parse_utc(target_quotes["over"]["as_of"]), parse_utc("2026-06-18T17:50:00Z"))

    def test_repeat_import_is_idempotent_and_changed_quote_replaces_prior_copy(self):
        base, _ = import_odds(bundle(), feed(), captured_at=CAPTURED_AT)
        same, count = import_odds(base, feed(), captured_at=CAPTURED_AT)
        self.assertIs(same, base)
        self.assertEqual(count, 0)

        later_feed = feed()
        h2h = later_feed[0]["bookmakers"][0]["markets"][0]
        h2h["last_update"] = "2026-06-18T18:05:00Z"
        h2h["outcomes"][0]["price"] = 1.8
        later = parse_utc("2026-06-18T18:10:00Z")
        changed, count = import_odds(base, later_feed, captured_at=later)
        self.assertEqual(count, 2)
        snapshot = choose_snapshot(changed, "f1", later)
        self.assertEqual(len(snapshot["markets"]), 6)
        winner = next(q for q in snapshot["markets"] if q.get("market_key") == "match_result")
        self.assertEqual(winner["prices"]["home"], 1.8)

    def test_mismatched_fixtures_ambiguous_matches_and_live_captures_are_ignored(self):
        wrong_time = feed()
        wrong_time[0]["commence_time"] = "2026-06-19T19:00:00Z"
        wrong_side = feed()
        wrong_side[0]["away_team"], wrong_side[0]["home_team"] = "North City", "South"
        earlier_start = feed()
        earlier_start[0]["commence_time"] = "2026-06-18T18:50:00Z"
        for response, capture in [
            (wrong_time, CAPTURED_AT),
            (wrong_side, CAPTURED_AT),
            (feed() + deepcopy(feed()), CAPTURED_AT),
            (feed(), parse_utc("2026-06-18T19:00:00Z")),
            (earlier_start, parse_utc("2026-06-18T18:55:00Z")),
        ]:
            with self.subTest(response=response, capture=capture):
                self.assertEqual(import_odds(bundle(), response, captured_at=capture)[1], 0)

    def test_future_updates_and_two_way_soccer_winner_market_are_ignored(self):
        response = feed()
        h2h, totals = response[0]["bookmakers"][0]["markets"]
        h2h["outcomes"].pop()
        totals["last_update"] = "2026-06-18T18:01:00Z"
        self.assertEqual(import_odds(bundle(), response, captured_at=CAPTURED_AT)[1], 0)

    def test_accepts_prices_without_prior_snapshot_or_question_board(self):
        competition = validate_bundle({
            "fixtures": list(bundle().fixtures),
            "questions": [],
        })
        updated, count = import_odds(competition, feed(), captured_at=CAPTURED_AT)
        self.assertEqual(count, 2)
        self.assertEqual(updated.snapshots[0]["stage"], "pre_lineup")
        self.assertEqual(updated.snapshots[0]["model"], {})

    def test_imported_odds_feed_the_normal_forecast_baselines(self):
        updated, _ = import_odds(bundle(), feed(), captured_at=CAPTURED_AT)
        markets = choose_snapshot(updated, "f1", CAPTURED_AT)["markets"]
        anchors = goal_anchors(markets, CAPTURED_AT)
        questions = {question["id"]: question for question in updated.questions}
        over = market_baseline(questions["over"], markets, CAPTURED_AT)
        under = market_baseline(questions["under"], markets, CAPTURED_AT)
        self.assertAlmostEqual(sum(anchors[key] for key in ("home_win", "draw", "away_win")), 1)
        self.assertAlmostEqual(anchors["over_2_5"], over.probability)
        self.assertAlmostEqual(over.probability + under.probability, 1)
        self.assertIsNone(market_baseline(questions["half"], markets, CAPTURED_AT))


class OddsFetchTests(unittest.TestCase):
    def test_uses_read_only_fixed_host_and_keeps_key_out_of_url(self):
        with patch("cup_forecast.odds_api.urlopen", return_value=BytesIO(b"[]")) as request:
            self.assertEqual(fetch_odds("soccer_league", "uk,eu", "fixture-key"), [])
        sent = request.call_args.args[0]
        url = urlparse(sent.full_url)
        self.assertEqual((sent.get_method(), url.scheme, url.netloc), (
            "GET", "https", "api.the-odds-api.com",
        ))
        self.assertEqual(parse_qs(url.query)["markets"], ["h2h,totals"])
        self.assertNotIn("fixture-key", sent.full_url)
        headers = {name.casefold(): value for name, value in sent.header_items()}
        self.assertEqual(headers["x-api-key"], "fixture-key")

    def test_http_errors_omit_remote_text_and_key(self):
        error = HTTPError("https://api.the-odds-api.com/", 401, "fixture-key", {}, BytesIO())
        with patch("cup_forecast.odds_api.urlopen", side_effect=error):
            with self.assertRaisesRegex(DataError, r"^The Odds API returned HTTP 401\.$"):
                fetch_odds("soccer_league", "uk", "fixture-key")


if __name__ == "__main__":
    unittest.main()
