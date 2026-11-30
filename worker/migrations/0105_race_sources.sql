-- Provider observations are keyed to an existing race. Only the official ingestion
-- path writes settlement tables or changes race status.
CREATE TABLE race_source_observations (
  race_id TEXT NOT NULL REFERENCES races(race_id),
  source TEXT NOT NULL,
  provider_id TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('card', 'result')),
  data TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (race_id, source, kind)
);

CREATE UNIQUE INDEX idx_race_source_provider
ON race_source_observations(source, provider_id, kind);
