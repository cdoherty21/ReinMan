"""Aggregate evidence for the current model and historical data, without running jobs."""
from __future__ import annotations

from .db import Database


def report(db: Database) -> dict:
    coverage = db.query("""
        SELECT substr(r.race_date, 1, 7) AS month, r.track_id, COUNT(*) AS races,
               COUNT(DISTINCT r.race_date) AS race_dates, SUM(r.status='official') AS official,
               COUNT(l.race_id) AS locked, COUNT(g.race_id) AS graded
          FROM races r
          LEFT JOIN locks l ON l.race_id=r.race_id
          LEFT JOIN grades g ON g.race_id=r.race_id
         WHERE r.is_cancelled=0
         GROUP BY month, r.track_id ORDER BY month, r.track_id
    """)
    baseline = db.query("""
        SELECT p.model_version,
               CASE WHEN json_valid(p.data_notes) THEN json_extract(p.data_notes,'$.odds_basis') END AS odds_basis,
               COUNT(*) AS races, SUM(g.status='graded') AS graded, SUM(g.status='no_contest') AS no_contest,
               SUM(g.status='top1_scratched') AS top1_scratched,
               AVG(CASE WHEN g.status='graded' THEN COALESCE(g.top1_finish=1, 0) END) AS win_rate,
               AVG(CASE WHEN g.status='graded' THEN COALESCE(g.winner_rank<=3, 0) END) AS top_three_rate,
               COUNT(CASE WHEN g.status='graded' THEN g.log_loss END) AS log_loss_races,
               AVG(CASE WHEN g.status='graded' THEN g.log_loss END) AS log_loss,
               AVG(CASE WHEN g.status='graded' THEN g.brier END) AS brier
          FROM grades g JOIN locks l ON l.race_id=g.race_id AND l.prediction_id=g.prediction_id
          JOIN predictions p ON p.prediction_id=l.prediction_id
         GROUP BY p.model_version, odds_basis ORDER BY p.model_version, odds_basis
    """)
    sources = db.query("""
        SELECT source, COUNT(*) AS races, SUM(status='official') AS official
          FROM races WHERE is_cancelled=0 GROUP BY source ORDER BY races DESC, source
    """)
    historical = db.one("""
        SELECT (SELECT COUNT(*) FROM historical_winners) AS archived_winners,
               (SELECT COUNT(*) FROM chart_lines) AS chart_lines
    """)
    models = db.query("""
        SELECT model_version, kind, status, train_window
          FROM models WHERE status='champion' ORDER BY model_version
    """)
    evidence = db.one("""
        WITH runner_data AS (
            SELECT horse_id, race_id, program_number, horse_name, scratched,
                   CASE WHEN json_valid(extra) THEN extra ELSE '{}' END AS info
              FROM runners
        ), program_evidence AS (
            SELECT COUNT(DISTINCT horse_id) AS entered_horse_ids,
                   COUNT(DISTINCT CASE WHEN EXISTS (
                       SELECT 1 FROM json_each(info, '$.past_performances') pp
                        WHERE pp.type='object' AND json_extract(pp.value, '$.date') < r.race_date
                          AND json_type(pp.value, '$.finish') IN ('integer', 'real')
                   ) THEN horse_id END) AS program_history_horse_ids,
                   COUNT(DISTINCT CASE WHEN EXISTS (
                       SELECT 1 FROM json_each(info, '$.past_performances') pp
                        WHERE pp.type='object' AND json_extract(pp.value, '$.date') < r.race_date
                          AND json_type(pp.value, '$.speed_fig') IN ('integer', 'real')
                   ) THEN horse_id END) AS program_speed_horse_ids,
                   COUNT(DISTINCT CASE WHEN EXISTS (
                       SELECT 1 FROM json_each(info, '$.workouts') w
                        WHERE w.type='object' AND json_extract(w.value, '$.date') < r.race_date
                          AND json_type(w.value, '$.time') IN ('integer', 'real')
                   ) THEN horse_id END) AS timed_workout_horse_ids
              FROM runner_data u JOIN races r USING(race_id)
        ), confirmed_starts AS (
            SELECT COUNT(DISTINCT u.horse_id) AS official_finish_horse_ids,
                   COUNT(*) AS matched_official_starts
              FROM runner_data u JOIN races r USING(race_id)
             WHERE r.status='official' AND r.is_cancelled=0 AND u.scratched=0 AND EXISTS (
                   SELECT 1 FROM result_finishers f WHERE f.race_id=u.race_id
                      AND f.program_number=u.program_number
                      AND lower(trim(f.horse_name))=lower(trim(u.horse_name))
             )
        )
        SELECT * FROM program_evidence CROSS JOIN confirmed_starts
    """)
    from .features import _chart_lines

    chart = _chart_lines(db, ensure=False)
    for key, label in (("rm_speed", "speed"), ("rm_early", "early_pace"), ("rm_late", "closing_pace")):
        historical[f"chart_{label}_name_keys"] = sum(any(key in line for line in lines) for lines in chart.values())
        historical[f"chart_{label}_lines"] = sum(key in line for lines in chart.values() for line in lines)

    infrastructure = db.query("""
        SELECT day, at, d1_bytes, d1_rows_read, d1_rows_written,
               r2_stored_bytes, r2_class_a_30d, r2_class_b_30d
          FROM infra_snapshots ORDER BY day DESC LIMIT 3
    """)
    archive = db.one("""
        SELECT COUNT(*) AS archived_documents, COUNT(DISTINCT object_key) AS unique_objects,
               COUNT(verified_at) AS verified_documents, COUNT(d1_released_at) AS released_documents
          FROM archive_objects
    """)
    learning = db.query("""
        SELECT model_version, kind, status, train_window FROM models
         WHERE status!='champion' ORDER BY created_at DESC LIMIT 20
    """)
    learning_runs = db.query("""
        SELECT started_at, status,
               CASE WHEN json_valid(details) THEN json_extract(details, '$.status') END AS outcome,
               CASE WHEN json_valid(details)
                    THEN COALESCE(json_extract(details, '$.race_days'),
                                  json_extract(details, '$.official_race_days')) END AS race_days
          FROM job_runs WHERE job='train' ORDER BY id DESC LIMIT 8
    """)
    results = db.query("""
        SELECT source, COUNT(*) AS results, COUNT(winning_time) AS timed_races
          FROM results GROUP BY source ORDER BY results DESC, source
    """)
    return {"horse_evidence": evidence, "result_sources": results,
            "infrastructure_snapshots_utc": infrastructure, "archive": archive,
            "recent_learning_runs": learning_runs, "other_registered_models": learning,
            "coverage_by_month_and_track": coverage, "sources": sources, "supplemental_records": historical,
            "locked_prediction_baseline": baseline, "champion": models}
