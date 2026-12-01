# Data Log

Changes made directly to the live database outside the normal jobs. Each entry says
what ran, from which commit, and why, so every number in Rein Man can be traced.

**Rule from 2026-11-24 on:** a data fix is merged to `main` (or committed in a branch
listed here) *before* it is run against the live database, and recorded below.

## 2026-11-24 — entries reconstructed in the audit (runs from unmerged branches)

| When (UTC) | Branch @ commit | Workflow run | What it did |
|---|---|---|---|
| 05:27 | `codex/recover-finger-lakes` @ `9219d35` | reinman-documents #4 | "Restore verified original for the existing Finger Lakes upload": re-attached an original file to an earlier upload and rescanned it. |
| 05:31–05:33 | `codex/inspect-text-uploads` @ `3e78432`, `1b11e70`, `792c926` | reinman-documents #5 (cancelled), #6, #7 | Read-only inspection of unmatched text uploads (per the commit messages). |
| 05:36 | `codex/restore-nov24-race-cards` @ `aed0e92` | reinman-documents #8 | Imported 51 complete race cards for 2026-11-24 from `engine/verified_2026_11_24_cards.json` (DED 8, FL 8, MNR 8, MVR 8, PRX 9, ZIA 10 races: runners, morning lines, jockeys, trainers, weights, medication, first post time), reprocessed six partial uploads (`finger-lakes.txt`, `parx-racing.txt`, `delta-downs.txt`, `mountaineer.txt`, `mahoning-valley.txt`, `zia-park.txt`), and wrote predictions for changed upcoming races. |

The origin of `verified_2026_11_24_cards.json` (described as a "verified handoff") is
not recorded in the repository. The cards are consistent with official race programs and
with the six uploaded files above. **Owner: confirm the source here.**

These branches are kept (not deleted) because they are the only record of what ran.

## 2026-11-24 — past-performance reader rollout (from `main`)

| When (UTC) | Commit | Workflow | What it did |
|---|---|---|---|
| ~15:00 | past-performance reader merge | reinman-documents (rescan) | Rescanned all uploads so existing programs (FingerLakes1124.pdf, PRX 4x9PPs) attach past performances (speed figures, running positions, finishes, odds, trip comments) to their runners. Gap-filling only; existing cards are not overwritten. |

## 2026-11-25 — one id per jockey and trainer (from `main`)

| When (UTC) | Commit | Workflow run | What it did |
|---|---|---|---|
| 13:28 | `1cd7edb` | reinman-maintenance #1 (`canonicalize-people`) | Rewrote stored `runners.jockey_id` / `trainer_id` from the names with `util.person_key` (surname + first initial), so differently spelled names of one person share an id. Updated 333 jockey name spellings (307 distinct jockey ids afterwards) and 636 trainer name spellings (523 distinct trainer ids afterwards). Names, results and picks were not changed. |

## 2026-11-25 — D1 write budget (from `main`)

| When (UTC) | Commit | Workflow | What it did |
|---|---|---|---|
| ~18:15 | `claude/d1-efficiency` merge | reinman-deploy (migration `0101_write_budget`) | Added `job_runs.rows_written`. Dropped the unused indexes `idx_runners_horse`, `idx_runners_jockey`, `idx_runners_trainer`. No rows were changed or removed, and the indexes can be recreated at any time. Cloudflare reported 76,648 rows written by 17:56 UTC that day (49,000 the day before); see docs/D1_BUDGET.md. |

## 2026-11-27 — futures pools are not races (from `main`)

| When (UTC) | Commit | Workflow run | What it did |
|---|---|---|---|
| 22:48 | `0d98f86` | reinman-maintenance #3 (`exclude-non-races`) | Marked 4 Kentucky Derby futures pools that the PuntersEdge board had been stored as races (`KY_DERBY_FUTURES-20261126-2`, `KY_DERBY_SIRE_FUTURES-20261126-1`, `KY_DERBY_SIRE_FUTURES-20261127-1`, `KY_DERBY_FUTURES-20261127-2`; post time 2027-05-02) as `status='not_a_race'`, cancelled. Nothing deleted. They made the Today tab show races "to run" on finished days. The reader now skips such entries. (Run #2 failed before touching data: the command was not registered.) |

## 2026-11-28 — races with results marked official (from `main`)

| When (UTC) | Commit | Workflow run | What it did |
|---|---|---|---|
| 21:24 | `8168399` | reinman-maintenance #4 (`settle-resulted-races`) | Marked 44 races from 2026-11-23 (FL 8, MNR 7, MVR 10, PRX 9, ZIA 10) `status='official'`. Each already had an official result stored, but stayed `scheduled` because its result was saved before its card. Only the status changed. Training and form history only use official races, so these were invisible until now. Ingest now marks such races official itself. |

## 2026-12-01 — private R2 archive and free-tier guard (branch `claude/r2-archive-guard`)

| When (UTC) | Commit | Workflow | What it did |
|---|---|---|---|
| 03:21 | — | Cloudflare API | Created the private R2 bucket `rein-man-archive` (Standard storage, ENAM, no public URL or custom domain). |
| on deploy | branch merge | reinman-deploy (migration `0106_archive_guard`) | New tables `infra_limits`, `r2_state`, `r2_daily`, `archive_objects`, `infra_snapshots`, `archive_log`. No existing rows changed or removed. Baseline before: D1 210,911,232 bytes; 273 documents; 595 original chunks (86,949,888 bytes, 250 documents); 606 text chunks (18,483,243 bytes); 5,445 historical winner rows. Documents 121 and 233 are incomplete uploads (status `uploading`) and are left in D1. |
| on deploy | `claude/r2-verify-from-r2` merge | reinman-deploy (migration `0107_reverify_archive`) | Cleared `verified_at` on archive object for document 1: its first read-back hashed the D1 copy instead of the R2 object. Its D1 copy was never released. It is re-verified from R2 on the next archive run. |
| 04:23 | — | Settings → Release verified D1 copies (owner) | Released the D1 copies of all 248 originals verified in R2 (595 → 2 documents' chunks left: the incomplete uploads 121 and 233). Reported D1 size went from 211,152,896 to 130,461,696 bytes. |
