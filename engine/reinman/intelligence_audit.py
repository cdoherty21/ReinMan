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
    return {"coverage_by_month_and_track": coverage, "sources": sources, "supplemental_records": historical,
            "locked_prediction_baseline": baseline, "champion": models}
