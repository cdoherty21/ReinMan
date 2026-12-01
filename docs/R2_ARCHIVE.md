# Private R2 archive and the free-tier guard

Original uploads (PDFs, CSV, JSON, text) move from D1 to the private R2 bucket
`rein-man-archive`. Structured racing data, extracted text, notes and every table the
app queries stay in D1.

## What this protection is, and what it is not

The guard is **application-level protection**. It stops Rein Man from starting R2
operations past the configured limits. It is **not a billing cap**: Cloudflare bills
R2 usage beyond the free allowance once R2 is active, whatever Rein Man does, and
anything else on the account (another Worker, the dashboard, a script) is not stopped
by it. It cannot guarantee zero charges. For a provider-side signal, set up a budget
alert (see "Manual steps").

## Allowances verified on 2026-12-01 (developers.cloudflare.com)

| Service | Free allowance | What happens past it |
|---|---|---|
| R2 Standard storage | 10 GB-month per month | billed: $0.015 per GB-month |
| R2 Class A (writes, lists) | 1,000,000 per month | billed: $4.50 per million |
| R2 Class B (reads, heads) | 10,000,000 per month | billed: $0.36 per million |
| R2 Infrequent Access | no free allowance | Rein Man never uses it |
| D1 (Workers Free) | 5M rows read and 100k written per day, 500 MB per database, 5 GB total | queries fail until 00:00 UTC; no charge |
| Workers (Free) | 100k requests per day, 10 ms CPU | requests fail; no charge |

Cloudflare rounds billable R2 usage up to the next unit (1,000,001 operations bill as
2 million), so the safety limits stay well below the allowances.

## Safety limits (`infra_limits`, migration 0106)

| Key | Value | Basis |
|---|---|---|
| `r2_storage_bytes` | 8,000,000,000 | 80% of 10 GB |
| `r2_class_a_30d` | 800,000 | 80% of 1,000,000, over any rolling 30 days |
| `r2_class_b_30d` | 8,000,000 | 80% of 10,000,000, over any rolling 30 days |
| `r2_verify_max_age_hours` | 48 | R2 stops when Cloudflare's numbers are older |
| `d1_storage_bytes` | 400,000,000 | shown against D1 size (80% of 500 MB) |

The 8 GB / 800,000 / 8,000,000 requested were checked against the current allowances
and kept: each is 80% of the free amount. Operation limits use a rolling 30-day window,
so they hold whatever day the billing cycle starts. The app never raises a limit;
changing one takes a reviewed migration.

## How the guard works (`worker/src/archive.ts`)

* **Reserve before every operation.** One conditional `UPDATE` on `r2_state` checks
  every rule and adds the reservation, so concurrent requests cannot both pass a limit
  (D1 executes one write at a time). Bytes are counted before a put; operations stay
  counted even if they fail, and every retry reserves again, so usage is never
  under-counted. Uploads are single puts of at most 95 MB (no multipart).
* **Account-wide.** `reinman r2-reconcile` (daily workflow and before each archive run)
  reads Cloudflare's GraphQL analytics for every bucket on the account. The guard uses
  the larger of Rein Man's own count and Cloudflare's measurement plus everything Rein
  Man reserved since. Unknown operation types are counted as Class A.
* **Fails closed.** No R2 operation runs when the last reconciliation is older than 48
  hours, the guard is paused, or the bucket was found public (r2.dev URL or a custom
  domain enabled). When the token cannot read bucket settings, public access shows as
  "not verified" on the dashboard.
* **Warnings** at 50%, 75% and 90% (one `job_runs` row each, `job='r2_guard'`; email from
  75% when Resend is configured). `r2-reconcile` exits non-zero at 90%, so GitHub emails
  the owner.
* **At 100%** the guard pauses itself and records why. The website keeps working,
  existing data is unchanged, new uploads keep being stored in D1 as before, and nothing
  retries on its own. Downloading an archived original returns a clear 503; its
  extracted text is still shown.
* **Monitoring cost:** reconciliation uses the GraphQL and REST APIs, not R2 operations.

### Resuming safely

1. Settings → Storage & Infrastructure: read the pause reason and the meters.
2. If a limit was reached, wait for usage to fall out of the 30-day window, or reduce
   usage. Raising a limit is a code change you choose to make.
3. Press **Resume R2**. It changes no limit; an operation still over a limit pauses
   the guard again.

## Migration of originals (`reinman archive-originals`, workflow `reinman-archive`)

Runs daily (08:41 UTC) or on demand, at most 60 documents per run.

1. Reconcile Cloudflare usage first (fails closed otherwise).
2. For each complete original still in D1: hash it (SHA-256), PUT it through the Worker
   with the hash. R2 rejects the write if the bytes differ. Keys are content-addressed
   (`originals/sha256/<hash>`): identical files are stored once.
3. Read it back from R2, hash again, and only then mark it verified.
4. Interrupted runs resume: archived documents are skipped, unverified ones re-checked.
   A guard refusal stops the batch.

Incomplete uploads (status `uploading`, fewer bytes than their recorded size) are never
migrated or removed. On 2026-12-01 there were two: documents 121 and 233.

The engine authenticates to the Worker with the workflow's GitHub OIDC token (audience
`rein-man-archive`; only this repository, only `refs/heads/main`), so no archive
secret exists.

**D1 copies are not removed by the migration.** Settings → **Release verified D1
copies** deletes the D1 chunks of up to 25 verified originals per press. After that the
Worker and the engine read those originals from R2 (`readOriginal`, `_original_bytes`).

### Rollback

* Before release: nothing to undo. D1 still holds every original; archive rows can be
  ignored.
* After release: D1 Time Travel restores the database to any minute in its retention
  window (`wrangler d1 time-travel restore rein-man --timestamp=...`). The R2 copies stay
  either way: objects are never deleted.

## Reclaiming D1 space

D1 has no `VACUUM`. Deleting rows frees pages for D1 to reuse, but the reported database
size may not shrink. On 2026-12-01 the database reported 210.9 MB while its rows held
about 122 MB, so about 89 MB were already free pages from earlier deletions.

The supported way to get a smaller file is to export the database and import it into a
new D1 database, then point the Worker and the workflows at the new id. That changes the
`D1_DATABASE_ID` secret and is not done automatically. Steps:

1. Pause imports in Settings; wait for running workflows to finish.
2. `npx wrangler d1 export rein-man --remote --output=rein-man.sql`
3. `npx wrangler d1 create rein-man-v2`, then
   `npx wrangler d1 execute rein-man-v2 --remote --file=rein-man.sql`
4. Compare row counts table by table between both databases.
5. Update the `D1_DATABASE_ID` repository secret, redeploy, resume imports.
6. Keep the old database until the new one has run for a week.

## Manual steps for the owner

* **Budget alert** (free, notification only): Cloudflare dashboard → Manage Account →
  Billing → Billable Usage → Set Budget Alert. Use the lowest amount allowed (greater
  than $0, for example $1). It emails you; it does not stop usage.
* **Token permissions:** reconciliation uses `CLOUDFLARE_ANALYTICS_TOKEN` (falls back to
  `CLOUDFLARE_DEPLOY_TOKEN`). It needs Account Analytics: Read. To confirm the bucket is
  private it also needs Workers R2 Storage: Read. Without them R2 stays stopped, or
  public access shows as not verified.
* Never enable the bucket's public development URL or a custom domain.
