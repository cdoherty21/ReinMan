-- Disposable, private, bounded acceleration cache. Original racing records are untouched.
CREATE TABLE IF NOT EXISTS monitor_history_manifest (
    kind TEXT PRIMARY KEY,
    cutoff TEXT NOT NULL,
    token TEXT NOT NULL,
    format INTEGER NOT NULL,
    ready INTEGER NOT NULL DEFAULT 0,
    parts INTEGER NOT NULL DEFAULT 0,
    digest TEXT
);
CREATE TABLE IF NOT EXISTS monitor_history_parts (
    kind TEXT NOT NULL,
    part INTEGER NOT NULL,
    token TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (kind, part)
);
-- Invalidate the manifest in the SAME transaction as any relevant source mutation.
-- The compressed payload is never trusted without a matching ready manifest.
-- A single delete invalidates a whole build; subsequent mutations don't rewrite metadata.
CREATE TRIGGER IF NOT EXISTS mhc_races_insert BEFORE INSERT ON races
BEGIN
    DELETE FROM monitor_history_manifest WHERE kind='races' AND (NEW.race_date < cutoff OR EXISTS (SELECT 1 FROM races r WHERE r.race_id=NEW.race_id AND r.race_date < cutoff));
END;
CREATE TRIGGER IF NOT EXISTS mhc_races_update BEFORE UPDATE ON races
BEGIN
    DELETE FROM monitor_history_manifest WHERE kind='races' AND (OLD.race_date < cutoff OR NEW.race_date < cutoff);
END;
CREATE TRIGGER IF NOT EXISTS mhc_races_delete BEFORE DELETE ON races
BEGIN
    DELETE FROM monitor_history_manifest WHERE kind='races' AND (OLD.race_date < cutoff);
END;
CREATE TRIGGER IF NOT EXISTS mhc_runners_insert BEFORE INSERT ON runners
BEGIN
    DELETE FROM monitor_history_manifest WHERE kind='races' AND (EXISTS (SELECT 1 FROM races r WHERE r.race_id=NEW.race_id AND r.race_date < cutoff));
END;
CREATE TRIGGER IF NOT EXISTS mhc_runners_update BEFORE UPDATE ON runners
BEGIN
    DELETE FROM monitor_history_manifest WHERE kind='races' AND (EXISTS (SELECT 1 FROM races r WHERE r.race_id=OLD.race_id AND r.race_date < cutoff) OR EXISTS (SELECT 1 FROM races r WHERE r.race_id=NEW.race_id AND r.race_date < cutoff));
END;
CREATE TRIGGER IF NOT EXISTS mhc_runners_delete BEFORE DELETE ON runners
BEGIN
    DELETE FROM monitor_history_manifest WHERE kind='races' AND (EXISTS (SELECT 1 FROM races r WHERE r.race_id=OLD.race_id AND r.race_date < cutoff));
END;
CREATE TRIGGER IF NOT EXISTS mhc_result_finishers_insert BEFORE INSERT ON result_finishers
BEGIN
    DELETE FROM monitor_history_manifest WHERE kind='races' AND (EXISTS (SELECT 1 FROM races r WHERE r.race_id=NEW.race_id AND r.race_date < cutoff));
END;
CREATE TRIGGER IF NOT EXISTS mhc_result_finishers_update BEFORE UPDATE ON result_finishers
BEGIN
    DELETE FROM monitor_history_manifest WHERE kind='races' AND (EXISTS (SELECT 1 FROM races r WHERE r.race_id=OLD.race_id AND r.race_date < cutoff) OR EXISTS (SELECT 1 FROM races r WHERE r.race_id=NEW.race_id AND r.race_date < cutoff));
END;
CREATE TRIGGER IF NOT EXISTS mhc_result_finishers_delete BEFORE DELETE ON result_finishers
BEGIN
    DELETE FROM monitor_history_manifest WHERE kind='races' AND (EXISTS (SELECT 1 FROM races r WHERE r.race_id=OLD.race_id AND r.race_date < cutoff));
END;
CREATE TRIGGER IF NOT EXISTS mhc_chart_lines_insert BEFORE INSERT ON chart_lines
BEGIN
    DELETE FROM monitor_history_manifest WHERE kind='charts';
END;
CREATE TRIGGER IF NOT EXISTS mhc_chart_lines_update BEFORE UPDATE ON chart_lines
BEGIN
    DELETE FROM monitor_history_manifest WHERE kind='charts';
END;
CREATE TRIGGER IF NOT EXISTS mhc_chart_lines_delete BEFORE DELETE ON chart_lines
BEGIN
    DELETE FROM monitor_history_manifest WHERE kind='charts';
END;
CREATE TRIGGER IF NOT EXISTS mhc_historical_winners_insert BEFORE INSERT ON historical_winners
BEGIN
    DELETE FROM monitor_history_manifest WHERE kind='winners';
END;
CREATE TRIGGER IF NOT EXISTS mhc_historical_winners_update BEFORE UPDATE ON historical_winners
BEGIN
    DELETE FROM monitor_history_manifest WHERE kind='winners';
END;
CREATE TRIGGER IF NOT EXISTS mhc_historical_winners_delete BEFORE DELETE ON historical_winners
BEGIN
    DELETE FROM monitor_history_manifest WHERE kind='winners';
END;
