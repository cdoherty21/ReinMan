ALTER TABLE free_pp_urls ADD COLUMN etag TEXT;
ALTER TABLE free_pp_urls ADD COLUMN last_modified TEXT;
ALTER TABLE free_pp_urls ADD COLUMN content_sha256 TEXT;
ALTER TABLE free_pp_urls ADD COLUMN last_success_at TEXT;
ALTER TABLE free_pp_urls ADD COLUMN last_failure_at TEXT;
ALTER TABLE free_pp_urls ADD COLUMN retry_after TEXT;
ALTER TABLE free_pp_urls ADD COLUMN consecutive_failures INTEGER NOT NULL DEFAULT 0;
