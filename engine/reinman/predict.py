"""Daily race analysis: produce and record Rein Man's predictions."""
from __future__ import annotations

import json
import logging
from collections import defaultdict
from datetime import timedelta

import numpy as np

from .config import POLICY
from . import model_arena, paper_strategies, news, news_events, pace as pace_simulation
from .db import D1BudgetExceeded, Database
from .features import build_history, data_coverage, featurize_race, projected_pace
from .models import Ensemble
from .probability import odds_array, DEFAULT_LAMBDAS, summarize
from .registry import champion
from .selections import fair_odds, runner_factors, select
from .util import now_iso, parse_iso, stable_hash, to_iso, us_date
from .wagers import multi_race_ticket, race_wagers, win_watch
from .wagertypes import LEGS

log = logging.getLogger("reinman.predict")


def _pool_amounts(pools: dict, progs: list[str]) -> dict | None:
    if any(program not in pools for program in progs):
        return None
    out = {}
    for key in ("win", "place", "show"):
        arr = np.array([pools[program].get(key) for program in progs], dtype=float)
        if np.all(np.isfinite(arr) & (arr >= 0)) and arr.sum() > 0:
            out[key] = arr
    return out or None


def _latest_pools(db: Database, race_id: str, progs: list[str], since: str, before: str) -> dict | None:
    rows = db.query("""
        SELECT program_number, win_pool, place_pool, show_pool, captured_at FROM odds_snapshots
        WHERE race_id=? AND captured_at=(
            SELECT MAX(captured_at) FROM odds_snapshots WHERE race_id=? AND captured_at BETWEEN ? AND ?
        )
    """, [race_id, race_id, since, before])
    pools = {row["program_number"]: {key: row[f"{key}_pool"] for key in ("win", "place", "show")} for row in rows}
    return _pool_amounts(pools, progs)


def analyze_race(db: Database, h, model_version: str, model, artifact: dict, race: dict,
                 runners: list[dict], fresh: dict | None = None, *, arena: bool = False) -> dict | None:
    """``fresh`` is this run's tote read ({race_id: {"read_at", "odds", "pools"}}, from
    ``ingest.store_card``). Live odds count only when read within 5 minutes; the read is
    used whole even where a small move was not stored."""
    live = [r for r in runners if not r["scratched"]]
    if len(live) < 2:
        return None
    now = now_iso()
    since = to_iso(parse_iso(now) - timedelta(minutes=5))
    read = (fresh or {}).get(race["race_id"])
    read_at = (read or {}).get("read_at")
    post = race.get("post_time") or now
    if not read_at or not (since <= read_at <= now and read_at < post):
        read = None
    # Stored runner rows can contain old, imported or final prices. Only a
    # timestamped observation from this ingestion cycle is eligible for wagers.
    live = [dict(r, live_odds=(read or {}).get("odds", {}).get(r["program_number"])) for r in live]
    X, evidence = featurize_race(h, race, runners)
    progs = [r["program_number"] for r in live]
    names = [r["horse_name"] for r in live]
    live_odds = odds_array(live, "live_odds")
    ml = odds_array(live, "ml_odds")
    odds = np.where(np.isfinite(live_odds), live_odds, ml)
    odds_src = ["live" if np.isfinite(live_odds[i]) else "morning_line" if np.isfinite(ml[i]) else None
                for i in range(len(live))]
    market = live_odds if np.all(np.isfinite(live_odds)) else ml if np.all(np.isfinite(ml)) else None
    p, comps = model.predict(X, market)
    lambdas = tuple(artifact.get("lambdas") or DEFAULT_LAMBDAS)
    summ = summarize(p, race["race_id"], lambdas)
    contrib = model.logit.contributions(X) if isinstance(model, Ensemble) and model.logit else None
    factors = [runner_factors(i, contrib, evidence[i], X) for i in range(len(live))]
    headlines = getattr(h, "news", [])
    relevant_news = []
    for i, runner in enumerate(live):
        matched = news.relevant(headlines, runner, evidence[i].get("pedigree", {}))
        relevant_news.append([(item["title"], item["url"]) for item in matched])
        for item in matched:
            factors[i].append(f"• related headline ({item['source']}, {us_date(item['published_at'])}): {item['title']} — {item['url']}")
    coverage = data_coverage(X)
    confidence_groups = ("morning_line", "horse_history", "jockey_trainer", "pedigree", "speed_figures")
    completeness = sum(coverage[group] for group in confidence_groups) / (len(confidence_groups) * len(live))
    offered = None
    if race.get("pools"):
        try:
            offered = {x["wager_type"] for x in json.loads(race["pools"])} | {"WIN", "PLACE", "SHOW"}
        except (ValueError, TypeError, KeyError):
            offered = None
    pools = _pool_amounts((read or {}).get("pools", {}), progs)
    if pools is None and market is live_odds:
        pools = _latest_pools(db, race["race_id"], progs, since, read_at)
    wagers = race_wagers(p, progs, odds, odds_src, pools, race["track_id"], race["race_id"], offered,
                         POLICY, lambdas)
    watch = win_watch(p, progs, odds, odds_src, POLICY)
    for w in watch:
        w["horse_name"] = names[progs.index(w["selection"])]
    odds_as_of = (read or {}).get("read_at") or db.scalar(
        "SELECT MAX(captured_at) FROM odds_snapshots WHERE race_id=? AND live_odds IS NOT NULL "
        "AND captured_at<=? AND captured_at<?", [race["race_id"], now, post])
    sel = select(race["race_id"], progs, names, p, comps, odds, odds_src, factors, wagers, completeness,
                 artifact.get("kind", "?"), watch=watch)
    events = news_events.for_race(db, race["race_id"], runners, now)
    if events:
        sel["take"] = sel["take"] + " " + news_events.summary(events)
    q = None
    if market is not None:
        q = 1 / (market + 1)
        q = q / q.sum()
    unc = None
    if "logit" in comps and "gbm" in comps:
        unc = np.abs(comps["logit"] - comps["gbm"]) / 2
    elif "fundamental" in comps and "market" in comps:
        unc = np.abs(comps["fundamental"] - comps["market"]) / 2
    rank = {i: r + 1 for r, i in enumerate(np.argsort(-p))}
    runner_rows = []
    for i in range(len(live)):
        runner_rows.append({
            "program_number": progs[i], "horse_name": names[i], "rank": rank[i],
            "win_prob": float(p[i]), "place_prob": float(summ["place"][i]), "show_prob": float(summ["show"][i]),
            "exp_finish": float(summ["exp_finish"][i]), "fair_odds": fair_odds(float(p[i])),
            "odds_used": float(odds[i]) if np.isfinite(odds[i]) else None, "odds_source": odds_src[i],
            "market_prob": float(q[i]) if q is not None else None,
            "ev_win": float(p[i] * (odds[i] + 1) - 1) if np.isfinite(odds[i]) else None,
            "uncertainty": float(unc[i]) if unc is not None else None, "factors": factors[i]})
    components = {
        name: {program: float(probability) for program, probability in zip(progs, probs)}
        for name, probs in comps.items() if name in ("logit", "gbm", "fundamental")
    }
    unavailable = [group for group, count in coverage.items() if not count]
    pace = projected_pace(X)
    early_calls = [e.get("early_calls", []) for e in evidence]
    # Everything the analysis rests on except the tote's minute-to-minute numbers: the
    # card, the people, the news, the profiles. Odds-driven change is judged on the
    # output instead (``material_change``), so a tick in the pools does not store a copy.
    inputs_hash = stable_hash({"m": model_version, "progs": progs, "odds_sources": odds_src,
                               "card": [(r["horse_id"], r["horse_name"], r.get("post_position"),
                                         r.get("jockey_id"), r.get("trainer_id"),
                                         r.get("weight"), r.get("equipment"), r.get("medication"))
                                        for r in live],
                               "cond": race.get("track_condition"), "surface": race.get("surface"),
                               "distance": race.get("distance_yards"), "post": race.get("post_time"),
                               "news": relevant_news,
                               **({"early_calls": early_calls, "pace_version": pace_simulation.SCENARIO_VERSION}
                                  if sum(bool(calls) for calls in early_calls) >= max(3, (len(live) + 1) // 2) else {}),
                               "horse_profiles": [e.get("horse_profile") for e in evidence],
                               "events": [(e["program_number"], e["kind"], e["url"], e["confirmed"]) for e in events]})
    return {"race": race, "selection": sel, "runners": runner_rows, "wagers": wagers, "p": p, "q": q,
            "progs": progs, "pace": pace, "inputs_hash": inputs_hash,
            **({"market": market, "features": X, "ml": ml} if arena else {}),
            "early_calls": early_calls, "lambdas": lambdas,
            "data_notes": {"unavailable": unavailable, "coverage": {"runners": len(live), "factors": coverage},
                           "odds_basis": "live" if market is live_odds else
                           "morning_line" if market is not None else "none",
                           "odds_as_of": odds_as_of, "watch": watch,
                           **({"model_components": components} if components else {}),
                           "post_positions": {r["program_number"]: r["post_position"] for r in live
                                              if r.get("post_position") is not None},
                           "news_events": news_events.as_notes(events)}}


PROB_STEP = 0.01      # a win probability moving by 1 point or more is a new view of the race
NEAR_POST = 16        # minutes: inside this, the stored view is kept no older than STALE_MIN
STALE_MIN = 10
SELECTION_KEYS = ("top1", "top2", "top3", "most_likely", "value_pick", "dark_horse", "decision", "confidence")


COMPLETE_PREDICTION = """
    EXISTS (SELECT 1 FROM prediction_runners top
            WHERE top.prediction_id=p.prediction_id AND top.program_number=p.top1)
    AND (p.top2 IS NULL OR EXISTS (SELECT 1 FROM prediction_runners second
        WHERE second.prediction_id=p.prediction_id AND second.program_number=p.top2))
    AND (p.top3 IS NULL OR EXISTS (SELECT 1 FROM prediction_runners third
        WHERE third.prediction_id=p.prediction_id AND third.program_number=p.top3))
    AND (SELECT COUNT(*) = COALESCE(
          CASE WHEN json_valid(p.data_notes) THEN json_extract(p.data_notes,'$.coverage.runners') END, COUNT(*))
         FROM prediction_runners pr WHERE pr.prediction_id=p.prediction_id)
    AND (SELECT COUNT(*) = COALESCE(
          CASE WHEN json_valid(p.data_notes) THEN json_extract(p.data_notes,'$.expected_wagers') END, COUNT(*))
         FROM wagers w WHERE w.prediction_id=p.prediction_id)
"""


def last_snapshots(db: Database, race_ids: list[str]) -> dict[str, dict]:
    """The latest stored snapshot of each race, with its probabilities and wagers."""
    out: dict[str, dict] = {}
    for i in range(0, len(race_ids), 90):
        chunk = race_ids[i:i + 90]
        marks = ",".join("?" for _ in chunk)
        rows = db.query(f"SELECT p.* FROM predictions p JOIN (SELECT p.race_id, MAX(p.prediction_id) AS id FROM predictions p "
                        f"WHERE p.race_id IN ({marks}) AND {COMPLETE_PREDICTION} GROUP BY p.race_id) m ON p.prediction_id=m.id", chunk)
        for r in rows:
            out[r["race_id"]] = {"row": r, "probs": {}, "wagers": set()}
        ids = [r["prediction_id"] for r in rows]
        if not ids:
            continue
        marks = ",".join("?" for _ in ids)
        by_id = {r["prediction_id"]: r["race_id"] for r in rows}
        for r in db.query(f"SELECT prediction_id, program_number, win_prob FROM prediction_runners "
                          f"WHERE prediction_id IN ({marks})", ids):
            out[by_id[r["prediction_id"]]]["probs"][r["program_number"]] = r["win_prob"]
        for r in db.query(f"SELECT prediction_id, wager_type, selection FROM wagers WHERE prediction_id IN ({marks})", ids):
            out[by_id[r["prediction_id"]]]["wagers"].add((r["wager_type"], r["selection"]))
    return out


def material_change(a: dict, last: dict | None, now: str | None = None, prob_step: float = PROB_STEP) -> str | None:
    """Why this analysis is worth storing as a new snapshot, or None when it says what the
    stored one already says. Every analysis is still computed fresh; this only avoids
    writing identical opinions again."""
    if not last:
        return "first"
    row = last["row"]
    if row.get("inputs_hash") != a["inputs_hash"]:
        return "inputs"
    s = a["selection"]
    if any((s.get(k) or None) != (row.get(k) or None) for k in SELECTION_KEYS):
        return "selection"
    if {(w["wager_type"], w["selection"]) for w in a["wagers"]} != last["wagers"]:
        return "wagers"
    notes = row.get("data_notes")
    try:
        notes = json.loads(notes) if isinstance(notes, str) else (notes or {})
    except ValueError:
        notes = {}
    if notes.get("odds_basis") != a["data_notes"].get("odds_basis"):
        return "odds_basis"
    if (notes.get("coverage") != a["data_notes"].get("coverage")
            or set(notes.get("unavailable") or ()) != set(a["data_notes"].get("unavailable") or ())):
        return "data_availability"
    if {w["selection"] for w in notes.get("watch") or []} != {w["selection"] for w in a["data_notes"].get("watch") or []}:
        return "watch"
    probs = {r["program_number"]: r["win_prob"] for r in a["runners"]}
    if set(probs) != set(last["probs"]) or any(abs(probs[k] - (last["probs"][k] or 0)) >= prob_step for k in probs):
        return "probabilities"
    now = now or now_iso()
    post = a["race"].get("post_time")
    if post and row.get("created_at") and a["data_notes"].get("odds_basis") == "live":
        to_post = (parse_iso(post) - parse_iso(now)).total_seconds() / 60
        age = (parse_iso(now) - parse_iso(row["created_at"])).total_seconds() / 60
        if 0 < to_post <= NEAR_POST and age >= STALE_MIN:
            return "pre_post_refresh"
    return None


def record(db: Database, model_version: str, a: dict, reason: str, last: dict | None = None,
           checked: bool = False, prob_step: float = PROB_STEP) -> int | None:
    """Append a prediction snapshot when it says something new (``material_change``)."""
    race = a["race"]
    if not checked:
        last = last_snapshots(db, [race["race_id"]]).get(race["race_id"])
    if material_change(a, last, prob_step=prob_step) is None:
        return None
    s = a["selection"]
    pace = a["pace"]
    if pace and "early_calls" in a:
        simulation = pace_simulation.scenarios(a["p"], a["progs"], a["early_calls"], race["race_id"], a["lambdas"])
        if simulation:
            pace = {**pace, "simulation": simulation}
    try:
        pid = db.insert("predictions", {
            "race_id": race["race_id"], "model_version": model_version, "reason": reason,
            "top1": s["top1"], "top2": s["top2"], "top3": s["top3"], "most_likely": s["most_likely"],
            "value_pick": s["value_pick"], "dark_horse": s["dark_horse"], "confidence": s["confidence"],
            "confidence_score": s["confidence_score"], "decision": s["decision"],
            "pace": pace, "take": s["take"], "inputs_hash": a["inputs_hash"],
            "data_notes": {**a["data_notes"], "expected_wagers": len(a["wagers"])}})
    except Exception as e:  # noqa: BLE001 — post time passed between analysis and insert
        log.warning("prediction for %s rejected: %s", race["race_id"], e)
        return None
    if pid is None:
        pid = db.scalar("SELECT MAX(prediction_id) FROM predictions WHERE race_id=?", [race["race_id"]])
    db.insert_many("prediction_runners", [dict(prediction_id=pid, **r) for r in a["runners"]])
    db.insert_many("wagers", [{
        "prediction_id": pid, "race_id": w.get("legs", [race["race_id"]])[-1],
        "legs": w.get("legs", [race["race_id"]]), "wager_type": w["wager_type"], "structure": w["structure"],
        "selection": w["selection"], "combos": w["combos"], "base_amount": w["base_amount"], "cost": w["cost"],
        "est_prob": w["est_prob"], "est_return": w.get("est_return"), "ev": w.get("ev"),
        "rationale": w.get("rationale")} for w in a["wagers"]])
    return pid


def _pool_legs(race: dict, races_by_num: dict[int, dict]) -> list[tuple[str, list[dict]]]:
    out = []
    if not race.get("pools"):
        return out
    try:
        pools = json.loads(race["pools"])
    except ValueError:
        return out
    for pl in pools:
        wt = pl.get("wager_type")
        if wt not in LEGS:
            continue
        rl = str(pl.get("race_list") or "")
        nums = [int(x) for x in rl.replace(",", "-").replace("/", "-").split("-") if x.strip().isdigit()]
        if not nums:
            nums = list(range(race["race_number"], race["race_number"] + LEGS[wt]))
        if len(nums) != LEGS[wt] or nums[0] != race["race_number"]:
            continue
        legs = [races_by_num.get(n) for n in nums]
        if all(legs):
            out.append((wt, legs))
    return out


def predict_date(db: Database, race_date: str, changed: dict[str, list[str]] | None = None,
                 only_changed: bool = False, fresh: dict | None = None, scope: dict | None = None,
                 *, history_cache: dict | None = None, use_monitor_cache: bool = False) -> dict:
    """Analyze every upcoming race on ``race_date``; record new snapshots."""
    now = now_iso()
    races = db.query("SELECT * FROM races WHERE race_date=? AND is_cancelled=0 AND status='scheduled' "
                     "AND post_time IS NOT NULL AND post_time > ? ORDER BY track_id, race_number", [race_date, now])
    if not races:
        return {"model_version": None, "races_analyzed": 0, "snapshots_written": 0,
                "unchanged_not_stored": 0, "held_for_quota": 0}
    version, model, row = champion(db)
    artifact = json.loads(row["artifact"])
    if history_cache is None:
        h = build_history(db, race_date, use_monitor_cache=use_monitor_cache)
    else:
        h = build_history(db, race_date, previous=history_cache.get("previous"))
        history_cache["previous"] = (race_date, h)
    h.news = news.recent(db, now)
    runners = defaultdict(list)
    for r in db.query("SELECT ru.* FROM runners ru JOIN races ra ON ra.race_id=ru.race_id WHERE ra.race_date=? "
                      "AND ra.is_cancelled=0 AND ra.status='scheduled' AND ra.post_time > ? "
                      "ORDER BY ru.post_position, ru.program_number", [race_date, now]):
        runners[r["race_id"]].append(r)
    arena_ids, arena_models = set(), []
    try:
        if model_arena.enabled(db):
            arena_ids = model_arena.eligible(db, race_date, now)
            if arena_ids:
                arena_models = model_arena.challengers(db, version)
    except D1BudgetExceeded:
        log.warning("Arena capture deferred: D1 reserve")
    paper_ids = set()
    try:
        paper_ids = paper_strategies.eligible(db, races, fresh or {}, now)
    except D1BudgetExceeded:
        log.warning("Paper capture deferred: D1 reserve")
    analyses: dict[str, dict] = {}
    for race in races:
        if only_changed and changed is not None and race["race_id"] not in changed:
            continue
        a = analyze_race(db, h, version, model, artifact, race, runners[race["race_id"]], fresh,
                         arena=bool((arena_models and race["race_id"] in arena_ids) or race["race_id"] in paper_ids))
        if a:
            analyses[race["race_id"]] = a
    # multi-race tickets: attach to the first leg's snapshot
    by_track = defaultdict(dict)
    for race in races:
        by_track[race["track_id"]][race["race_number"]] = race
    for race in races:
        a = analyses.get(race["race_id"])
        if not a:
            continue
        for wt, legs in _pool_legs(race, by_track[race["track_id"]]):
            leg_data = []
            for lr in legs:
                la = analyses.get(lr["race_id"]) or analyze_race(db, h, version, model, artifact, lr,
                                                                  runners[lr["race_id"]], fresh)
                if not la:
                    break
                if la["data_notes"]["odds_basis"] != "live":
                    break  # multi-race payouts are only estimated from live tote odds
                leg_data.append({"race_id": lr["race_id"], "progs": la["progs"], "p": la["p"], "q": la["q"]})
            if len(leg_data) == len(legs):
                t = multi_race_ticket(leg_data, wt, race["track_id"], POLICY)
                if t:
                    a["wagers"].append(t)
                    a["selection"]["decision"] = "play"
    # ``scope`` (quota.predict_scope) narrows what is stored when the day's write budget
    # is tight: a race never left without a snapshot, and races near post always stored.
    scope = scope or {}
    within, step = scope.get("within_min"), scope.get("prob_step", PROB_STEP)
    written, held = 0, 0
    stored = last_snapshots(db, list(analyses))
    for rid, a in analyses.items():
        last = stored.get(rid)
        if within is not None and last is not None:
            to_post = (parse_iso(a["race"]["post_time"]) - parse_iso(now)).total_seconds() / 60
            if to_post > within:
                held += 1
                continue
        reasons = (changed or {}).get(rid) or ["refresh"]
        if record(db, version, a, ",".join(reasons), last, checked=True, prob_step=step) is not None:
            written += 1
    arena_rows = []
    for rid in arena_ids.intersection(analyses):
        if arena_models:
            row = model_arena.snapshot(analyses[rid], version, arena_models)
            if row:
                arena_rows.append(row)
    try:
        model_arena.record(db, arena_rows)
    except D1BudgetExceeded:
        log.warning("Arena capture deferred: D1 reserve")
    paper_rows = [r for rid in sorted(paper_ids.intersection(analyses))
                  if (r := paper_strategies.snapshot(analyses[rid], version)) is not None]
    try:
        paper_written = paper_strategies.record(db, paper_rows)
        if paper_written:
            log.info("Paper strategy races captured: %d (ten paper decisions each; no real wagers)", paper_written)
    except D1BudgetExceeded:
        log.warning("Paper capture deferred: D1 reserve")
    return {"model_version": version, "races_analyzed": len(analyses), "snapshots_written": written,
            "unchanged_not_stored": len(analyses) - written - held, "held_for_quota": held}


def lock_due(db: Database, recent_hours: int | None = None) -> int:
    """Lock complete pre-post snapshots; daily runs also recover older missed locks."""
    now = now_iso()
    sql = ("SELECT r.race_id, (SELECT p.prediction_id FROM predictions p "
           "WHERE p.race_id=r.race_id AND p.created_at < r.post_time "
           f"AND {COMPLETE_PREDICTION} ORDER BY p.created_at DESC, p.prediction_id DESC LIMIT 1) AS prediction_id "
           "FROM races r LEFT JOIN locks l ON l.race_id=r.race_id "
           "WHERE l.race_id IS NULL AND r.post_time IS NOT NULL AND r.post_time <= ?")
    params = [now]
    if recent_hours is not None:
        sql += " AND r.post_time >= strftime('%Y-%m-%dT%H:%M:%fZ', ?, ?)"
        params.extend([now, f"-{recent_hours} hours"])
    due = db.query(sql, params)
    return db.insert_many("locks", (r for r in due if r["prediction_id"] is not None),
                          verb="INSERT OR IGNORE")
