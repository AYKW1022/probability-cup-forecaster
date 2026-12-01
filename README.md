# Probability Cup Forecaster

I built this to turn a football schedule and a set of match questions into **one forecast card per fixture**. Every probability comes with a baseline and a reason. The card keeps the awkward questions visible, including the ones that need a source check before I can put a number on them.

My original entry in the 2026 Jump Trading Probability Cup finished **26th of 4,009 globally**, with **4,599.72 Relative Brier Points** across **1,194 settled forecasts**. That was my live, manually reviewed entry. This repository implements the workflow I used and gives me a way to replay it against simpler baselines. [SportsPredict leaderboard](https://play.sportspredict.com/probability-events/aa5572ec-5930-4d99-b06b-f8966333d172/leaderboard) · [Performance summary](https://play.sportspredict.com/probability-events/aa5572ec-5930-4d99-b06b-f8966333d172/performance-summary)

[My Cup results and all 1,194 predictions by match](docs/results.md)

## Run it

From the repository root, use Python 3.11 or later. The example runs offline with the standard library.

~~~bash
python3 -m cup_forecast forecast --input examples/tournament.json --all --out runs/demo
~~~

Open `runs/demo/report.md` for the match cards or `runs/demo/forecasts.csv` for the numbers. The example has four fictional fixtures. It prices 12 of the 13 questions, flags a VAR question with unclear settlement, and records the fixture whose question board is missing.

| Sample question | YES | Market baseline | What drove it |
| --- | ---: | ---: | --- |
| Will Northbridge win in regulation? | 48.4% | 51.7% | Checked the de-vigged three-way market against the scoreline model. |
| Will there be a goal before the first hydration break? | 37.3% | 33.0% | Converted the first-goal time bands to minute 22 and blended them with the model. |
| Will Eastfield take at least five corners? | 59.3% | 63.4% | Used the nearby six-corner line and a negative-binomial count model. |
| Will the referee use VAR? | Review | — | The question leaves pitchside reviews and automatic checks unresolved. |

## How I work through a card

1. **Read the question as a settlement rule.** Regulation, extra time, and advancement need separate prices. One of my Cup cards went from about 72% to 37% when I checked whether the shots threshold excluded blocked attempts.
2. **Find the closest market and remove the margin.** I prefer the exact two-way price or complete 1X2 market. The program normalizes the implied probabilities, weights sources by reliability and recency, and looks for outliers. When a direct line is missing, an adjacent count line or a first-goal time band can still anchor the price.
3. **Price what the market leaves open.** A Dixon–Coles scoreline grid keeps the goal questions consistent. It can start from expected goals, recent lineups and xG, or Elo. The prop models use count distributions, event timing, and playing-time scenarios. A regulation draw can also feed the extra-time and shootout calculation for advancement.
4. **Check the estimates against each other.** I read large disagreements as a cue to check the sources. Verified research can join the model estimate. Low- and medium-confidence estimates move 60% and 30% of the way back toward the market, respectively. A gap of 20 percentage points or more sends the question to review. A manual override includes a reason and keeps the earlier estimates in the audit.
5. **Refresh when the lineups land.** The latest card catches changes in starting chances and expected minutes. Every run has its own output folder so I can compare the pre-lineup estimate with the one I was willing to use.

For Spain–Argentina, I put **35%** on my pre-lineup card for a goal before the first hydration break. The first-goal market implied 32.3% through minute 20, and the next time band brought the estimate to 35% through minute 22. A separate AI review put it at 44%. I submitted **36%**, which earned **+15.95 RBP** when it settled No. The final was my best Cup match at **+255.57 RBP** across 20 forecasts. [My final match card](docs/results.md#match-104)

## Use it for a real schedule

**1. Prepare the bundle.** Start from a [fixture CSV](examples/fixtures.csv) to get six core questions per game. Add your own propositions and evidence to the bundle. The [input reference](docs/input-format.md) covers the fields and has a complete example.

~~~bash
python3 -m cup_forecast from-schedule --schedule examples/fixtures.csv \
  --captured-at 2026-07-01T16:00:00Z --out runs/from-schedule.json
~~~

**2. Add prices and independent reviews.** Enter evidence in the bundle or import a captured Odds API response. The importer covers regulation match-winner and 2.5-goal markets. The research brief gives each reviewer the same questions and a cutoff.

~~~bash
python3 -m cup_forecast brief --input examples/tournament.json --fixture northbridge-seabrook --out runs/review-brief.md

python3 -m cup_forecast add-reviews --input examples/tournament.json \
  --fixture northbridge-seabrook --file examples/review.json \
  --captured-at 2026-07-01T18:26:00Z --out runs/with-reviews.json
~~~

**3. Price the schedule and refresh individual fixtures.** Use `--all` for the full bundle and `--fixture` for a single match. The default picks the latest eligible snapshot. A saved snapshot must have the `lineups` stage to qualify for the explicit lineup run.

~~~bash
python3 -m cup_forecast forecast --input examples/tournament.json \
  --fixture northbridge-seabrook --stage pre_lineup --out runs/northbridge-preview

python3 -m cup_forecast forecast --input examples/tournament.json \
  --fixture northbridge-seabrook --stage lineups --out runs/northbridge-lineups
~~~

| File | What I use it for |
| --- | --- |
| `report.md` | Read through the match cards and review flags. |
| `forecasts.csv` | Filter or sort forecasts. `p_yes` uses a 0–1 scale. A blank calls for review. |
| `audit.jsonl` | Inspect individual prices, reviewer estimates, timestamps, and decision reasons. |
| `coverage.csv` | Check that every fixture made it into the run, including fixtures with missing boards. |

## Replay and score

~~~bash
python3 -m cup_forecast replay --input examples/tournament.json --all \
  --outcomes examples/outcomes.json --minutes-before-kickoff 5
~~~

Replay uses only evidence available at each fixture’s cutoff. It reports Brier score and coverage, compares the model and market on paired questions, and lists the observed hit rate by probability bucket. Relative Brier Points require the field’s mean Brier score for each question. The example outcomes are fictional and serve as a check that the pipeline runs. [Scoring and baseline decisions](docs/methodology.md)

The program reads odds and writes forecast files. I review the card and submit my own picks.

~~~bash
python3 -m unittest discover -s tests -v
~~~

[Input format](docs/input-format.md) · [Methodology](docs/methodology.md) · [Repository research and attribution](docs/research.md)
