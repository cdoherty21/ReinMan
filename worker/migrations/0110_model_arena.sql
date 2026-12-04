-- Separate from official predictions/locks: one immutable pre-post comparison
-- per race, holding all contenders on exactly the same card and odds snapshot.
CREATE TABLE model_arena_races (
  race_id TEXT PRIMARY KEY,
  captured_at TEXT NOT NULL,
  post_time TEXT NOT NULL CHECK(captured_at < post_time),
  champion TEXT NOT NULL,
  odds_basis TEXT NOT NULL,
  forecasts TEXT NOT NULL,
  settled_at TEXT,
  scores TEXT
);

CREATE INDEX idx_model_arena_pending ON model_arena_races(post_time) WHERE settled_at IS NULL;

CREATE TRIGGER model_arena_prepost BEFORE INSERT ON model_arena_races
WHEN NOT EXISTS (
  SELECT 1 FROM races WHERE race_id = NEW.race_id AND post_time = NEW.post_time
    AND post_time > strftime('%Y-%m-%dT%H:%M:%fZ','now')
    AND status = 'scheduled' AND is_cancelled = 0
) BEGIN SELECT RAISE(IGNORE); END;

CREATE TRIGGER model_arena_immutable BEFORE UPDATE ON model_arena_races
WHEN OLD.settled_at IS NOT NULL OR NEW.settled_at IS NULL
  OR OLD.race_id != NEW.race_id OR OLD.captured_at != NEW.captured_at
  OR OLD.post_time != NEW.post_time OR OLD.champion != NEW.champion
  OR OLD.odds_basis != NEW.odds_basis OR OLD.forecasts != NEW.forecasts
BEGIN SELECT RAISE(ABORT, 'arena forecasts are immutable'); END;

CREATE TABLE model_arena_totals (
  model_version TEXT NOT NULL,
  opponent TEXT NOT NULL, -- empty only for the king's own record, counted once per race
  races INTEGER NOT NULL,
  wins INTEGER NOT NULL,
  top3 INTEGER NOT NULL,
  loss REAL NOT NULL,
  opponent_wins INTEGER NOT NULL,
  opponent_loss REAL NOT NULL,
  PRIMARY KEY(model_version, opponent)
) WITHOUT ROWID;

CREATE TRIGGER model_arena_tally AFTER UPDATE OF scores ON model_arena_races
WHEN NEW.scores IS NOT NULL BEGIN
  INSERT INTO model_arena_totals
    (model_version, opponent, races, wins, top3, loss, opponent_wins, opponent_loss)
  SELECT key, CASE WHEN key = NEW.champion THEN '' ELSE NEW.champion END, 1,
    value ->> '$.win', value ->> '$.top3', value ->> '$.loss',
    CASE WHEN key = NEW.champion THEN 0 ELSE NEW.scores -> NEW.champion ->> '$.win' END,
    CASE WHEN key = NEW.champion THEN 0 ELSE NEW.scores -> NEW.champion ->> '$.loss' END
  FROM json_each(NEW.scores) WHERE true
  ON CONFLICT(model_version, opponent) DO UPDATE SET
    races = races + 1, wins = wins + excluded.wins, top3 = top3 + excluded.top3,
    loss = loss + excluded.loss, opponent_wins = opponent_wins + excluded.opponent_wins,
    opponent_loss = opponent_loss + excluded.opponent_loss;
END;
