-- Forward-only paper bets. This does not modify live picks, models or wager history.
CREATE TABLE paper_strategy_races (
  race_id TEXT PRIMARY KEY,
  campaign TEXT NOT NULL,
  race_date TEXT NOT NULL,
  track_id TEXT NOT NULL,
  surface TEXT,
  distance_yards INTEGER,
  captured_at TEXT NOT NULL,
  quote_at TEXT NOT NULL CHECK(quote_at <= captured_at),
  post_time TEXT NOT NULL CHECK(captured_at < post_time),
  champion TEXT NOT NULL,
  choices TEXT NOT NULL CHECK(json_valid(choices)),
  settled_at TEXT,
  settlement TEXT CHECK(settlement IS NULL OR json_valid(settlement))
);
CREATE INDEX idx_paper_pending ON paper_strategy_races(post_time) WHERE settled_at IS NULL;
CREATE INDEX idx_paper_date ON paper_strategy_races(race_date);
CREATE INDEX idx_paper_recent ON paper_strategy_races(captured_at DESC, race_id DESC);
CREATE TRIGGER paper_strategy_prepost BEFORE INSERT ON paper_strategy_races
WHEN NOT EXISTS (
  SELECT 1 FROM races WHERE race_id=NEW.race_id AND post_time=NEW.post_time
  AND post_time > strftime('%Y-%m-%dT%H:%M:%fZ','now')
  AND status='scheduled' AND is_cancelled=0
) BEGIN SELECT RAISE(IGNORE); END;
CREATE TRIGGER paper_strategy_no_replace BEFORE INSERT ON paper_strategy_races
WHEN EXISTS (SELECT 1 FROM paper_strategy_races WHERE race_id=NEW.race_id)
BEGIN SELECT RAISE(IGNORE); END;
CREATE TRIGGER paper_strategy_no_delete BEFORE DELETE ON paper_strategy_races
BEGIN SELECT RAISE(ABORT,'paper strategy records are immutable'); END;
CREATE TRIGGER paper_strategy_immutable BEFORE UPDATE ON paper_strategy_races
WHEN OLD.settled_at IS NOT NULL OR NEW.settled_at IS NULL OR NEW.settlement IS NULL
 OR OLD.race_id IS NOT NEW.race_id OR OLD.campaign IS NOT NEW.campaign
 OR OLD.race_date IS NOT NEW.race_date OR OLD.track_id IS NOT NEW.track_id
 OR OLD.surface IS NOT NEW.surface OR OLD.distance_yards IS NOT NEW.distance_yards
 OR OLD.captured_at IS NOT NEW.captured_at OR OLD.quote_at IS NOT NEW.quote_at
 OR OLD.post_time IS NOT NEW.post_time OR OLD.champion IS NOT NEW.champion
 OR OLD.choices IS NOT NEW.choices
BEGIN SELECT RAISE(ABORT,'paper choices and settlements are immutable'); END;
-- Only changed race dates are re-aggregated, not the entire race ledger every poll.
CREATE TABLE paper_strategy_dirty_days (race_date TEXT PRIMARY KEY);
CREATE TABLE paper_strategy_days (
  race_date TEXT PRIMARY KEY,
  summary TEXT NOT NULL CHECK(json_valid(summary))
);
CREATE TRIGGER paper_strategy_dirty AFTER UPDATE OF settlement ON paper_strategy_races
BEGIN INSERT OR IGNORE INTO paper_strategy_dirty_days(race_date) VALUES (NEW.race_date); END;
-- Incomplete official charts/payoffs wait before another expensive settlement read.
CREATE TABLE paper_strategy_retry (
  race_id TEXT PRIMARY KEY,
  retry_after TEXT NOT NULL
);
