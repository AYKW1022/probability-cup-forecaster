# Methodology

The forecast card has three main inputs. Market prices give me a starting point. A statistical model gives me a second estimate or a way to price questions without their own odds. Research from another reviewer can change my view when I can trace the evidence.

## Markets and settlement

For decimal prices `o_i` on a complete market, the normalized implied probability of outcome `i` is `(1 / o_i) / sum(1 / o_j)`. This removes the overround proportionally. I check that the prices share the same rules and that each possible outcome has a price. A regular-time winner market and an advancement market use different rules.

The latest quote per source group enters the consensus. Source weights and a 48-hour recency half-life reflect how much trust to put in each quote. When three or more sources are available, the program can exclude an outlier. A direct market has first priority. For the same event at a neighboring threshold, the program can invert the quoted count tail for a mean and reprice the requested threshold. It can also normalize first-goal bands with their no-goal probability and interpolate within a band.

## Statistical estimates

| Question family | Method | Working assumption |
| --- | --- | --- |
| Scores, results, and totals | Dixon–Coles regulation scoreline grid, with xG or Elo rates and optional market anchoring | One set of rates prices the related scoreline events. |
| Match and team counts | Poisson or negative binomial, with optional pooling toward a historical prior and a referee adjustment | A supplied rate describes the event under the same settlement definition. |
| Player shots and involvement | Per-90 rate over starter, substitute, and absence scenarios | Confirmed lineup information replaces the early starting probability. |
| Timing | Piecewise event shares or first-goal time bands | Probability is spread evenly within an interval. |
| Advancement | Regulation, extra-time, and shootout tree | Extra-time rates use one third of the regulation rates. |
| Competing and rare events | Competing intensities or supplied empirical probabilities | Grouping rare events assumes independence unless represented by a direct price. |

The model output includes the assumptions and rates used. A scoreline-derived prop can use the market’s goal anchors. Where an exact price is already available, the model estimate used in the decision comes from the supplied non-market rates. The audit exports the standalone model estimate as a separate baseline for replay.

## Deciding which number to use

Eligible statistical and verified research estimates enter a median. A market anchor then pulls that estimate toward its own probability by **60% at low confidence, 30% at medium confidence, or 0% at high confidence**. Confidence here describes the quality and agreement of the evidence. It is a rule for sizing adjustments.

The approach is deliberately simple to inspect. The confidence bands and market source weights are defaults informed by my Cup workflow. When eligible estimates differ by at least 20 percentage points, the audit records a proposed number and the card asks for review. Missing or ambiguous settlement rules also ask for review. A verified human override needs a reason. Unverified AI estimates remain visible in the audit for comparison.

I avoid treating two reviewers who cite the same underlying price as independent evidence. A timestamp records when I observed a source. For historical replay the underlying stats and lineups also need to reflect what was available then.

## Evaluating the result

For a YES probability `p` and binary outcome `y`, the Brier score is `(p - y)^2`. Lower is better.

Replay reports the aggregate score, coverage, category scores, and observed outcome rates by probability bucket. Each comparison with the exact or derived market baseline and the standalone statistical model uses the same questions on both sides. A negative paired Brier delta favors the combined forecast. With at least ten fixtures in a comparison, the displayed interval resamples whole fixtures so questions about the same game move together.

Relative Brier Points use the average of **individual participants’ Brier scores** for the question. The Brier score of the crowd’s average probability answers a separate question. When the field’s mean Brier score is supplied, the replay computes `100 × multiplier × (field mean Brier - forecast Brier)`. The default round multipliers are ×1 for groups, ×2 for knockouts, and ×3 for the final. [SportsPredict scoring](https://sportspredict.com/probabilitycup/scoring)

My historical Cup result and the program’s repeatable replay results are measured separately. The bundled sample uses fictional fixtures and outcomes. To test an improvement, archive the variant and benchmark inputs, choose the cutoff before examining the outcomes, and compare the variants on the same questions.

[Dixon and Coles’ football score model](https://doi.org/10.1111/1467-9876.00065) · [Negative-binomial distribution and parameterization](https://stat.ethz.ch/R-manual/R-devel/library/stats/html/NegBinomial.html)
