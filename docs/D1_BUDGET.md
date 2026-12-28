# D1 write budget

Rein Man's database is the only Cloudflare D1 database on the account (checked
2026-11-25 with Cloudflare's own analytics). The free tier allows **100,000 rows written
per day, account-wide**, and resets at 00:00 UTC. Past that, every write fails until the
reset, so results, locks and grading would stop too.

**Target: under 50,000 rows written per day in normal operation.**

## How D1 counts writes

* Each row inserted, updated or deleted counts as 1.
* Each index that includes a written column adds 1 more. This includes the implicit index
  behind a `TEXT PRIMARY KEY` or a composite primary key.
* An `UPDATE` that changes nothing, or an `INSERT OR IGNORE` / `ON CONFLICT DO NOTHING`
  that hits an existing row, writes 0 rows.
* Batching statements saves round trips, not rows.
* Reads are separate: 5,000,000 rows read per day on the free tier, so it is fine to
  read before deciding whether to write.

## Rules for every write path

1. **Never rewrite an unchanged row.**
   * Use `db.sync(table, rows, key, existing=...)`. It inserts new rows and, for existing
     rows, sets only the columns that changed.
   * A timestamp such as `updated_at` or `fetched_at` never causes a write by itself.
   * Never use `upsert_many` (it sets every column) for data that is re-read on a schedule.
2. **Keep history meaningful, not exhaustive.**
   * Odds are stored when they move (`ingest.odds_worth_saving`):
     * within 30 minutes of post, every tote change is kept, and a race that changes is
       snapshotted whole, so line movement into the close is complete;
     * further out, only moves of 10% or more in implied probability are kept.
   * Every read is still used in full by that run's predictions, through the in-memory
     `fresh` map.
3. **A prediction snapshot is stored only when it says something new**
   (`predict.material_change`), meaning any of:
   * the card, people, news or profiles changed;
   * the pick, decision or confidence changed;
   * the wagers or watch list changed;
   * the odds basis changed;
   * a win probability moved by at least 1 point;
   * the stored view is over 10 minutes old within 16 minutes of post (so the locked pick
     is priced on a fresh read).
4. **Do not leave a blank where the source is blank.** A source omitting a field (weather,
   condition) keeps the stored value instead of overwriting it with NULL. Overwriting it
   also caused a refill loop.
5. **Log one `job_runs` row per job, with `rows_written`.** Quiet monitor steps are logged
   only when they wrote something or failed; the monitor's summary row records the rest.
   The Worker's 5-minute clock writes only when it locks a race or a dispatch fails, and
   cleans up once a day.
6. **Every index must earn its writes.** Before adding one, show the query that needs it.
   Migration 0101 dropped three runner indexes that no query used; each had cost one
   extra write per runner.
7. **Every import must be idempotent.** It re-reads what is stored and writes only the
   difference. Results use `results.race_id` as the guard, and news uses
   `INSERT OR IGNORE` on the URL.
8. **Add a test for every new write path** to `engine/tests/test_write_budget.py`: a
   second identical run must write 0 rows.

## Quota levels (`engine/reinman/quota.py`)

| Level | From | What changes |
|---|---|---|
| normal | 0% | everything runs |
| watch | 50% | everything runs; run summaries show the level |
| defer | 65% | background work waits: news polling (the Performance page's stats keep refreshing; they pause only in an emergency) |
| essential | 75% | far-from-post odds are kept only on 25% moves, and predictions more than 90 minutes from post are not re-stored |
| pause_bulk | 85% | imports, backfills, maintenance, training and backtests refuse to start; the monitor run fails on purpose so GitHub emails an alert |
| emergency | 90% | only results, locks, grading, near-post odds and picks within 30 minutes of post are written |

Never stopped at any level:
* results;
* locks;
* grading;
* odds near post;
* first snapshots of races.

**Deferred work** is re-derived on the next run, not queued:
* a stats cache paused in an emergency is refreshed once `grades` is newer than it;
* documents stay `pending`;
* news is polled when its 3-hour window allows.

So deferral costs no writes, and everything catches up after 00:00 UTC.

## Where the numbers come from

The source is always stated next to the number.

| Source | How it is labelled | What it is |
|---|---|---|
| `CLOUDFLARE_ANALYTICS_TOKEN` (falls back to the deploy token) | **measured, Cloudflare** | Account-wide rows written per database from Cloudflare's GraphQL analytics, the figure the limit is enforced on. It lags a few minutes, so the current run's own writes are added. |
| D1's `meta.rows_written` on every statement, totalled per job in `job_runs.rows_written` | **measured, engine** | What Rein Man itself wrote. |
| Worker allowance (1,500 rows/day) | **estimated** | Used only when analytics are unavailable. |

`reinman d1-usage` (the read-only workflow `reinman-usage`) prints all three without
writing anything. `REINMAN_QUOTA_USED=<rows>` simulates a level for tests and drills.

### Monitor at the hard daily safety stop

The hourly monitor and its document preflight record an explicit **deferred** warning
in GitHub Actions when the account-wide circuit breaker opens (3.5M reads or 75K
writes). This avoids a failure email on every retry. No queries bypass the breaker;
the next normal run can resume after 00:00 UTC. An interrupted daily cycle, missing
analytics, per-command exhaustion, and unexpected errors still fail as before.

## Race-day reserve and pre-start pauses

The REST circuit breaker is unchanged: 3.5M account-wide rows read or 75K
written, with lower per-command caps. Automated D1 jobs now stop optional
work earlier (percentages of the free-tier read/write limits):

| Work | Stop at reads or writes |
|---|---|
| Background enrichment | 45% reads / 55% writes |
| Bulk jobs | 50% reads / 60% writes |
| Standard enrichment and tomorrow's prediction refresh | 55% reads / 65% writes |
| Stats cache refresh | 60% reads / 70% writes |

Current-day cards, predictions, results, locking and grading continue under
the unchanged hard guard. Live prediction history no longer loads unused
payout rows, and locking batches lookups and writes without changing its
complete pre-post eligibility rule. Replays/backtests still load payouts.

A known daily cap **before** daily or tomorrow starts is reported as deferred
or coverage unavailable, not a zero-race day. The deferred daily step skips
R2 reconciliation. A cap or unexpected error after either job starts still
fails the run; it must not be mistaken for complete work.

## Avoid repeated reads in the daily cycle

The daily and monitor commands now report each stage's measured D1 read/write
delta and cumulative command usage to the Actions log. The existing 600,000
read / 20,000 write command guard and 3.5M / 75K account guard are unchanged.
Optional work also reserves command capacity: background (300k reads / 10k
writes), bulk (350k / 12k), standard (400k / 14k), and statistics (420k / 15k).
Crossing either optional threshold postpones that work before starting it;
genuine errors and interruptions after starting daily work still fail closed.
Today's predictions, locks and grading remain essential.

A serialized daily cycle reuses the historical input already read for today's
predictions, extending it strictly with today's data for tomorrow. Standalone
prediction calls still build history normally. Performance refresh reads graded
inputs and prediction/market runners once, then computes the same overall and
per-track reports in memory; no historical records or evaluation rules are
removed. Optional reports that cannot fit are deferred rather than consuming
the remaining live-race allowance.

## Cross-run historical query cache (migration 0112)

The race-day monitor used to re-fetch the historical corpus from D1 on every
invocation (Dec 27 production logs: ~84–87k prediction reads per invocation).
It now stores three **private, disposable, compressed** datasets in D1: race
history strictly before yesterday, chart lines, and historical winners. Yesterday's
race history, current entries/odds, news, missing chart fractions, model selection,
locking and grading are read fresh on each monitor. The feature builder and model
evaluation still run every time, so no picks are skipped.

Source-table triggers invalidate the relevant manifest within the same mutation;
a token/checksum prevents partial, corrupted or concurrently invalidated builds
from becoming hits. Metadata is not rewritten for every historical edit: the first
edit invalidates the manifest. Cold calls rebuild from the original records; no
historical records are deleted or replaced. Charts and winners remain limited to
4 MB each; the race-history archive may use up to 12 MB (20 MB total). If its
zlib payload exceeds 4 MB, the engine tries lossless XZ and keeps the smaller
encoding; no source fields are dropped. Dec 27 production logs showed the
original race cache exceeding 4 MB. Payloads are chunked below D1's individual
row limit. New payloads are skipped when storage telemetry is unavailable or
the database size plus twice the encoded payload would reach 450 MB (keeping
at least 50 MB headroom below the free database limit). Warm
calls do not write cache rows. Cache hit/miss and prediction-stage D1 reads are
logged. The engine only enables the cache once the two tables and all invalidation
triggers exist. Set GitHub repository variable `REINMAN_MONITOR_HISTORY_CACHE=0`
to bypass it without changing model behavior or requiring a database rollback.
After changing the cached data representation, increment the format version in
`history_cache.py`.

Verify using actual scheduled runs after the next UTC quota reset; look for
non-deferred monitor results all the way through the late racing window. Local
tests check feature equality, historical corrections, yesterday's fresh data,
day rollover, incomplete migrations, chart fraction changes, corrupt payloads,
token invalidation and unchanged predictions. The read reduction on real data
must be measured from D1 metadata, not inferred from local query counts.
