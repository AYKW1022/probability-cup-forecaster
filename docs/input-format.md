# Input format

A tournament bundle is one JSON object with `fixtures`, `questions`, and `snapshots` arrays. All timestamps are ISO 8601 with a timezone. Use UTC `Z` when collecting evidence.

To generate a bundle from a CSV schedule, run `from-schedule` with `id`, `home`, `away`, and `kickoff` columns. Optional columns are `stage`, the two odds-provider aliases, and paired `home_xg`/`away_xg` or `home_elo`/`away_elo` ratings. Supply `--captured-at` if the file has ratings. This creates six questions per fixture. Edit or extend that board to match the actual contest. [Example schedule](../examples/fixtures.csv)

~~~json
{
  "fixtures": [
    {
      "id": "northbridge-seabrook",
      "home": "Northbridge",
      "away": "Seabrook",
      "kickoff": "2026-07-01T19:00:00Z",
      "stage": "knockout"
    }
  ],
  "questions": [
    {
      "id": "northbridge-win",
      "fixture_id": "northbridge-seabrook",
      "text": "Will Northbridge win in regulation?",
      "kind": "match_result",
      "outcome": "home",
      "category": "Match Outcome"
    }
  ],
  "snapshots": [
    {
      "fixture_id": "northbridge-seabrook",
      "as_of": "2026-07-01T18:30:00Z",
      "stage": "lineups",
      "markets": [
        {
          "question_id": "northbridge-win",
          "market_key": "match_result",
          "source": "Example sportsbook",
          "as_of": "2026-07-01T18:29:00Z",
          "prices": { "home": 1.88, "draw": 3.85, "away": 4.30 }
        }
      ],
      "model": { "goal_rates": { "home": 1.58, "away": 1.06 } }
    }
  ]
}
~~~

Fixture and question IDs are unique across the file. A snapshot is the **full evidence available for its fixture** at its timestamp. For a lineup refresh, carry forward prices and other inputs that are still valid and add the new information. A snapshot supports optional `id`, `model`, `markets`, and `research` fields. Its stage is `pre_lineup` or `lineups`, with `pre_lineup` as the default.

All evidence timestamps must be at or before their enclosing snapshot. Keep each historical observation at its original timestamp when carrying it forward. Under `--stage latest` the forecast uses the latest snapshot at or before the cutoff. Forecasts default to just before kickoff for past games and the current time for future games. Use `--as-of` to set a fixed time and `--minutes-before-kickoff` to put a gap before lock.

## Question fields

Set `settlement` to `ambiguous` if the terms are unresolved. Questions default to `confirmed`. Set `opens_at` when recreating the board as it appeared at different times. Replay only prices questions open by the cutoff when this timestamp is supplied. A modeled period defaults to `regulation`. The core period names are `first_half` and `second_half`. Counts use integer `threshold` with `direction` of `at_least` by default or `at_most` when applicable.

| `kind` | Fields to provide |
| --- | --- |
| `match_result` | `outcome` is `home`, `draw`, or `away`. |
| `total_goals` | `threshold` and optional `direction`. |
| `team_goals`, `winning_margin` | `side`, `threshold`, and optional `direction`. |
| `both_teams_score` | Optional `period`. |
| `exact_score` | `home_goals` and `away_goals`. |
| `advance` | `side` is `home` or `away`. Use for single-leg games that go to extra time and penalties as needed. |
| `goal_in_each_half`, `same_goals_both_halves`, `either_team_scores_twice_in_half` | The kind determines the event. |
| `first_goal_before` | `end_minute` from 0 to 90. |
| `count` | `event`, `threshold`, optional `side` and `direction`. |
| `count_compare` | `event`, `side`, and `operator` from `gt`, `ge`, `lt`, `le`, or `eq`. |
| `both_teams_count` | `event`, `threshold`, optional `direction`. |
| `event_time` | `event`, `end_minute`, optional `start_minute`, `side`, and `threshold`. |
| `player_count` | `player_id`, `event`, and `threshold`. |
| `player_score_or_assist` | `player_id`. The default threshold is one. |
| `substitute_score_or_assist` | Optional `side` of `home`, `away`, or `total`. |
| `first_event` | `event` and `other_event`. The modeled event settles NO if neither occurs. |
| `any_event` | `events` array of event names. The model assumes independence. |
| `binary` | A `model.base_rates` value for this question ID, an exact market, or a verified review. |

Team sides are `home` and `away`. Count questions also accept `total`, their default where applicable. Set `include_blocked` explicitly for `event: "shots"`. When it is false, supply `shots_unblocked` rates. For player props, `settles_if_absent: false` conditions on the player appearing. For a confirmed absence, give `settles_if_absent: true` if the rules score the player at zero events.

An exact YES/NO market or a verified review also supports questions outside this table. Keep their scope explicit in the question and evidence.

## Model inputs

| Snapshot `model` key | Meaning |
| --- | --- |
| `goal_rates` | Expected regulation goals by side. Optional `first_half_share` splits goals between halves. |
| `recent_form` | Supply `league_goals_per_team` and newest-first `home` and `away` arrays with `xg_for`, `xg_against`, and preferably `lineup_overlap`. Optional `opponent_attack` and `opponent_defence` are multipliers relative to league strength. The model combines recency weighting, lineup overlap, and a league prior. |
| `elo` | `home` and `away` ratings with optional `home_advantage` and `total_goals`. Used when xG rates and usable recent form are unavailable. |
| `team_counts` | Expected regulation count by event and side. Optional `dispersion` switches a count from Poisson to negative binomial. Add `base_rate_home`, `base_rate_away`, `sample_size` and `prior_strength` to pool with a historical prior. `referee_average` and `referee_weight` can adjust the expected total. |
| `player_rates` | Player IDs with `start_probability`, `starter_minutes`, `bench_minutes`, and `events_per90`. Set `bench_appearance_probability` if relevant. |
| `lineups` | Player IDs mapped to `starting`, `bench`, or `out`. |
| `event_timing` | Event names mapped to matching `minutes` and `cumulative` arrays from 0 to 90 and 0 to 1. |
| `event_rates`, `event_base_rates` | Match-level event means for competing events, or probabilities of at least one occurrence for rare events. |
| `substitute_rates`, `base_rates` | Expected substitute scoring-or-assisting events by side, or historical YES probabilities by question ID. |

When available, win and goal-total anchors can refine the goal rates used for derived props. `market_goal_weight` sets how far the goal rates move toward that fit. The default is 0.8. `dixon_coles_rho` controls the low-score adjustment, and `penalty_home_win` sets the home side’s conditional shootout win probability.

## Price evidence

- **Direct** is the default `relation`. Use complete `yes/no`, `over/under`, or `home/draw/away` prices and the matching `question_id`. Set `outcome` if needed to select which price answers YES. For an over/under source, `threshold` is the smallest integer qualifying as Over. A one-sided price or a line with a possible push needs another source.
- **Adjacent** uses `relation: "adjacent"`, `threshold`, and both Over and Under prices. Optional `dispersion` calibrates a negative-binomial tail. Use a line for the same count and scope.
- **Timing** uses `relation: "timing"` with complete first-goal `prices` and matching `bands`. Use contiguous time ranges beginning at zero and a single `null` band for no goal. See the worked example bundle.

Prices default to decimal. `odds_format` also accepts `american` and `probability`. Use `source_group` for books that share a feed and `reference` for a link or source identifier. `market_key: "match_result"` and `market_key: "total_goals_2_5"` create goal-model anchors. They can be attached to a matching question or supplied without a `question_id`.

### Import saved odds

~~~bash
python3 -m cup_forecast import-odds --input examples/tournament.json \
  --response examples/odds-response.json --captured-at 2026-07-03T18:31:00Z \
  --out runs/with-odds.json
~~~

For a live pull, set `ODDS_API_KEY` in the environment and use `--sport-key YOUR_LEAGUE_KEY --regions uk,eu` in place of `--response` and `--captured-at`. Match teams using the fixture names or explicit `odds_home` and `odds_away` aliases. The importer also checks kickoff, keeps the previous model evidence, and adds a new pre-kickoff snapshot. It reads regulation match result and 2.5-goal lines. Supply prop prices separately. [The Odds API v4](https://the-odds-api.com/liveapi/guides/v4/)

## Independent reviews and settlements

Use `brief` to get the questions and a cutoff. Return a JSON array like [review.json](../examples/review.json). After checking the source, set `verified` to true and provide a rationale. A verified review can be used in the median. Set `override` to true on a verified review when that probability is the final human call. Earlier estimates and the override reason remain in the audit. Add the array with `add-reviews`.

Replay takes a separate `results` array of `question_id` and `outcome` values, where outcomes are numbers 0 or 1. Add `field_brier` and, if applicable, `multiplier` to score relative points. Leave voided questions out. The included [outcomes file](../examples/outcomes.json) shows the structure.
