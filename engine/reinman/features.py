"""Point-in-time feature construction.

All features for a race on date D are computed from information recorded *before*
D (prior results) plus what is known pre-race on D (entries, morning line, scratches,
conditions). Training and live prediction share this exact code path, which is the
main guard against leakage: ``HistoryBuilder`` is advanced one race-date at a time
and results for date D are only added after every race on D has been featurized.

Optional rich data (past-performance lines with speed/pace figures, call positions,
trouble notes, workouts) is used when a source provides it in ``runners.extra``;
otherwise those features are missing (NaN) and the factor is reported as unavailable.
"""
from __future__ import annotations

import bisect
import json
import math
from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np

from .db import Database
from . import figures as rm_figures, historical, horse_profiles, medication
from .ingest import canonical_people, result_name_key, unambiguous_programs
from .probability import odds_array
from .util import days_between, norm_name, parse_odds
from .sources.tracks import track_info
from .sources import formfav

OFF_TRACK = ("SLOPPY", "MUDDY", "SLOP", "MUD", "WET", "SEALED", "HEAVY", "YIELDING", "SOFT")
NAN = float("nan")

FEATURES = [
    # market (track handicapper's morning line — known before betting opens)
    "ml_logp", "has_ml",
    # horse form
    "h_starts_log", "h_win_rate", "h_itm_rate", "h_last_won", "h_last_itm", "h_last3_itm",
    "h_days_log", "h_layoff", "h_no_history", "h_surface_itm", "h_surface_starts_log",
    "h_dist_itm", "h_track_itm", "h_offtrack_itm", "h_first_surface",
    "class_change", "claim_change", "weight", "weight_change", "equip_change", "first_lasix",
    # connections
    "j_win", "j_win_30d", "j_track_win", "j_surface_win", "j_change_delta",
    "t_win", "t_win_30d", "t_track_win", "t_layoff_win", "t_debut_win", "jt_win",
    # pedigree
    "sire_surface_win", "sire_dist_win", "sire_offtrack_win",
    # post / bias
    "post_rel", "post_bias",
    # race context (constant within a race; useful to the tree model in interactions)
    "field_size", "off_track", "is_turf", "is_route",
    # rich past-performance data (NaN when the source does not provide it)
    "pp_last_speed", "pp_best_speed3", "pp_avg_speed3", "pp_speed_trend", "pp_early_pos",
    "pp_pace_adv", "pp_last_trouble", "pp_beaten_last", "pp_works_30d", "pp_best_work_pct",
    # Expanded chronological intelligence; append only for legacy artifacts.
    "dam_surface_win", "damsire_surface_win", "damsire_dist_win", "damsire_offtrack_win",
    "trainer_change", "trainer_starts_30d_log", "jockey_starts_30d_log",
    "travel_miles_log", "track_switch", "pp_days_since_work", "pp_works_14d",
    "beyer_latest", "beyer_best3", "beyer_trend", "trainer_snapshot_win", "jockey_snapshot_win",
    "archive_horse_wins_log", "archive_trainer_wins_log", "archive_jockey_wins_log", "archive_sire_surface_wins_log",
    *horse_profiles.FEATURES,
    # news_events: barn or health news about the runner seen before post (0/1)
    "news_caution",
    # Rein Man's own speed and pace figures from result charts (figures.py)
    *rm_figures.FEATURES,
    *formfav.FEATURES,
]
RACE_CONSTANT = {"field_size", "off_track", "is_turf", "is_route"}
RICH = {f for f in FEATURES if f.startswith("pp_")}

# Empirical-Bayes pseudo-counts for shrinking rates toward the prior.
K_HORSE, K_PERSON, K_COMBO, K_SIRE, K_POST = 6.0, 25.0, 15.0, 40.0, 60.0


def _shrunk(w: float, n: float, prior: float, k: float) -> float:
    return (w + k * prior) / (n + k)


def _is_route(yards: int | None) -> bool:
    return bool(yards and yards >= 1760)


def _dist_band(yards: int | None) -> int:
    return int(round((yards or 0) / 220))


def _off(cond: str | None) -> bool:
    return bool(cond) and any(w in cond.upper() for w in OFF_TRACK)


@dataclass
class Start:
    date: str
    track: str
    surface: str | None
    yards: int | None
    off: bool
    field_size: int
    won: bool
    itm: bool
    purse: int | None
    claim: int | None
    weight: float | None
    equipment: str | None
    medication: str | None
    jockey: str | None
    trainer: str | None
    days_off: int | None  # layoff before this start
    finish: int | None = None
    condition: str | None = None


class Counter2:
    """Dated win/start counter supporting all-time and trailing-window rates."""

    def __init__(self):
        self.dates: list[str] = []
        self.wins: list[int] = []
        self.cum_w = 0
        self.cum_wins: list[int] = []

    def add(self, date: str, won: bool):
        self.dates.append(date)
        self.cum_w += int(won)
        self.cum_wins.append(self.cum_w)

    def window(self, date_from: str | None, date_to: str) -> tuple[int, int]:
        """(wins, starts) for date_from <= date < date_to."""
        j = bisect.bisect_left(self.dates, date_to)
        i = bisect.bisect_left(self.dates, date_from) if date_from else 0
        if j <= i:
            return 0, 0
        w = self.cum_wins[j - 1] - (self.cum_wins[i - 1] if i > 0 else 0)
        return w, j - i


@dataclass
class HistoryBuilder:
    starts: dict = field(default_factory=lambda: defaultdict(list))         # horse -> [Start]
    cnt: dict = field(default_factory=lambda: defaultdict(Counter2))        # key -> Counter2
    asof: str = "9999-12-31"   # rates only use races strictly before this date
    chart: dict = field(default_factory=dict)  # horse name key -> result-chart lines (charts.py)
    programs: dict = field(default_factory=lambda: defaultdict(list))
    workouts: dict = field(default_factory=lambda: defaultdict(list))
    pedigrees: dict = field(default_factory=dict)
    news: list = field(default_factory=list)
    winner_archive: historical.WinnerHistory = field(default_factory=historical.WinnerHistory)
    news_caution: dict = field(default_factory=dict)  # (race_id, program) -> [first_seen_at]

    def rate(self, key, prior: float, k: float, since: str | None = None) -> float:
        c = self.cnt.get(key)
        if c is None:
            return prior
        w, n = c.window(since, self.asof)
        return _shrunk(w, n, prior, k)

    def base_rate(self) -> float:
        w, n = self.cnt[("__all__",)].window(None, self.asof)
        return w / n if n >= 100 else 0.12

    def add_programs(self, race: dict, runners: list[dict]) -> None:
        for runner in runners:
            horse = runner["horse_id"]
            extra = _parse_extra(runner)
            pedigree = self.pedigrees.setdefault(horse, {})
            for key in ("sire", "dam", "dam_sire"):
                if runner.get(key):
                    pedigree[key] = runner[key]
            for work in extra.get("workouts") or []:
                if str(work.get("date", "")) < race["race_date"]:
                    self.workouts[horse].append(work)
            for line in extra.get("past_performances") or []:
                if str(line.get("date", "")) < race["race_date"]:
                    self.programs[runner["horse_id"]].append(line)

    def add_race(self, race: dict, runners: list[dict], finish: dict[str, int]) -> None:
        """Add an official race. ``finish`` maps program_number -> official position."""
        live = [r for r in runners if not r["scratched"]]
        fs = len(live)
        if fs < 2:
            return
        d, trk, surf, yards = race["race_date"], race["track_id"], race.get("surface"), race.get("distance_yards")
        off = _off(race.get("track_condition"))
        route = _is_route(yards)
        for r in live:
            pos = finish.get(r["program_number"])
            if pos is None:
                continue
            won, itm = pos == 1, pos <= 3
            r = canonical_people(r)
            prev = self.starts[r["horse_id"]][-1] if self.starts[r["horse_id"]] else None
            self.starts[r["horse_id"]].append(Start(
                d, trk, surf, yards, off, fs, won, itm, race.get("purse"), r.get("claiming") or race.get("max_claim"),
                r.get("weight"), r.get("equipment"), r.get("medication"), r.get("jockey_id"), r.get("trainer_id"),
                days_between(prev.date, d) if prev else None, pos, race.get("track_condition")))
            self.cnt[("__all__",)].add(d, won)
            j, t = r.get("jockey_id"), r.get("trainer_id")
            keys = []
            if j:
                keys += [("j", j), ("j_trk", j, trk), ("j_srf", j, surf)]
            if t:
                keys += [("t", t), ("t_trk", t, trk)]
                if prev is None:
                    keys.append(("t_debut", t))
                elif prev and days_between(prev.date, d) > 60:
                    keys.append(("t_layoff", t))
            if j and t:
                keys.append(("jt", j, t))
            pedigree = {**self.pedigrees.get(r["horse_id"], {}),
                        **{k: r[k] for k in ("sire", "dam", "dam_sire") if r.get(k)}}
            for family, value in pedigree.items():
                name = norm_name(value)
                if name:
                    keys += [(family + "_surface", name, surf), (family + "_route", name, route)]
                    if off:
                        keys.append((family + "_off", name))
            pg = _post_group(r.get("post_position"), fs)
            if pg is not None:
                keys.append(("post", trk, surf, route, pg))
                dl, cl = self._post_expect[(trk, surf, route, pg)]
                dl.append(d)
                cl.append((cl[-1] if cl else 0.0) + 1.0 / fs)
            for k in keys:
                self.cnt[k].add(d, won)

    def __post_init__(self):
        self._post_expect = defaultdict(lambda: ([], []))

    def post_expected(self, key) -> float:
        if key not in self._post_expect:
            return 0.0
        dl, cl = self._post_expect[key]
        j = bisect.bisect_left(dl, self.asof)
        return cl[j - 1] if j else 0.0


def track_distance_miles(origin: str, destination: str) -> float | None:
    """Great-circle distance between recorded race venues, not actual shipping mileage."""
    a, b = track_info(origin), track_info(destination)
    if any(t.get(k) is None for t in (a, b) for k in ("lat", "lon")):
        return None
    lat1, lat2 = map(math.radians, (a["lat"], b["lat"]))
    delta_lat = lat2 - lat1
    delta_lon = math.radians(b["lon"] - a["lon"])
    h = math.sin(delta_lat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(delta_lon / 2) ** 2
    return 3958.8 * 2 * math.asin(min(1.0, math.sqrt(h)))


def _post_group(pp: int | None, fs: int) -> int | None:
    if not pp:
        return None
    rel = (pp - 1) / max(fs - 1, 1)
    return 0 if pp == 1 else 1 if rel < 0.34 else 2 if rel < 0.67 else 3


def _sub_days(date: str, days: int) -> str:
    from datetime import date as _d, timedelta
    return (_d.fromisoformat(date) - timedelta(days=days)).isoformat()


def _parse_extra(r: dict) -> dict:
    e = r.get("extra")
    if not e:
        return {}
    if isinstance(e, str):
        try:
            return json.loads(e)
        except ValueError:
            return {}
    return e


def _with_chart_lines(program_lines: list[dict], chart_lines: list[dict]) -> list[dict]:
    """Program past performances plus result-chart lines for the same horse. A race in
    both keeps the program line (it has the speed figure) and gains the chart's lengths."""
    by_key = {(p.get("date"), p.get("track")): dict(p) for p in program_lines}
    for c in chart_lines:
        key = (c.get("date"), c.get("track"))
        if key in by_key:
            for k in ("beaten_lengths", "call_lengths", "final_time", "surface", "field_size", "distance_yards",
                      "finish", "condition", "fractions", "rm_speed", "rm_early", "rm_late"):
                if by_key[key].get(k) is None and c.get(k) is not None:
                    by_key[key][k] = c[k]
        else:
            by_key[key] = c
    return list(by_key.values())


def featurize_race(h: HistoryBuilder, race: dict, runners: list[dict]) -> tuple[np.ndarray, list[dict]]:
    """Return (X [n_live x F], evidence) for the non-scratched runners, in input order."""
    live = [r for r in runners if not r["scratched"]]
    n = len(live)
    d, trk, surf, yards = race["race_date"], race["track_id"], race.get("surface"), race.get("distance_yards")
    off, route = _off(race.get("track_condition")), _is_route(yards)
    d30, d365 = _sub_days(d, 30), _sub_days(d, 365)
    h.asof = d
    base = h.base_rate()
    ml = odds_array(live, "ml_odds")
    mlp = 1.0 / (ml + 1.0)
    has_ml = ~np.isnan(mlp)
    if has_ml.any():
        mlp = np.where(has_ml, mlp, np.nanmin(mlp) if has_ml.any() else 1.0 / n)
        mlp = mlp / mlp.sum()
    else:
        mlp = np.full(n, 1.0 / n)

    rows, evidence = [], []
    early_positions = []
    for i, r in enumerate(live):
        r = canonical_people(r)
        f = dict.fromkeys(FEATURES, NAN)
        ev: dict = {}
        f["ml_logp"] = math.log(mlp[i])
        f["has_ml"] = float(has_ml[i])
        starts = [s for s in h.starts.get(r["horse_id"], []) if s.date < d]
        ns = len(starts)
        f["h_starts_log"] = math.log1p(ns)
        f["h_no_history"] = float(ns == 0)
        if ns:
            last = starts[-1]
            wins = sum(s.won for s in starts)
            itm = sum(s.itm for s in starts)
            f["h_win_rate"] = _shrunk(wins, ns, base, K_HORSE)
            f["h_itm_rate"] = _shrunk(itm, ns, min(3 * base, 0.6), K_HORSE)
            f["h_last_won"], f["h_last_itm"] = float(last.won), float(last.itm)
            f["h_last3_itm"] = float(np.mean([s.itm for s in starts[-3:]]))
            days = days_between(last.date, d)
            f["h_days_log"], f["h_layoff"] = math.log1p(days), float(days > 60)
            srf = [s for s in starts if s.surface == surf]
            f["h_surface_itm"] = _shrunk(sum(s.itm for s in srf), len(srf), f["h_itm_rate"], 3)
            f["h_surface_starts_log"] = math.log1p(len(srf))
            f["h_first_surface"] = float(len(srf) == 0 and surf is not None)
            dst = [s for s in starts if abs(_dist_band(s.yards) - _dist_band(yards)) <= 1]
            f["h_dist_itm"] = _shrunk(sum(s.itm for s in dst), len(dst), f["h_itm_rate"], 3)
            tk = [s for s in starts if s.track == trk]
            f["h_track_itm"] = _shrunk(sum(s.itm for s in tk), len(tk), f["h_itm_rate"], 3)
            if off:
                ot = [s for s in starts if s.off]
                f["h_offtrack_itm"] = _shrunk(sum(s.itm for s in ot), len(ot), f["h_itm_rate"], 3)
            today_lvl = r.get("claiming") or race.get("max_claim") or race.get("purse")
            last_lvl = last.claim or last.purse
            if today_lvl and last_lvl:
                f["class_change"] = math.log(today_lvl / last_lvl)
            if race.get("purse") and last.purse:
                f["class_change"] = math.log(race["purse"] / last.purse)
            if (r.get("claiming") or race.get("max_claim")) and last.claim:
                f["claim_change"] = math.log((r.get("claiming") or race.get("max_claim")) / last.claim)
            if r.get("weight") and last.weight:
                f["weight_change"] = r["weight"] - last.weight
            f["equip_change"] = float((r.get("equipment") or "") != (last.equipment or ""))
            lasix = medication.first_lasix(r.get("medication"), last.medication)
            if lasix is not None:
                f["first_lasix"] = lasix
            if last.jockey and r.get("jockey_id") and last.jockey != r["jockey_id"]:
                f["j_change_delta"] = (h.rate(("j", r["jockey_id"]), base, K_PERSON, d365) -
                                       h.rate(("j", last.jockey), base, K_PERSON, d365))
            else:
                f["j_change_delta"] = 0.0
            ev.update(starts=ns, wins=wins, itm=itm, days=days, last_itm=last.itm, last_won=last.won)
        if medication.normalize(r.get("medication")) == "L1":
            f["first_lasix"] = 1.0
        if r.get("weight"):
            f["weight"] = float(r["weight"])
        j, t = r.get("jockey_id"), r.get("trainer_id")
        if j:
            f["j_win"] = h.rate(("j", j), base, K_PERSON, d365)
            f["j_win_30d"] = h.rate(("j", j), base, K_PERSON / 2, d30)
            f["j_track_win"] = h.rate(("j_trk", j, trk), f["j_win"], K_PERSON)
            f["j_surface_win"] = h.rate(("j_srf", j, surf), f["j_win"], K_PERSON)
        if t:
            f["t_win"] = h.rate(("t", t), base, K_PERSON, d365)
            f["t_win_30d"] = h.rate(("t", t), base, K_PERSON / 2, d30)
            f["t_track_win"] = h.rate(("t_trk", t, trk), f["t_win"], K_PERSON)
            f["t_layoff_win"] = h.rate(("t_layoff", t), f["t_win"], K_PERSON)
            f["t_debut_win"] = h.rate(("t_debut", t), f["t_win"], K_PERSON)
        if j and t:
            f["jt_win"] = h.rate(("jt", j, t), (f["j_win"] + f["t_win"]) / 2, K_COMBO)
        pedigree = {**h.pedigrees.get(r["horse_id"], {}),
                    **{k: r[k] for k in ("sire", "dam", "dam_sire") if r.get(k)}}
        if pedigree:
            ev["pedigree"] = pedigree
        for role, identity, surface, feature in (
            ("horse", norm_name(r.get("horse_name")), None, "archive_horse_wins_log"),
            ("trainer", t, None, "archive_trainer_wins_log"),
            ("jockey", j, None, "archive_jockey_wins_log"),
            ("sire", norm_name(pedigree.get("sire")), surf, "archive_sire_surface_wins_log"),
        ):
            if identity:
                count = h.winner_archive.count(trk, role, identity, d, surface)
                if count:
                    f[feature] = math.log1p(count)
                    ev.setdefault("archive_wins", {})[role] = count

        for family, prefix in (("sire", "sire"), ("dam", "dam"), ("dam_sire", "damsire")):
            name = norm_name(pedigree.get(family))
            if not name:
                continue
            for suffix, key in (("surface_win", (family + "_surface", name, surf)),
                                ("dist_win", (family + "_route", name, route)),
                                ("offtrack_win", (family + "_off", name))):
                feature = prefix + "_" + suffix
                if feature in f and (suffix != "offtrack_win" or off):
                    counter = h.cnt.get(key)
                    if family == "sire" or (counter and counter.window(None, d)[1]):
                        f[feature] = h.rate(key, base, K_SIRE)
        for person, feature in ((j, "jockey"), (t, "trainer")):
            if person:
                counter = h.cnt.get((feature[0], person))
                if counter:
                    wins, count = counter.window(d30, d)
                    f[feature + "_starts_30d_log"] = math.log1p(count)
                    ev[feature + "_30d"] = {"wins": wins, "starts": count}
        if starts and starts[-1].trainer and t:
            f["trainer_change"] = float(starts[-1].trainer != t)
        pp = r.get("post_position")
        if pp:
            f["post_rel"] = (pp - 1) / max(n - 1, 1)
            pg = _post_group(pp, n)
            c = h.cnt.get(("post", trk, surf, route, pg))
            if c is not None:
                w, cnt = c.window(None, d)
                exp = h.post_expected((trk, surf, route, pg))
                # actual wins / field-size-expected wins for this post group, shrunk toward 1.0
                f["post_bias"] = (w + K_POST * 0.12) / (exp + K_POST * 0.12)
        f["field_size"], f["off_track"] = float(n), float(off)
        f["is_turf"], f["is_route"] = float(surf == "T"), float(route)

        # ---- optional rich data ----
        ex = _parse_extra(r)
        # Snapshot data is usable only for the card it describes; do not reuse a
        # current-year statistic as if it were known for earlier training races.
        summary = ex.get("beyer_summary") or {}
        def observed_before_post(value):
            return bool(value.get("observed_at") and race.get("post_time")
                        and value["observed_at"] < race["post_time"] and value.get("race_date") == d)
        form = ex.get("formfav") or {}
        if observed_before_post(form):
            f.update(formfav.model_features(form))
            ev["formfav"] = form
        if observed_before_post(summary) and summary.get("figures"):
            figures = summary["figures"][:3]
            f["beyer_latest"], f["beyer_best3"] = float(figures[0]), float(max(figures))
            if len(figures) >= 3:
                f["beyer_trend"] = float(figures[0] - np.mean(figures[1:]))
            ev["beyer_figures"] = figures
        for person in ("trainer", "jockey"):
            snapshot = ex.get(person + "_snapshot") or {}
            if observed_before_post(snapshot) and snapshot.get("starts"):
                f[person + "_snapshot_win"] = snapshot["win_pct"] / 100
                ev[person + "_snapshot"] = snapshot
        program_lines = h.programs.get(r["horse_id"], []) + (ex.get("past_performances") or [])
        pps = sorted([p for p in _with_chart_lines(program_lines,
                                                   h.chart.get(norm_name(r.get("horse_name")), []))
                      if str(p.get("date", "")) < d],
                     key=lambda p: p["date"], reverse=True)
        tracked_lines = [{"date": s.date, "track": s.track, "surface": s.surface,
                          "distance_yards": s.yards, "field_size": s.field_size, "finish": s.finish,
                          "condition": s.condition, "jockey_id": s.jockey, "layout": "tracked_result"}
                         for s in starts]
        profile, profile_features = horse_profiles.build(
            tracked_lines + program_lines + h.chart.get(norm_name(r.get("horse_name")), []), race, r)
        ev["horse_profile"] = profile
        f.update(profile_features)
        if pps:
            # Imported programs and standalone charts contain real prior starts even
            # when the same races were never imported as complete cards.
            tracked_dates = {s.date for s in starts}
            additional = [p for p in pps if p["date"] not in tracked_dates
                          and isinstance(p.get("finish"), (int, float)) and p["finish"] > 0]
            # One start per horse per day, preferring the merged program/chart line.
            additional = list({p["date"]: p for p in additional}.values())
            if additional:
                form = [(s.date, s.won, s.itm) for s in starts]
                form += [(p["date"], p["finish"] == 1, p["finish"] <= 3) for p in additional]
                form.sort()
                count = len(form)
                f["h_starts_log"] = math.log1p(count)
                f["h_no_history"] = 0.0
                f["h_win_rate"] = _shrunk(sum(x[1] for x in form), count, base, K_HORSE)
                f["h_itm_rate"] = _shrunk(sum(x[2] for x in form), count, min(3 * base, 0.6), K_HORSE)
                f["h_last_won"], f["h_last_itm"] = float(form[-1][1]), float(form[-1][2])
                f["h_last3_itm"] = float(np.mean([x[2] for x in form[-3:]]))
                days = days_between(form[-1][0], d)
                f["h_days_log"], f["h_layoff"] = math.log1p(days), float(days > 60)
                # Fill contextual form using only records with known context.
                for name, matches in (
                    ("h_surface_itm", lambda p: surf is not None and p.get("surface") == surf),
                    ("h_dist_itm", lambda p: yards and p.get("distance_yards") and
                     abs(_dist_band(p["distance_yards"]) - _dist_band(yards)) <= 1),
                    ("h_track_itm", lambda p: p.get("track") == trk),
                    ("h_offtrack_itm", lambda p: off and _off(p.get("condition"))),
                ):
                    histories = {
                        "h_surface_itm": [s for s in starts if surf is not None and s.surface == surf],
                        "h_dist_itm": [s for s in starts if yards and s.yards and abs(_dist_band(s.yards) - _dist_band(yards)) <= 1],
                        "h_track_itm": [s for s in starts if s.track == trk],
                        "h_offtrack_itm": [s for s in starts if off and s.off],
                    }[name]
                    matching = [p for p in additional if matches(p)]
                    if matching or histories:
                        flags = [s.itm for s in histories] + [p["finish"] <= 3 for p in matching]
                        f[name] = _shrunk(sum(flags), len(flags), f["h_itm_rate"], 3)
                ev["additional_pp_starts"] = len(additional)
            figs = [p.get("speed_fig") for p in pps if p.get("speed_fig") is not None]
            if figs:
                f["pp_last_speed"] = float(figs[0])
                f["pp_best_speed3"] = float(max(figs[:3]))
                f["pp_avg_speed3"] = float(np.mean(figs[:3]))
                if len(figs) >= 3:
                    f["pp_speed_trend"] = float(figs[0] - np.mean(figs[1:3]))
            rm, rm_ev = rm_figures.features(pps)
            f.update(rm)
            ev.update(rm_ev)
            calls = [p["call_positions"][0] / max(p.get("field_size") or n, 1)
                     for p in pps[:3] if p.get("call_positions") and p.get("field_size")]
            if calls:
                ev["early_calls"] = calls
                f["pp_early_pos"] = float(np.mean(calls))
            f["pp_last_trouble"] = float(bool(pps[0].get("trouble")))
            if pps[0].get("beaten_lengths") is not None:
                f["pp_beaten_last"] = float(pps[0]["beaten_lengths"])
            ev["pp_lines"] = len(pps)
        previous = [(s.date, s.track) for s in starts]
        previous += [(p["date"], p["track"]) for p in pps if p.get("track")]
        if previous:
            last_date, last_track = max(previous)
            f["track_switch"] = float(last_track != trk)
            miles = track_distance_miles(last_track, trk)
            if miles is not None:
                f["travel_miles_log"] = math.log1p(miles)
                ev["travel_miles"] = round(miles)
                ev["previous_track"] = last_track
                ev["rest_days"] = days_between(last_date, d)
        all_works = h.workouts.get(r["horse_id"], []) + (ex.get("workouts") or [])
        works = list({(w.get("date"), w.get("track"), w.get("distance_yards"), w.get("time")): w
                      for w in all_works if _sub_days(d, 30) <= str(w.get("date", "")) < d}.values())
        if works or ex.get("workouts") is not None:
            if works:
                f["pp_days_since_work"] = days_between(max(w["date"] for w in works), d)
                f["pp_works_14d"] = sum(w["date"] >= _sub_days(d, 14) for w in works)
                ev["workouts_30d"] = len(works)
                ev["last_work_date"] = max(w["date"] for w in works)
            f["pp_works_30d"] = float(len(works))
            ranked = [w["rank"] / w["of"] for w in works if w.get("rank") and w.get("of")]
            if ranked:
                f["pp_best_work_pct"] = float(min(ranked))
        profile["current_context"] = {
            "trainer": r.get("trainer_name"), "jockey": r.get("jockey_name"),
            "sire": pedigree.get("sire"), "dam": pedigree.get("dam"),
            "equipment": r.get("equipment"), "medication": r.get("medication"),
            "previous_track": ev.get("previous_track"), "travel_miles": ev.get("travel_miles"),
            "rest_days": ev.get("rest_days"), "workouts_30d": ev.get("workouts_30d"),
            "last_work_date": ev.get("last_work_date"), "dam_sire": pedigree.get("dam_sire"),
            "formfav": ev.get("formfav"),
            "identity": ex.get("horse_identity") or {}, "medication_report": ex.get("medication_report"),
            "research_source": ex.get("research_source"), "beyer_figures": ev.get("beyer_figures"),
            "beyer_source": summary.get("source") if observed_before_post(summary) else None,
            "reported_figures": summary.get("reported_figures") if observed_before_post(summary) else None,
            "trainer_record": ev.get("trainer_snapshot"), "jockey_record": ev.get("jockey_snapshot"),
            "tracked_wins": ev.get("archive_wins"), "weight": r.get("weight"),
            "track": trk, "surface": surf, "distance_yards": yards, "condition": race.get("track_condition"),
            "post_position": r.get("post_position"), "field_size": n, "race_class": race.get("race_class"),
            "claiming": r.get("claiming") or race.get("max_claim"),
            "current_purse": race.get("purse"),

        }
        early_positions.append(f["pp_early_pos"])
        seen = h.news_caution.get((race.get("race_id"), r.get("program_number")), [])
        cutoff = race.get("post_time") or f"{d}T00:00:00Z"
        f["news_caution"] = float(any(stamp < cutoff for stamp in seen))
        rows.append(f)
        evidence.append(ev)

    # pace advantage: early speed relative to the rest of the field (only with call data)
    ep = np.array(early_positions, dtype=float)
    if np.isfinite(ep).sum() >= max(3, n // 2):
        n_speed = np.nansum(ep < 0.34)
        for i, f in enumerate(rows):
            if np.isfinite(ep[i]):
                if ep[i] < 0.34:   # speed horse: best alone on the lead, worse in a speed duel
                    f["pp_pace_adv"] = 1.0 / max(n_speed, 1)
                else:              # stalkers/closers benefit when several speed horses compete
                    f["pp_pace_adv"] = 0.1 * (n_speed - 2)
    X = np.array([[f[k] for k in FEATURES] for f in rows], dtype=float)
    return X, evidence


def projected_pace(X: np.ndarray) -> dict | None:
    """Projected pace scenario from early-position data; None when unavailable."""
    i = FEATURES.index("pp_early_pos")
    ep = X[:, i]
    if np.isfinite(ep).sum() < max(3, len(ep) // 2):
        return None
    n_speed = int(np.nansum(ep < 0.34))
    scenario = "Hot" if n_speed >= 3 else "Honest" if n_speed == 2 else "Lone speed" if n_speed == 1 else "Slow"
    return {"scenario": scenario, "early_speed_count": n_speed}


# ---------------------------------------------------------------- dataset assembly
@dataclass
class RaceSample:
    race_id: str
    race_date: str
    track_id: str
    race: dict
    runners: list[dict]           # live runners, aligned with X rows
    X: np.ndarray
    evidence: list[dict]
    finish: np.ndarray | None     # official positions (NaN if unknown), aligned with runners
    payoffs: list[dict] = field(default_factory=list)
    closing_odds: np.ndarray | None = None


def load_races(db: Database, start: str | None = None, end: str | None = None,
               official_only: bool = False, *, include_payoffs: bool = True) -> tuple[dict, dict, dict, dict]:
    where, params = ["is_cancelled=0"], []
    if start:
        where.append("race_date>=?")
        params.append(start)
    if end:
        where.append("race_date<=?")
        params.append(end)
    if official_only:
        where.append("status='official'")
    races = {r["race_id"]: r for r in db.query(
        f"SELECT * FROM races WHERE {' AND '.join(where)} ORDER BY race_date, track_id, race_number", params)}
    runners = defaultdict(list)
    fin = defaultdict(dict)
    pay = defaultdict(list)
    if not races:
        return races, runners, fin, pay
    rng = [start or "0000-00-00", end or "9999-99-99"]
    for r in db.query("SELECT ru.* FROM runners ru JOIN races ra ON ra.race_id=ru.race_id "
                      "WHERE ra.race_date BETWEEN ? AND ? ORDER BY ru.race_id, ru.post_position, ru.program_number", rng):
        if r["race_id"] in races:
            runners[r["race_id"]].append(r)
    program_lookup = {}
    unresolved_winners = set()
    for r in db.query("SELECT rf.* FROM result_finishers rf JOIN races ra ON ra.race_id=rf.race_id "
                      "WHERE ra.race_date BETWEEN ? AND ?", rng):
        rid = r["race_id"]
        if rid not in races:
            continue
        program = r["program_number"]
        if not program:
            if rid not in program_lookup:
                program_lookup[rid] = unambiguous_programs(runners[rid])
            program = program_lookup[rid].get(result_name_key(r["horse_name"]))
        if program:
            prev = fin[rid].get(program)
            fin[rid][program] = min(prev, r["finish_position"]) if prev else r["finish_position"]
        elif r["finish_position"] == 1:
            unresolved_winners.add(rid)
    for rid in unresolved_winners:
        fin.pop(rid, None)
    if include_payoffs:
        for r in db.query("SELECT rp.* FROM result_payoffs rp JOIN races ra ON ra.race_id=rp.race_id "
                          "WHERE ra.race_date BETWEEN ? AND ?", rng):
            pay[r["race_id"]].append(r)
    return races, runners, fin, pay


def _chart_lines(db: Database, *, ensure: bool = True, use_cache: bool = False) -> dict:
    """Result-chart lines by horse, with Rein Man's own speed and pace figures added in
    memory (figures.py; nothing is written). Lines stored before fractions were kept get
    them from the race's official result."""
    from .charts import load_lines
    from .ingest import race_id_for
    lines = load_lines(db, ensure=ensure, use_cache=use_cache)
    missing = {race_id_for(ln["track"], ln["date"], ln["race_number"])
               for group in lines.values() for ln in group
               if not ln.get("fractions") and ln.get("track") and ln.get("date") and ln.get("race_number")}
    fractions = {}
    ids = sorted(missing)
    for i in range(0, len(ids), 90):
        chunk = ids[i:i + 90]
        for r in db.query(f"SELECT race_id, fractions FROM results WHERE race_id IN ({','.join('?' for _ in chunk)})",
                          chunk):
            try:
                fractions[r["race_id"]] = json.loads(r["fractions"]) if r["fractions"] else None
            except ValueError:
                pass
    for group in lines.values():
        for ln in group:
            if not ln.get("fractions") and ln.get("track") and ln.get("date") and ln.get("race_number"):
                ln["fractions"] = fractions.get(race_id_for(ln["track"], ln["date"], ln["race_number"]))
    rm_figures.annotate(lines)
    return lines


def _news_caution(db: Database) -> dict:
    from .news_events import load_caution
    return load_caution(db)


def build_history(db: Database, before: str, *, previous: tuple[str, HistoryBuilder] | None = None,
                  use_monitor_cache: bool = False) -> HistoryBuilder:
    """Build strictly pre-date history; optionally extend the immediately prior date.

    The caller may reuse a history only within one serialized daily cycle, after
    card/result/document/news ingestion has finished and without intervening edits to
    that source data. Loading today's incremental rows is sufficient for tomorrow.
    """
    from .history_cache import available, read_through
    cached = use_monitor_cache and available(db)
    if previous is not None and previous[0] == _sub_days(before, 1):
        start, h = previous
    else:
        start = None
        h = HistoryBuilder(chart=_chart_lines(db, use_cache=cached),
                           winner_archive=historical.load(db, use_cache=cached),
                           news_caution=_news_caution(db))

    def add(rows):
        races, runners, fin, _ = rows
        # JSON round-trip removes defaultdict behavior; explicit default is identical.
        for rid, race in races.items():
            entries = runners.get(rid, [])
            h.add_programs(race, entries)
            if race["status"] == "official" and fin.get(rid):
                h.add_race(race, entries, fin[rid])

    if cached and start is None:
        # Yesterday is still being settled and enriched. Read it fresh on EVERY run.
        # Earlier dates are cached only while atomic source-table invalidation permits.
        cutoff = _sub_days(before, 1)
        add(read_through(db, "races", cutoff,
                         lambda: load_races(db, end=_sub_days(cutoff, 1), include_payoffs=False)))
        start = cutoff
    add(load_races(db, start=start, end=_sub_days(before, 1), include_payoffs=False))
    return h


def build_dataset(db: Database, start: str | None = None, end: str | None = None,
                  min_field: int = 3) -> list[RaceSample]:
    """Chronological samples for official races in [start, end], features point-in-time."""
    h = HistoryBuilder(chart=_chart_lines(db), winner_archive=historical.load(db),
                       news_caution=_news_caution(db))
    races, runners, fin, pay = load_races(db, end=end)
    # Official chart prices are outcomes-side data for benchmark scoring only.
    chart_market = {(horse, line.get("date"), line.get("track"), line.get("race_number")):
                    (parse_odds(line.get("odds")), line.get("finish"))
                    for horse, lines in h.chart.items() for line in lines}
    by_date = defaultdict(list)
    for rid, race in races.items():
        by_date[race["race_date"]].append(rid)
    samples: list[RaceSample] = []
    for d in sorted(by_date):
        todays = by_date[d]
        if start is None or d >= start:
            for rid in todays:
                live = [r for r in runners[rid] if not r["scratched"]]
                if races[rid]["status"] != "official" or len(live) < min_field or not fin.get(rid):
                    continue
                X, evidence = featurize_race(h, races[rid], runners[rid])
                finish = np.array([fin[rid].get(r["program_number"], np.nan) for r in live], dtype=float)
                if not np.any(finish == 1):
                    continue
                race = races[rid]
                market = [chart_market.get((norm_name(r["horse_name"]), d, race["track_id"], race["race_number"]))
                          for r in live]
                closing = None
                if all(quote is not None and quote[0] is not None and quote[1] == position
                       for quote, position in zip(market, finish)):
                    closing = np.array([quote[0] for quote in market], dtype=float)
                samples.append(RaceSample(rid, d, race["track_id"], race, live, X, evidence,
                                          finish, pay.get(rid, []), closing))
        for rid in todays:  # only now add date d to history
            h.add_programs(races[rid], runners[rid])
            if races[rid]["status"] == "official" and fin.get(rid):
                h.add_race(races[rid], runners[rid], fin[rid])
    return samples


def data_coverage(X: np.ndarray) -> dict[str, int]:
    """Number of live runners with usable data in each evidence group."""
    def with_data(names):
        idx = [FEATURES.index(n) for n in names]
        return int(np.count_nonzero(np.isfinite(X[:, idx]).any(axis=1)))
    return {
        "morning_line": int(np.count_nonzero(X[:, FEATURES.index("has_ml")] > 0)),
        "horse_history": int(np.count_nonzero(X[:, FEATURES.index("h_no_history")] == 0)),
        "jockey_trainer": with_data(["j_win", "t_win", "jockey_snapshot_win", "trainer_snapshot_win"]),
        "pedigree": with_data(["sire_surface_win", "dam_surface_win", "damsire_surface_win"]),
        "travel": with_data(["travel_miles_log"]),
        "post_bias": with_data(["post_bias"]),
        "speed_figures": with_data(["pp_last_speed", "beyer_latest", "rm_speed_last"]),
        "pace_figures": with_data(["pp_early_pos", "rm_early_avg3"]),
        "trouble_notes": with_data(["pp_last_trouble"]),
        "workouts": with_data(["pp_works_30d"]),
    }


