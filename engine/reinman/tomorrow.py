"""Evening refresh and honest aggregate coverage for tomorrow's race card."""
import json
import os
from pathlib import Path

from . import quota, predict
from .cli import today, _shift, automatic_sources, do_ingest, job
from .db import D1BudgetExceeded, D1DailyBudgetReached, D1Database, connect
from .registry import ensure_baseline
from .sources.formfav import FormFav, enrich


def coverage(db, day):
    rows = db.query("SELECT r.track_id,r.race_id,r.source,n.program_number,n.ml_odds,"
                    "n.sire,n.dam,n.extra FROM races r LEFT JOIN runners n "
                    "ON r.race_id=n.race_id AND n.scratched=0 "
                    "WHERE r.race_date=? AND r.status='scheduled'", [day])
    tracks = {}
    races = set()
    for row in rows:
        group = tracks.setdefault(row["track_id"], {"races": 0, "runners": 0,
            "morning_line": 0, "pedigree": 0, "form_stats": 0,
            "past_performances": 0, "speed_figures": 0, "workouts": 0})
        if row["race_id"] not in races:
            races.add(row["race_id"])
            group["races"] += 1
        if row["program_number"] is None:
            continue
        extra = json.loads(row["extra"] or "{}")
        pp = extra.get("past_performances") or []
        form = extra.get("formfav") or {}
        group["runners"] += 1
        group["morning_line"] += int(row["ml_odds"] is not None)
        group["pedigree"] += int(bool(row["sire"] and row["dam"]))
        group["form_stats"] += int(bool(form.get("stats") or form.get("last20Starts")))
        group["past_performances"] += int(bool(pp))
        group["speed_figures"] += int(any(p.get("speed_fig") is not None for p in pp)
                                      or bool((extra.get("beyer_summary") or {}).get("figures")))
        group["workouts"] += int(bool(extra.get("workouts")))
    return {"date": day, "tracks": tracks, "known_races": len(races),
            "known_active_runners": sum(t["runners"] for t in tracks.values()),
            "scope": "Stored scheduled cards only; total market coverage is unknown. "
                     "Past performances counts attached lines, not all historical chart data."}


def run(db, day):
    quota.start_run(db)
    quota.status(db, refresh=True)
    out = {}
    fresh = {}
    for name, fn in (
        ("entries", lambda: do_ingest(db, day, automatic_sources(db), fresh)),
        ("form", lambda: enrich(db, day, FormFav(), discover=True)),
        ("predictions", lambda: predict.predict_date(db, day, fresh=fresh,
                                                     scope=quota.predict_scope(db))),
    ):
        if not quota.may(db, "standard"):
            out[name] = {"deferred": "D1 write budget"}
            continue
        try:
            out[name] = job(db, "tomorrow_" + name, fn)
        except D1BudgetExceeded:
            raise  # Do not attempt more D1 operations after a safety interruption.
        except Exception as exc:
            # Independent provider failure must not prevent other work or coverage.
            out[name] = {"error": type(exc).__name__}
    out["coverage"] = coverage(db, day)
    return out


def main():
    db = connect()
    day = _shift(today(), 1)
    try:
        if isinstance(db, D1Database):
            db.preflight()
    except D1DailyBudgetReached:
        report = {"coverage": {"date": day, "status": "unavailable",
                               "reason": "D1 safety cap; refresh not started"}}
        Path("tomorrow-coverage.json").write_text(json.dumps(report, indent=2))
        print(json.dumps(report, indent=2))
        if summary := os.getenv("GITHUB_STEP_SUMMARY"):
            with open(summary, "a") as stream:
                stream.write("**Tomorrow's coverage unavailable:** D1 safety cap; refresh not started.\n")
        return
    ensure_baseline(db)
    result = run(db, day)
    # Public repository: never publish licensed runner-level data as Actions artifacts.
    report = {"coverage": result["coverage"], "form": result.get("form", {}),
              "entries": {k: v for k, v in result.get("entries", {}).items()
                          if k in ("date", "meets", "error", "deferred")}}
    report["prediction_status"] = "error" if "error" in result.get("predictions", {}) else (
        "deferred" if "deferred" in result.get("predictions", {}) else "ran")
    output = Path("tomorrow-coverage.json")
    output.write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    summary = os.getenv("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as stream:
            stream.write("## Tomorrow's data coverage\n\n")
            stream.write(f"Date: {day}; {report['coverage']['known_races']} stored races, "
                         f"{report['coverage']['known_active_runners']} active runners.\n\n")
            stream.write("Counts describe stored cards only, not verified total racing coverage.\n\n")
            stream.write("| Track | Races | Active horses | Morning line | Form stats | PP lines | Speed | Workouts |\n")
            stream.write("|---|---:|---:|---:|---:|---:|---:|---:|\n")
            for track, counts in sorted(report["coverage"]["tracks"].items()):
                stream.write("| " + track + " | " + " | ".join(str(counts[k]) for k in
                    ("races", "runners", "morning_line", "form_stats", "past_performances",
                     "speed_figures", "workouts")) + " |\n")
    if any("error" in result.get(name, {}) for name in ("entries", "form", "predictions")):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
