# Rein Man overnight development report

## Summary

This release improves racing-table imports, corrects several performance summaries, and makes the latest model evaluation visible in the application. The green-and-gold styling, branding, and existing D1 schema are preserved.

## Changes

| Area | Implemented |
| --- | --- |
| Importer | Overlapping labeled table rows for the same race and program number now retain complementary fields. Conflicting runner fields remain unknown. Conflicting horse names still cause the race table to be skipped. Conflicting race-level values remain unknown even when the conflicting values occur on duplicate rows. |
| Performance | Winners with missing official win payoffs remain in the accuracy metrics and are excluded from the hypothetical flat-win ROI and cumulative P/L calculations. The overview surfaces the unpriced count. The morning-line favorite benchmark requires complete morning-line coverage and uses the eligible race count. No-contest races are excluded from the calibration chart. |
| Model evaluation | Training calibration apportions one outcome across dead-heat winners. Model audit events record usable race days, usable races, and runner starts. The Performance page summarizes the latest promotion, rejection, or insufficient-data decision. |
| Today | Settled plays display break-even and unavailable-payoff states explicitly. |
| Database and security | The change uses the existing schema and model audit events. It adds no migration, dependency, integration, or write path. Existing Settings integration key rotation passed a browser test with fixture credentials. |

## Verification

- TypeScript type checking passed for web and Worker code. The repository has no dedicated lint script. Git's whitespace check passed.
- Vitest passed 26 tests. The production build succeeded. Vite warned about the existing browser compatibility shim and a large lazy-loaded sodium chunk.
- Playwright passed six scenarios locally. Coverage included model readiness at 390 px and 1280 px, the Stables directory and profile at 390 px, 768 px, and 1280 px, and Settings navigation and key rotation. The browser scenarios used API fixtures.
- The full Python suite passed 147 tests locally and in pull request CI. The focused run passed 22 tests, including regressions for overlapping imports, unavailable win payoffs, and dead-heat calibration. The engine tests applied the SQLite migrations.
- npm audit reported zero known vulnerabilities. The initial Python audit identified advisory entries for the isolated environment's pip. After upgrading pip locally, the audit found zero known vulnerabilities in the installed Python packages. No repository dependencies changed. No production performance benchmark was taken.

## Production evidence and remaining work

- The existing readiness threshold is ten distinct usable race dates plus adequate chronological training, validation, and test samples. Actual production sample counts and the active model require authenticated evidence.
- GitHub recorded successful recent daily, learning, documents, next-day, and free past-performance jobs. The November 29 daily run reported 41 newly official results for that date, 27 graded predictions, 21 graded wagers, and 15,502 rows written. Provider-wide coverage and model improvement require separate evidence.
- The existing production session endpoint confirmed that authentication is required.
- This pass did not implement broader coverage across all pages and source formats, automatic rollback, a fresh holdout policy across repeated evaluations, verified cross-source horse identity reconciliation, recoverable import history, source health and backfill automation, a Today layout redesign, or expanded Stables intelligence. Repeated evaluations against overlapping holdouts and ambiguous identity resolution remain priorities.
- Historical pick and wager grades are preserved. Performance cache updates require the regular statistics refresh. Grades with unavailable payoffs may need an explicit reconciliation policy if the payouts are published later.

## Change history

- `34f0d79` reconciles overlapping table rows.
- `8b43901` corrects performance metrics and surfaces readiness.
- `ab1ef8f` covers dead heats and responsive learning status.
- Pull request [#35](https://github.com/cdoherty21/ReinMan/pull/35) contains the implementation.

## Deployment

PR #35 merged as `867e1f0807dbe38d68aaf4ac7222822187b73078`. [PR CI](https://github.com/cdoherty21/ReinMan/actions/runs/46350972269) and [main CI](https://github.com/cdoherty21/ReinMan/actions/runs/46351234903) passed. The existing [Cloudflare deployment workflow](https://github.com/cdoherty21/ReinMan/actions/runs/46351467365) deployed Worker version `f1500f3e-b65b-4223-910a-3b8f327adfac`.

Direct production requests confirmed that the app shell points to the newly deployed JavaScript and that the Today payoff handling and Performance learning status appear in the live bundles. The session endpoint confirmed authentication is required, and an unauthenticated Performance API request returned HTTP 401. Authenticated racing data, the production model's readiness, and the refreshed statistics cache remain unverified.

## Follow-up release

Model promotion now reserves fresh race dates for each decision. The learning
audit reports the number of eligible test races and the minimum required while the
champion waits for more evidence. The cutoff includes rejected candidates and
canonical test windows from older releases.

### Results that arrive before entries

Grading and historical feature loading can recover missing program numbers from
unambiguous race-local horse names after a card arrives. Ambiguous names and
different country suffixes remain unresolved. The original result rows are
preserved, and pending grades wait when a finisher cannot be resolved.

### Performance refresh query volume

Market benchmarks now fetch the runner and prediction fields in batches of up
to 90 keys per D1 query. In the 181-race regression fixture this reduced the
benchmark reads from 362 calls to six while preserving the expected benchmark
results. This measures query calls rather than production latency.

### Hypothetical wagers with incomplete payoffs

Exotic tickets with a winning combination that lacks an official payoff wait
through the existing grace period even when another combination has a published
payoff. Performance reports unavailable payoffs separately from refunds and
excludes those tickets from hypothetical financial totals.

The market and uniform log-loss benchmarks now use the live field after
scratches and count all winning runners for dead heats. This puts the benchmark
and model log-loss on the same outcome.

### Supplemental collection recovery

Supplemental feeds get one bounded retry on a transient server or connection
failure, within the existing request budget. A rate limit or access rejection
stops further requests to that provider for the current run. APIHorseRacing
continues through the card when a listed race detail has been withdrawn.

### Stables prediction history

Individual horse profiles show up to 50 recent locked predictions, including
the model version, rank, win probability, and official finish when available.
The profile compares observed wins with the sum of the locked probabilities
for that recorded sample. Scratches, cancellations, and missing finishes are
excluded from the comparison. The history query runs only on the horse profile.

### Today race status

Today separates unresolved races from results and reports missing post times.
A scratched top pick remains identifiable alongside the official winner, and
the horse details still link to The Stables. The API groups runner data once
per race to avoid repeated scans across the day’s entire field list.

### Retrying a failed document scan

The document library can queue a failed scan again using its stored file. The
conditional update affects only the selected failed document. Repeating the
request while it is pending writes zero rows. The existing scanner picks up the
queued document and applies the same write-budget rules.

The Performance overview now uses the same keyboard-accessible racetrack
search as Race History. Wager history and its breakdown label unavailable
payoffs explicitly instead of displaying the stored placeholder as a return.

### Model promotion and rollback safety

Promotion is a guarded database update that activates the candidate and retires
the incumbent together. A stale or repeated request leaves the registry unchanged.
After a rejected candidate, the previous champion can be restored if it
outperforms the incumbent on at least 100 fresh test races over three race dates.
Restoration requires a material paired log-loss improvement and comparable
calibration. Both promotion and rollback preserve model artifacts and record
an audit event.

### Keyboard chart inspection

The profit/loss and calibration charts support keyboard inspection of each
date or probability group, with an announced tooltip. A shorter data series
can replace the active view without leaving a tooltip on an out-of-range point.

### Document inspection logs

GitHub reports this repository as public. The manually dispatched inspection
workflow can print uploaded filenames and raw extracted text. It now runs only
when GitHub reports a private repository. The authenticated document library
continues to serve original uploads.

### Prediction input changes

A change to the horse occupying a program number now creates a new pre-post
snapshot even when probabilities stay the same. Changes in available evidence
groups also refresh the recorded explanation. The earlier snapshot remains
available, and rerunning identical inputs writes nothing.

Race analysis shows how many live runners have evidence in each factor group.
The completeness component of confidence uses field coverage, so a figure
available for one horse contributes one horse’s worth of evidence.

### Delimited racing tables

CSV imports recognize comma, semicolon, tab, and pipe delimiters from a bounded
sample. The importer handles a leading byte-order mark and preserves quoted
values such as a trainer name containing a comma.

### Odds validation and backtest accounting

Numeric and fractional odds are checked for usable finite, non-negative values
across ingestion, race features, prediction, and historical evaluation. The
market baseline uses an explicitly uniform prior when the morning line is
incomplete and no complete market line is available. Backtests track winning
tickets with unavailable payoffs separately from priced hypothetical wagers.

The scheduled performance refresh now reacts when only a wager settles. It
also detects those settlements after a refresh was deferred by the write budget.

### Source collection health

Settings shows dated, aggregate request and matching counts from the latest
supplemental data job. Counts include retries and separate unmatched races and
conflicts from matches. The endpoint validates and returns those count fields
without returning provider payloads or other job details.

### Complete prediction snapshots

Both lock paths now select the newest complete pre-post snapshot. The reader
checks the recorded ranking and, when the snapshot carries expected totals,
requires all runner predictions and wagers. An interrupted write cannot
replace the last usable snapshot. Original partial rows remain available for
audit, and an identical lock request writes nothing.
