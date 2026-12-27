"""Prospective $2 paper win strategies, on the same fresh live-tote opportunities.

Fixed v1 hypotheses, not an optimized/backfitted betting recommendation. Every race
stores all ten decisions before post, including passes. No real bets are placed;
the official model, betting policy and existing audit ledger are untouched.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
import json
import logging
import math
from zoneinfo import ZoneInfo

import numpy as np
from scipy.stats import t

from . import quota
from .db import Database, D1Database, D1BudgetExceeded
from .features import FEATURES
from .util import now_iso, parse_iso, to_iso

log = logging.getLogger("reinman.paper_strategies")
CAMPAIGN = "paper-v1"
STAKE = 2.0
WINDOW_MIN = 16
QUOTE_MAX_MIN = 5
SETTLE_LIMIT = 60
CAPTURE_LIMIT = 60
MIN_BETS = 500
MIN_DAYS = 30
CHECKPOINT_DAYS = 60
GRACE_DAYS = 7
CACHE_KEY = "paper_strategies_v1"
MAX_DB_BYTES = 450_000_000
STRATEGIES = (
    ("favorite", "Market favorite", "Lowest live tote odds; comparator on every captured field."),
    ("king_value", "King value", "Current king probability; largest estimated EV of at least 15%."),
    ("fundamental", "Fundamental value", "King's no-market component; largest estimated EV of at least 15%."),
    ("conservative", "Market-shrunk value", "25% king, 75% normalized live market; estimated EV of at least 10%."),
    ("speed", "Speed figures", "Best race-relative prior speed figures."),
    ("pace", "Pace fit", "Prior running style suited to projected pace."),
    ("connections", "Trainer + jockey", "Race-relative recent observed connection win rates."),
    ("course", "Track / surface fit", "Race-relative prior track, surface and distance form."),
    ("form", "Recent form", "Last-three top-three rate and long-run form."),
    ("shortener", "Tote shortener", "Largest live shortening relative to the morning line, at least 20%."),
)
IDS = tuple(s[0] for s in STRATEGIES)


def enabled(db: Database) -> bool:
    if not quota.may(db, "stats"):
        return False
    names = ("paper_strategy_races", "paper_strategy_retry", "paper_strategy_days",
             "paper_strategy_dirty_days", "paper_strategy_prepost", "paper_strategy_no_replace",
             "paper_strategy_no_delete", "paper_strategy_immutable", "paper_strategy_dirty")
    marks = ",".join("?" for _ in names)
    return db.scalar(f"SELECT COUNT(*) FROM sqlite_schema WHERE name IN ({marks})", names) == len(names)


def eligible(db: Database, races: list[dict], fresh: dict, now: str) -> set[str]:
    # No fresh board means no research query, no simulated wager, no extra feed call.
    dt = parse_iso(now)
    candidates = []
    for r in races:
        read = fresh.get(r["race_id"]) or {}
        try:
            at = parse_iso(read["read_at"]) if read.get("read_at") else None
            post = parse_iso(r["post_time"])
        except (ValueError, TypeError):
            continue
        if at and post and timedelta(0) <= dt - at <= timedelta(minutes=QUOTE_MAX_MIN) and (
                timedelta(0) < post - dt <= timedelta(minutes=WINDOW_MIN)):
            candidates.append(r["race_id"])
    if not candidates or not enabled(db):
        return set()
    if isinstance(db, D1Database) and (db.size_bytes is None or db.size_bytes >= MAX_DB_BYTES):
        log.warning("Paper capture deferred: D1 storage headroom unavailable")
        return set()
    candidates = candidates[:CAPTURE_LIMIT]
    marks = ",".join("?" for _ in candidates)
    stored = {r["race_id"] for r in db.query(
        f"SELECT race_id FROM paper_strategy_races WHERE race_id IN ({marks})", candidates)}
    return set(candidates) - stored


def _pass(reason):
    return {"program": None, "reason": reason}


def _bet(progs, odds, i, reason, **extra):
    return {"program": progs[i], "odds": float(odds[i]), "reason": reason, **extra}


def _best(values, eligible_mask):
    ids = np.flatnonzero(np.isfinite(values) & eligible_mask)
    if not len(ids):
        return None
    return int(ids[np.argmax(values[ids])])


def _ev(progs, odds, probabilities, minimum, reason):
    if probabilities is None or len(probabilities) != len(odds):
        return _pass("model component unavailable")
    p = np.asarray(probabilities, dtype=float)
    if not np.all(np.isfinite(p)) or np.any(p < 0) or not np.isclose(p.sum(), 1, atol=1e-5):
        return _pass("invalid probability field")
    ev = p * (1 + odds) - 1
    # Frozen v1 risk filters. These are research hypotheses, not proved edges.
    i = _best(ev, (p >= .10) & (odds <= 8) & (ev >= minimum))
    return _pass("no qualifying estimated value") if i is None else _bet(
        progs, odds, i, reason, probability=float(p[i]), estimated_ev=float(ev[i]))


def _ranks(values):
    """Rank within comparable field only, with midranks for ties and no imputation."""
    n = len(values)
    finite = np.isfinite(values)
    valid = values[finite]
    out = np.full(n, np.nan)
    if len(valid) < max(3, math.ceil(n / 2)) or np.ptp(valid) <= 1e-12:
        return out
    out[finite] = [(np.sum(valid < v) + .5 * np.sum(valid == v)) / len(valid) for v in valid]
    return out


def _rank_pick(progs, odds, signals, reason):
    ranked = np.array([_ranks(a) for a in signals])
    # Average only available independent measurements; each individual metric
    # must have comparable coverage of at least half of the field.
    count = np.isfinite(ranked).sum(axis=0)
    score = np.divide(np.nansum(ranked, axis=0), count, out=np.full(len(progs), np.nan), where=count > 0)
    # Select the best measured runner, then pass if its price falls outside the
    # registered range; do not fall through to a weaker horse just to force a bet.
    i = _best(score, np.ones(len(progs), dtype=bool))
    if i is None:
        return _pass("insufficient comparable data")
    if not 1 <= odds[i] <= 8:
        return _pass("top-rated horse outside 1–8/1 price band")
    return _bet(progs, odds, i, reason, rank_score=float(score[i]))


def choices(a):
    progs = a["progs"]
    odds = np.array(a["market"], dtype=float)
    p = np.array(a["p"], dtype=float)
    X = a["features"]
    def col(name):
        return X[:, FEATURES.index(name)].copy()

    market = 1 / (1 + odds)
    market /= market.sum()
    comp = a["data_notes"].get("model_components", {}).get("fundamental")
    fundamental = [comp.get(program, np.nan) for program in progs] if comp else None
    out = {
        "favorite": _bet(progs, odds, int(np.argmin(odds)), "lowest available live odds"),
        "king_value": _ev(progs, odds, p, .15, "king estimated EV"),
        "fundamental": _ev(progs, odds, fundamental, .15, "no-market model estimated EV"),
        "conservative": _ev(progs, odds, .25*p+.75*market, .10, "market-shrunk estimated EV"),
        "speed": _rank_pick(progs, odds, [col("rm_speed_avg3"), col("pp_avg_speed3"),
                                         col("beyer_latest")], "relative prior speed"),
        "course": _rank_pick(progs, odds, [col("h_track_itm"), col("h_surface_itm"),
                                          col("h_dist_itm")], "track/surface/distance form"),
        "form": _rank_pick(progs, odds, [col("h_last3_itm"), col("h_win_rate"),
                                        col("h_itm_rate")], "recent and long-run form"),
    }
    scenario = (a.get("pace") or {}).get("scenario")
    out["pace"] = (_rank_pick(progs, odds, [col("pp_pace_adv"),
                    col("rm_late_avg3") if scenario == "Hot" else col("rm_early_avg3")], "pace suitability")
                   if scenario else _pass("pace scenario unavailable"))
    j, tr = col("j_win_30d"), col("t_win_30d")
    j[~(col("jockey_starts_30d_log") > 0)] = np.nan
    tr[~(col("trainer_starts_30d_log") > 0)] = np.nan
    out["connections"] = _rank_pick(progs, odds, [j, tr], "observed 30-day connection form")
    ml = np.array(a["ml"], dtype=float)
    with np.errstate(divide="ignore", invalid="ignore"):
        shortening = 1 - (1 + odds) / (1 + ml)
    if np.isfinite(ml).sum() < max(3, math.ceil(len(progs) / 2)):
        out["shortener"] = _pass("morning-line coverage insufficient")
    else:
        i = _best(shortening, np.isfinite(ml) & (ml > 0) & (shortening >= .20) & (odds >= 1) & (odds <= 8))
        out["shortener"] = (_bet(progs, odds, i, "live price shortened versus morning line",
                                 morning_line=float(ml[i]), shortening=float(shortening[i]))
                            if i is not None else _pass("no 20% shortening in price band"))
    return {k: out[k] for k in IDS}


def snapshot(a, champion, at=None):
    from .grading import entry
    at = at or now_iso()
    race = a["race"]
    quote = a["data_notes"].get("odds_as_of")
    if a["data_notes"].get("odds_basis") != "live" or not quote or a.get("market") is None:
        return None
    captured, quoted, post = map(parse_iso, (at, quote, race["post_time"]))
    if not (timedelta(0) < post - captured <= timedelta(minutes=WINDOW_MIN) and
            timedelta(0) <= captured - quoted <= timedelta(minutes=QUOTE_MAX_MIN)):
        return None
    progs = a["progs"]
    odds = np.asarray(a["market"], dtype=float)
    # V1 excludes coupled/ambiguous interests instead of double-counting tote odds.
    if len(progs) < 3 or len({entry(p) for p in progs}) != len(progs) or (
            len(odds) != len(progs) or not np.all(np.isfinite(odds) & (odds > 0))):
        return None
    return {"race_id": race["race_id"], "campaign": CAMPAIGN, "race_date": race["race_date"],
            "track_id": race["track_id"], "surface": race.get("surface"), "distance_yards": race.get("distance_yards"),
            "captured_at": at, "quote_at": quote, "post_time": race["post_time"], "champion": champion,
            "choices": choices(a)}


def record(db, rows):
    if not rows or not enabled(db) or (isinstance(db, D1Database) and
                                      (db.size_bytes is None or db.size_bytes >= MAX_DB_BYTES)):
        return 0
    rows = rows[:CAPTURE_LIMIT]
    cols = list(rows[0])
    per = max(1, db.max_params//len(cols))
    inserted = 0
    for index in range(0, len(rows), per):
        chunk = rows[index:index+per]
        marks = ",".join("("+",".join("?" for _ in cols)+")" for _ in chunk)
        params = [json.dumps(row[k]) if k == "choices" else row[k] for row in chunk for k in cols]
        inserted += len(db.query(f"INSERT OR IGNORE INTO paper_strategy_races ({','.join(cols)}) "
                                 f"VALUES {marks} RETURNING race_id", params))
    return inserted


def settle_choices(row, result, expired):
    from .grading import entry, _payout
    revised = (result.race or {}).get("post_time")
    crossed = bool(revised and revised <= row["captured_at"])
    out = {}
    for sid, pick in json.loads(row["choices"]).items():
        program = pick["program"]
        if not program:
            out[sid] = {"status": "pass", "return": None}
            continue
        e = entry(program)
        if crossed:
            out[sid] = {"status": "unpriced", "return": None, "reason": "post time revised before capture"}
        elif result.cancelled or e in result.scratched:
            out[sid] = {"status": "void", "return": STAKE}
        elif not result.official or not result.winners or e not in result.pos:
            if not expired:
                return None
            out[sid] = {"status": "unpriced", "return": None, "reason": "official starter/result unavailable"}
        elif e in result.winners:
            official = result.payoff_field(e, "win_payoff")
            pool = _payout(result.payoffs, "WIN", [e], STAKE)
            value = official if official is not None else pool
            if (value is None or not math.isfinite(value) or value <= 0 or
                    (official is not None and pool is not None and abs(official-pool) > .011)):
                if not expired:
                    return None
                out[sid] = {"status": "unpriced", "return": None, "reason": "missing or conflicting official payoff"}
            else:
                out[sid] = {"status": "won", "return": round(value, 2)}
        else:
            out[sid] = {"status": "lost", "return": 0.0}
    return out


def _empty():
    return {"bets": 0, "wins": 0, "losses": 0, "passes": 0, "voids": 0, "unpriced": 0,
            "returned": 0.0, "paired": 0, "paired_returned": 0.0, "baseline_returned": 0.0}


def _add(a, b):
    for k in a:
        a[k] += b.get(k, 0)


def _tally(settled, baseline):
    item = _empty()
    status = settled["status"]
    if status in ("won", "lost"):
        item["bets"] = 1
        item[{"won": "wins", "lost": "losses"}[status]] = 1
        item["returned"] = settled["return"]
        if baseline["status"] in ("won", "lost"):
            item.update(paired=1, paired_returned=settled["return"], baseline_returned=baseline["return"])
    else:
        item[{"pass": "passes", "void": "voids", "unpriced": "unpriced"}[status]] = 1
    return item


def _distance(yards):
    return "Unknown" if not yards else "Sprint (<1 mile)" if yards < 1760 else "Route (1+ mile)"


def _odds_band(odds):
    return "Pass" if odds is None else "<2/1" if odds < 2 else "2–4/1" if odds < 4 else "4–8/1" if odds <= 8 else ">8/1"


def day_summary(rows):
    totals = {sid: _empty() for sid in IDS}
    groups = {sid: defaultdict(_empty) for sid in IDS}
    for row in rows:
        choices_, settled = json.loads(row["choices"]), json.loads(row["settlement"])
        for sid in IDS:
            one = _tally(settled[sid], settled["favorite"])
            _add(totals[sid], one)
            for key in ("Track: " + row["track_id"], "Surface: " + (row["surface"] or "Unknown"),
                        "Distance: " + _distance(row["distance_yards"]),
                        "Odds: " + _odds_band(choices_[sid].get("odds"))):
                _add(groups[sid][key], one)
    return {"races": len(rows), "totals": totals, "groups": groups}


def _metrics(totals):
    stake = totals["bets"] * STAKE
    net = totals["returned"] - stake
    paired_stake = totals["paired"] * STAKE
    return {**totals, "staked": stake, "net": round(net, 2), "roi": net/stake if stake else None,
            "matched_delta": ((totals["paired_returned"]-totals["baseline_returned"])/paired_stake
                              if paired_stake else None)}


def _lower_bound(daily, paired, alpha):
    """One-sided, day-cluster t lower bound for ratios; approximate, not a guarantee."""
    x = [(v["paired"]*STAKE, v["paired_returned"]-v["baseline_returned"]) if paired else
         (v["bets"]*STAKE, v["returned"]-v["bets"]*STAKE) for v in daily]
    x = [(n,p) for n,p in x if n > 0]
    if len(x) < 2:
        return None
    denom = sum(n for n,_ in x)
    ratio = sum(p for _,p in x)/denom
    se = math.sqrt(len(x)/(len(x)-1)*sum((p-ratio*n)**2 for n,p in x))/denom
    if not se or not math.isfinite(se):
        return None
    return float(ratio - t.ppf(1-alpha, len(x)-1)*se)


def aggregate(days, start, now, oldest_pending=None):
    totals = {sid: _empty() for sid in IDS}
    groups = {sid: defaultdict(_empty) for sid in IDS}
    d0 = date.fromisoformat(start) if start else None
    today = parse_iso(now).astimezone(ZoneInfo("America/New_York")).date()
    # Evaluate only prespecified 60-calendar-day checkpoints, after seven days
    # for settlement. The alpha budget decreases geometrically across looks
    # and is split among the nine challengers. No daily significance fishing.
    mature = max(0, (today-d0).days-GRACE_DAYS) if d0 else 0
    look = mature // CHECKPOINT_DAYS
    cutoff = (d0+timedelta(days=look*CHECKPOINT_DAYS)).isoformat() if d0 and look else None
    next_check = (d0+timedelta(days=(look+1)*CHECKPOINT_DAYS+GRACE_DAYS)).isoformat() if d0 else None
    for _, day in days:
        for sid in IDS:
            _add(totals[sid], day["totals"][sid])
            for k,v in day["groups"][sid].items():
                _add(groups[sid][k], v)
    records = []
    for sid, label, rule in STRATEGIES:
        daily = [day["totals"][sid] for when, day in days if cutoff and when < cutoff]
        tested = _empty()
        for v in daily:
            _add(tested, v)
        test_days = sum(v["bets"] > 0 for v in daily)
        paired_days = sum(v["paired"] > 0 for v in daily)
        bound = delta_bound = None
        qualified = False
        if (sid != "favorite" and look and tested["bets"] >= MIN_BETS and tested["paired"] >= MIN_BETS and
                min(test_days, paired_days) >= MIN_DAYS and tested["unpriced"] == 0 and
                tested["paired"] >= .95 * tested["bets"] and
                not (oldest_pending and oldest_pending < cutoff)):
            alpha = .05/(9*2**min(look, 30))
            bound = _lower_bound(daily, False, alpha)
            delta_bound = _lower_bound(daily, True, alpha)
            qualified = bool(bound is not None and delta_bound is not None and bound > 0 and delta_bound > 0)
        records.append({"id":sid, "name":label, "rule":rule, **_metrics(totals[sid]),
            "days":sum(day["totals"][sid]["bets"] > 0 for _,day in days),
            "tested_bets":tested["bets"], "tested_days":test_days,
            "qualified":qualified, "roi_lower":bound, "delta_lower":delta_bound,
            "breakdowns":[{"group":k, **_metrics(v)} for k,v in sorted(groups[sid].items())]})
    records.sort(key=lambda r: (not r["qualified"], r["roi"] is None, -(r["roi"] or 0), IDS.index(r["id"])))
    return {"campaign":CAMPAIGN,"computed_at":now,"start":start,"settled_races":sum(d["races"] for _,d in days),
            "records":records,"leader":next((r["id"] for r in records if r["qualified"]),None),
            "minimum_bets":MIN_BETS, "minimum_days":MIN_DAYS, "checkpoint":cutoff,"next_checkpoint":next_check}


def refresh_summary(db, now):
    dirty = db.query("SELECT race_date FROM paper_strategy_dirty_days ORDER BY race_date LIMIT 15")
    deferred_dirty = dirty[14]["race_date"] if len(dirty) > 14 else None
    dirty = dirty[:14]
    previous = db.scalar("SELECT computed_at FROM stats_cache WHERE key=?", [CACHE_KEY])
    if not dirty and previous and previous[:10] == now[:10]:
        return
    for d in dirty:
        day = d["race_date"]
        rows = db.query("SELECT track_id,surface,distance_yards,choices,settlement FROM paper_strategy_races "
                        "WHERE race_date=? AND settled_at IS NOT NULL AND campaign=?", [day, CAMPAIGN])
        db.insert("paper_strategy_days", {"race_date":day,"summary":day_summary(rows)}, verb="INSERT OR REPLACE")
    days = [(d["race_date"],json.loads(d["summary"])) for d in db.query(
        "SELECT race_date,summary FROM paper_strategy_days ORDER BY race_date")]
    start = db.scalar("SELECT MIN(race_date) FROM paper_strategy_races")
    if not start:
        return  # no cache write until the first actual captured race
    pending = db.scalar("SELECT MIN(race_date) FROM paper_strategy_races WHERE settled_at IS NULL")
    pending = min((d for d in (pending, deferred_dirty) if d), default=None)
    summary = aggregate(days, start, now, pending)
    db.insert("stats_cache", {"key":CACHE_KEY,"computed_at":now,"json":summary}, verb="INSERT OR REPLACE")
    # Clear markers only after BOTH per-day and global summaries succeeded.
    for d in dirty:
        db.execute("DELETE FROM paper_strategy_dirty_days WHERE race_date=?", [d["race_date"]])
    log.info("Paper leaderboard refreshed: %d settled races; research candidate qualified: %s",
             summary["settled_races"], bool(summary["leader"]))


def settle(db, result_for):
    try:
        if not enabled(db):
            return 0
        now = now_iso()
        cutoff = to_iso(parse_iso(now)-timedelta(days=GRACE_DAYS))
        pending = db.query("SELECT p.race_id,p.choices,p.post_time,p.captured_at FROM paper_strategy_races p "
            "LEFT JOIN paper_strategy_retry retry ON retry.race_id=p.race_id "
            "WHERE p.settled_at IS NULL AND p.post_time<=? AND (p.post_time<? OR "
            "((retry.retry_after IS NULL OR retry.retry_after<=?) AND ("
            "EXISTS(SELECT 1 FROM results r WHERE r.race_id=p.race_id) "
            "OR EXISTS(SELECT 1 FROM races r WHERE r.race_id=p.race_id AND (r.is_cancelled=1 OR r.status='cancelled'))))) "
            "ORDER BY p.post_time LIMIT ?", [now,cutoff,now,SETTLE_LIMIT])
        done = 0
        for row in pending:
            if not quota.may(db, "stats"):
                break
            scored = settle_choices(row, result_for(row["race_id"]), row["post_time"] < cutoff)
            if scored is None:
                db.insert("paper_strategy_retry", {"race_id":row["race_id"],
                          "retry_after":to_iso(parse_iso(now)+timedelta(hours=2))}, verb="INSERT OR REPLACE")
                continue
            db.execute("UPDATE paper_strategy_races SET settled_at=?,settlement=? WHERE race_id=? AND settled_at IS NULL",
                       [now,json.dumps(scored),row["race_id"]])
            db.execute("DELETE FROM paper_strategy_retry WHERE race_id=?", [row["race_id"]])
            done += 1
        if quota.may(db, "stats"):
            refresh_summary(db, now)
        return done
    except D1BudgetExceeded:
        log.warning("Paper strategy settlement deferred: D1 reserve")
        return 0
