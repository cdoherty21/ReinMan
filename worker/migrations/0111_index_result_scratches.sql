-- The grader reads only the scratches for one race for every settlement.
-- Cover the lookup so D1 can return the names without scanning the scratch history.
CREATE INDEX IF NOT EXISTS idx_result_scratches_race_name ON result_scratches(race_id, horse_name);
