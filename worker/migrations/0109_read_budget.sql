-- Match high-frequency predicates seen in Cloudflare D1 query analytics.
CREATE INDEX IF NOT EXISTS idx_races_post_time ON races(post_time);
CREATE INDEX IF NOT EXISTS idx_job_runs_job_started ON job_runs(job, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_job_runs_started ON job_runs(started_at);
