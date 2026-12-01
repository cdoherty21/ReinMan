-- Private R2 archive (bucket rein-man-archive) and the application-level free-tier guard.
--
-- The guard is application-level protection, not a provider billing cap: Cloudflare R2
-- bills usage beyond its free allowance once R2 is active, whatever this table says.
-- See docs/R2_ARCHIVE.md.

-- Configurable limits. Defaults are 80% of the R2 free allowance verified on 2026-12-01
-- (10 GB-month storage, 1,000,000 Class A, 10,000,000 Class B per month, Standard only).
-- Operation limits apply to every rolling 30 days, so they hold whatever the billing day is.
-- The application never raises these by itself.
CREATE TABLE IF NOT EXISTS infra_limits (
  key        TEXT PRIMARY KEY,
  value      INTEGER NOT NULL CHECK (value >= 0),
  note       TEXT
);
INSERT OR IGNORE INTO infra_limits (key, value, note) VALUES
  ('r2_storage_bytes', 8000000000, '8 GB of the 10 GB-month free allowance'),
  ('r2_class_a_30d', 800000, 'of 1,000,000 Class A per month'),
  ('r2_class_b_30d', 8000000, 'of 10,000,000 Class B per month'),
  ('r2_verify_max_age_hours', 48, 'R2 stops if Cloudflare usage was not reconciled this recently'),
  ('d1_storage_bytes', 400000000, '80% of the 500 MB per-database Workers Free limit');

-- One row. Every reservation is a single conditional UPDATE on this row, so concurrent
-- requests cannot both pass a limit (D1 runs one write at a time).
CREATE TABLE IF NOT EXISTS r2_state (
  id               INTEGER PRIMARY KEY CHECK (id = 1),
  paused           INTEGER NOT NULL DEFAULT 0,
  pause_reason     TEXT,
  stored_bytes     INTEGER NOT NULL DEFAULT 0,  -- bytes Rein Man has put and not deleted
  total_a          INTEGER NOT NULL DEFAULT 0,  -- all Class A reserved, ever (monotonic)
  total_b          INTEGER NOT NULL DEFAULT 0,  -- all Class B reserved, ever (monotonic)
  verified_at      TEXT,                        -- last successful Cloudflare reconciliation
  cf_class_a_30d   INTEGER,                     -- account-wide, measured by Cloudflare
  cf_class_b_30d   INTEGER,
  cf_stored_bytes  INTEGER,
  cf_mark_a        INTEGER,                     -- total_a when Cloudflare's numbers were read
  cf_mark_b        INTEGER,
  cf_mark_bytes    INTEGER,                     -- stored_bytes when Cloudflare's numbers were read
  last_token       TEXT,                        -- id of the latest granted reservation
  public_access    TEXT,                        -- 'private' | 'public' | 'unknown'
  warn_level       INTEGER NOT NULL DEFAULT 0,  -- highest warning sent: 0, 50, 75, 90, 100
  warn_period      TEXT,
  updated_at       TEXT
);
INSERT OR IGNORE INTO r2_state (id, public_access) VALUES (1, 'unknown');

-- Reserved operations per UTC day. Limits are checked against the last 30 days.
CREATE TABLE IF NOT EXISTS r2_daily (
  day      TEXT PRIMARY KEY,
  class_a  INTEGER NOT NULL DEFAULT 0,
  class_b  INTEGER NOT NULL DEFAULT 0
);

-- Where each document's original lives in R2. Content-addressed: identical files share
-- one object. D1 chunks are released only after a full read-back SHA-256 match.
CREATE TABLE IF NOT EXISTS archive_objects (
  document_id     INTEGER PRIMARY KEY REFERENCES documents(id),
  object_key      TEXT NOT NULL,
  sha256          TEXT NOT NULL,
  bytes           INTEGER NOT NULL,
  stored_at       TEXT NOT NULL,
  verified_at     TEXT,
  d1_released_at  TEXT
);

-- One row per UTC day, written by the daily reconciliation: storage growth and measured
-- Cloudflare usage for the Storage & Infrastructure page. NULL means not measured.
CREATE TABLE IF NOT EXISTS infra_snapshots (
  day               TEXT PRIMARY KEY,
  at                TEXT NOT NULL,
  d1_bytes          INTEGER,
  d1_rows_read      INTEGER,
  d1_rows_written   INTEGER,
  r2_stored_bytes   INTEGER,
  r2_class_a_30d    INTEGER,
  r2_class_b_30d    INTEGER
);

INSERT OR IGNORE INTO infra_limits (key, value, note) VALUES
  ('imports_paused', 0, '1 = new uploads and document scans wait (set from Settings)');

-- Migration and integrity log (one row per document action or batch, never per tick).
CREATE TABLE IF NOT EXISTS archive_log (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  at           TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
  action       TEXT NOT NULL,
  document_id  INTEGER,
  detail       TEXT
);
