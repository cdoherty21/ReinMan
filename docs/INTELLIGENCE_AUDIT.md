# Racing intelligence audit

Reviewed main at `40861aa`, including the private R2 archive and R2 read-back verification in PRs [#47](https://github.com/cdoherty21/ReinMan/pull/47) and [#48](https://github.com/cdoherty21/ReinMan/pull/48). The open D1 budget work in [#22](https://github.com/cdoherty21/ReinMan/pull/22) has a separate branch. This change adds no migration, dependency, scheduled job, or storage service. Pace results and race diagnostics use the existing prediction and grade rows. Track summaries use the existing performance cache.

## Baseline before model changes

The repo's deterministic synthetic world (`World(seed=3)`, 130 days, eight races per track per day) produced 2,184 training races, 456 validation races, and 480 held-out races from April 21 through May 10, 2025. Lower log loss, Brier score, and expected calibration error (ECE) are better.

| Held-out model | Log loss | Win Brier | Top pick won | ECE |
| --- | ---: | ---: | ---: | ---: |
| Morning-line market baseline | 1.70491 | 0.76090 | 37.71% | 0.01207 |
| Existing fitted ensemble | 1.62630 | 0.73416 | 41.25% | 0.01379 |
| Specialist challenger | 1.62557 | 0.73385 | 40.83% | 0.01260 |

A separate May 2025 walk-forward fold used 240 fixture races. The reference had 1.68225 log loss and the challenger had 1.68331. The fixture results favor retaining the existing model.

The challenger recovered the winner in its top three on 75.00% of the fixture races. The reference recovered it on 74.79%. Four fundamental groups plus market input were available. Speed and pace were too sparse for a fitted specialist in this fixture. A separate regression fixture verifies that the speed specialist can fit when the sample includes measured figures.

Before this change the repository passed 177 Python tests, 43 TypeScript tests, type checking, and the production build. The local fixtures verify reproducibility and integration. A separate read-only D1 audit confirmed the market baseline is the active champion, verified the stored locked-grade benchmark, and showed fewer distinct official race days than the learning gate requires. Production results were shared in the task conversation. Production infrastructure costs were outside the measured benchmark. GitHub recorded a [successful learning run on November 29](https://github.com/cdoherty21/ReinMan/actions/runs/46298030399) and a later [training failure before the backtest step](https://github.com/cdoherty21/ReinMan/actions/runs/46539829732). The log download returned HTTP 403. The training failure's cause remains unverified.

## Phase findings

| Phase | Existing evidence | Changes and remaining limits |
| --- | --- | --- |
| 1. Audit | Source adapters, canonical imports, uploaded programs and chart parsing, deduplication, training, locked grading, walk-forward replay, D1 quota controls, and scheduled Actions. | `audit-intelligence` reports source, track/month, archived records, and original locked-grade coverage by model and market basis. Aggregate production checks verified the baseline and short race-date coverage. The report command reproduces the audit on an authorized database. |
| 2. Specialist models | Conditional logit, LightGBM, discounted finish order, and an odds-based baseline. Feature families include pace, workouts, pedigree, connections, post, track, medication, and trip evidence. | The research challenger fits independent regularized models by data family and requires 50 comparable training races per specialist. It uses the existing nonlinear or regularized model as a reference and uses complete morning lines for historical market input. Other algorithm families await a trustworthy comparison cohort. |
| 3. Master ensemble | Field-normalized win probabilities, place/show, expected finish, fair odds, component disagreement, data coverage, and supporting factors. | The challenger learns global corrections and shrunk adjustments by track, distance, surface, class, condition, weather, and field size when validation coverage is sufficient. Missing evidence reduces specialist utility. The challenger is research-only. |
| 4. Simulation | Seeded discounted-Harville simulation and exact top-three enumeration for smaller fields. | Exact 12-runner top-three enumeration measured 0.78 ms versus 55.00 ms for the previous implementation on this workspace. Added a cached map of projected first-call position. With complete running-style coverage, 4,096 seeded finishes per slow/hot scenario estimate win, place, show, finish, and common exactas. Shared pace assumptions change all runners together. Pace-strength shifts are illustrative and await calibration against observed pace. |
| 5. Track intelligence | Shrunk post-group features by track, surface and distance. Recent trainer rankings require a complete recorded field. | Track Performance shows post-group wins against the locked market's expectation, sample sizes, intervals and a latest-card estimate that updates by race with shrinkage toward comparable history. Historical intervals begin at 20 races and use across-race variation. Small samples and current-card results are observational. Running-style bias and automatic intraday model adjustments await validated pre-post data. |
| 6. Trip intelligence | Structured chart calls, fractions, length adjustments, comments, and labeled trip events. | Stables exposes source-attributed trip notes and first call/finish where recorded. For future local replay analysis, use legally held material and keep race ID, program, timestamp, annotation, reviewer, and source. Chart observations and verified annotations can support a separate comparison against official finishes. |
| 7. Market | Timestamped observations, fair odds, normalized implied market, pool-aware wagers, and market/calibration reports. | Tote prices must come from the current ingestion run and be at most five minutes old. Historical movement compares the first and last complete observations available by the selected prediction. Backtests use matched result-chart prices for closing benchmarks only. Betfair and verified cross-market historical coverage remain open. |
| 8. Post-race | Automatic grading preserves pre-post snapshots and existing payoff settlement. | New grade records match exact program/horse identities, report place/show probability errors, finish error, and paired component and market scores where supported, and store recurring observations. Existing grades remain intact. Official early-call grading and causal attribution await richer linked observations. |
| 9. Learning | Automatic timed training, chronological validation, fresh holdouts, champion/challenger registry, artifact retention, and gated rollback. | The gate resamples whole days and requires three fresh test dates. Local research supports versioned fold artifacts, feature and dataset digests, and paired reports by race context. Reconstructed card fields can reflect later edits or backfilled information even when race-date cutoffs pass. A forward-captured validation cohort, live shadow recording, and incremental retraining remain open. |
| 10. The Stables | Recorded career and recent form, preferences with sample sizes, forecast history, workouts, and connections. | Added dated speed evidence and linked trip observations. The uploaded brief ends immediately after preferred distances, so this audit covers the visible requirements. |

## Reproduce on existing data

Run from `engine/` after installing the project. The audit uses aggregate queries and makes no racing-data writes. The specialist command accepts local SQLite only and writes checkpoints only when requested.

```sh
reinman --db sqlite:///path/to/reinman.db audit-intelligence
reinman --db sqlite:///path/to/reinman.db research-specialists --start-month 2025-05 --checkpoint-dir ./research-checkpoints
```

Use an existing authorized D1 configuration to collect the locked-grade baseline with `reinman --db d1 audit-intelligence`. The grouped legacy scores in that report use the stored grade definition. Newly captured paired diagnostics use horse-level outcomes and equal weight for each dead-heat winner. Use paired cohorts when comparing those scores.

The existing `reinman-usage` workflow accepts `intelligence=true` to run the
expanded aggregate audit. It reports source counts, distinct horse IDs with
matched official finishes, program history, timed workouts, calculated chart
figures, R2 verification totals, and recent measured storage and activity
snapshots. Chart name keys can collide and are kept distinct from runner IDs.
The learning job skips rebuilding historical features when the number of
official races or dates falls below the minimum. Scheduled backtests follow
candidate evaluations, and a forced learning run can still request a backtest.
