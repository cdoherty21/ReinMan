"""Forward-only shadow comparisons, independent of the promotion gate."""
from __future__ import annotations

import json
import logging
import math
from datetime import timedelta

from . import quota
from .db import D1BudgetExceeded, Database
from .models import load_model
from .util import now_iso, parse_iso, to_iso

log = logging.getLogger(__name__)
CONTENDERS = 2
WINDOW_MIN = 60
SETTLE_LIMIT = 60


def enabled(db: Database) -> bool:
    # Main can be checked out by a scheduled job before deploy applies the migration.
    # Nonessential work fails closed well before the core D1 reserve.
    return quota.may(db, "background") and bool(db.scalar(
        "SELECT 1 FROM sqlite_schema WHERE name='model_arena_races' AND type='table'"))


def challengers(db: Database, king: str) -> list:
    rows = db.query(
        "SELECT model_version, artifact FROM models WHERE model_version != ? "
        "AND status IN ('candidate','retired','rejected') "
        "ORDER BY created_at DESC, model_version DESC LIMIT ?", [king, CONTENDERS])
    out = []
    for row in rows:
        try:
            out.append((row["model_version"], load_model(json.loads(row["artifact"]))))
        except (ValueError, KeyError, TypeError, ImportError):
            log.warning("Unable to load arena model %s", row["model_version"], exc_info=True)
    return out


def eligible(db: Database, race_date: str, now: str) -> set[str]:
    upper = to_iso(parse_iso(now) + timedelta(minutes=WINDOW_MIN))
    return {r["race_id"] for r in db.query(
        "SELECT r.race_id FROM races r LEFT JOIN model_arena_races a ON a.race_id=r.race_id "
        "WHERE r.post_time > ? AND r.post_time <= ? AND r.race_date=? AND r.status='scheduled' "
        "AND r.is_cancelled=0 AND a.race_id IS NULL", [now, upper, race_date])}


def _forecast(progs, probs, picks=None):
    if len(progs) != len(probs) or len(set(progs)) != len(progs):
        raise ValueError("invalid forecast field")
    values = [float(p) for p in probs]
    if not all(math.isfinite(p) and 0 <= p <= 1 for p in values) or not math.isclose(sum(values), 1, abs_tol=1e-6):
        raise ValueError("invalid win probabilities")
    order = picks or sorted(progs, key=lambda prog: -values[progs.index(prog)])[:3]
    return {"p": {k: round(v, 8) for k, v in zip(progs, values)}, "picks": list(order)}


def snapshot(analysis: dict, king: str, models: list) -> dict | None:
    # Inputs are what the official model received on this exact prediction pass.
    # Omit races with no real market quote for a fair market-baseline comparison.
    market = analysis["market"]
    race = analysis["race"]
    at = now_iso()
    if market is None or at >= race["post_time"]:
        return None
    progs = analysis["progs"]
    selection = analysis["selection"]
    forecasts = {king: _forecast(progs, analysis["p"],
                                  [selection[k] for k in ("top1", "top2", "top3") if selection.get(k)])}
    for version, model in models:
        try:
            probs, _ = model.predict(analysis["features"], market)
            forecasts[version] = _forecast(progs, probs)
        except (ValueError, ArithmeticError, RuntimeError):
            log.warning("Unable to score arena model %s", version, exc_info=True)
    if len(forecasts) < 2:
        return None
    return {"race_id": race["race_id"], "captured_at": at, "post_time": race["post_time"],
            "champion": king, "odds_basis": analysis["data_notes"]["odds_basis"], "forecasts": forecasts}


def record(db: Database, rows: list[dict]) -> int:
    if not rows or not quota.may(db, "background"):
        return 0
    before = db.rows_written
    db.insert_many("model_arena_races", rows, verb="INSERT OR IGNORE")
    return db.rows_written - before


def score(forecasts: dict, result) -> dict | None:
    """Use the same complete starter field for all models. Never infer missing results."""
    actual = {str(f["program_number"]) for f in result.fin if f["program_number"]}
    winners = {str(f["program_number"]) for f in result.fin if f["finish_position"] == 1 and f["program_number"]}
    if result.cancelled or not result.official or len(actual) < 2 or not winners:
        return None
    scored = {}
    for version, forecast in forecasts.items():
        probs = forecast["p"]
        # An intervening scratch or unmatched official field invalidates the
        # entire pair. Keep the pick record, but don't change it after the fact.
        if set(probs) != actual or actual.intersection(result.scratched_programs):
            return None
        p = sum(probs[k] for k in winners)
        scored[version] = {"win": int(forecast["picks"][0] in winners),
                           "top3": int(bool(winners.intersection(forecast["picks"]))),
                           "loss": -math.log(min(1, max(p, 1e-9)))}
    return scored


def settle(db: Database, result_for) -> int:
    now = now_iso()
    cutoff = to_iso(parse_iso(now) - timedelta(days=7))
    try:
        if not enabled(db):
            return 0
        pending = db.query(
            "SELECT a.race_id,a.forecasts,a.post_time,a.captured_at FROM model_arena_races a "
            "WHERE a.settled_at IS NULL AND a.post_time <= ? AND (a.post_time < ? "
            "OR EXISTS (SELECT 1 FROM results WHERE race_id=a.race_id) "
            "OR EXISTS (SELECT 1 FROM races WHERE race_id=a.race_id AND is_cancelled=1)) "
            "ORDER BY a.post_time LIMIT ?", [now, cutoff, SETTLE_LIMIT])
        done = 0
        for row in pending:
            if not quota.may(db, "background"):
                break
            result = result_for(row["race_id"])
            revised_post = (result.race or {}).get("post_time")
            crossed_post = bool(revised_post and revised_post <= row["captured_at"])
            scores = None if crossed_post else score(json.loads(row["forecasts"]), result)
            # Allow incomplete charts or late scratch updates to settle before
            # closing an unavailable comparison after a week.
            if scores is None and not crossed_post and not result.cancelled and row["post_time"] >= cutoff:
                continue
            db.execute("UPDATE model_arena_races SET settled_at=?,scores=? "
                       "WHERE race_id=? AND settled_at IS NULL",
                       [now, json.dumps(scores) if scores else None, row["race_id"]])
            done += 1
        return done
    except D1BudgetExceeded:
        log.warning("Arena grading deferred: D1 reserve")
        return 0
