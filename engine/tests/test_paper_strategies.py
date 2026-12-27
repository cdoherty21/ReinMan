from datetime import datetime, timedelta, timezone
import json
import sqlite3
from types import SimpleNamespace

import numpy as np
import pytest

from reinman import features, grading, ingest, paper_strategies as paper, predict
from reinman.util import to_iso, now_iso, parse_iso
from test_write_budget import _card, _future

DAY = "2026-11-24"
RID = "AQU-20261124-1"


def _analysis(now=None, **kwargs):
    now = now or datetime.now(timezone.utc)
    X = np.full((4, len(features.FEATURES)), np.nan)
    for name in ("rm_speed_avg3", "h_track_itm", "h_surface_itm", "h_dist_itm", "h_last3_itm",
                 "h_win_rate", "h_itm_rate", "pp_pace_adv", "rm_early_avg3", "j_win_30d",
                 "t_win_30d", "trainer_starts_30d_log", "jockey_starts_30d_log"):
        X[:, features.FEATURES.index(name)] = [.2,.6,.4,.1]
    return dict(race={"race_id":RID,"race_date":DAY,"track_id":"AQU","surface":"D",
                      "distance_yards":1320,"post_time":to_iso(now+timedelta(minutes=10))},
                progs=["1","2","3","4"], market=np.array([1.5,3.,5.,8.]),
                p=np.array([.4,.4,.15,.05]), ml=np.array([2.,5.,6.,8.]),
                features=X, pace={"scenario":"Slow"},
                data_notes={"odds_basis":"live","odds_as_of":to_iso(now),
                            "model_components":{"fundamental":{"1":.2,"2":.5,"3":.2,"4":.1}}}, **kwargs)


def _race(db):
    ingest.store_card(db,_card(_future(10), d=DAY), "fixture")
    return db.one("SELECT * FROM races WHERE race_id=?", [RID])


def _row(db):
    race = _race(db)
    a = _analysis()
    a["race"] = race
    row = paper.snapshot(a, "model-a")
    assert row is not None
    paper.record(db, [row])
    saved = db.one("SELECT * FROM paper_strategy_races WHERE race_id=?", [RID])
    assert saved
    return saved


def test_ten_fixed_choices_and_no_stale_or_ambiguous_tote():
    a = _analysis()
    row = paper.snapshot(a, "king")
    assert row and tuple(row["choices"]) == paper.IDS and len(row["choices"]) == 10
    assert row["choices"]["favorite"]["program"] == "1"
    assert row["choices"]["king_value"]["program"] == "2"
    assert row["choices"]["speed"]["program"] == "2"
    assert row["choices"]["shortener"]["program"] == "2"
    a["data_notes"]["odds_basis"] = "morning_line"
    assert paper.snapshot(a,"king") is None
    a["data_notes"]["odds_basis"] = "live"
    a["data_notes"]["odds_as_of"] = _future(-6)
    assert paper.snapshot(a,"king") is None
    a["data_notes"]["odds_as_of"] = _future(1)
    assert paper.snapshot(a,"king") is None
    a["data_notes"]["odds_as_of"] = now_iso()
    a["progs"] = ["1","1A","3","4"]
    assert paper.snapshot(a,"king") is None


def test_missing_evidence_passes_instead_of_manufacturing_skill():
    a = _analysis()
    a["features"][:] = np.nan
    a["data_notes"].pop("model_components")
    a["pace"] = None
    a["ml"][:] = np.nan
    decisions = paper.choices(a)
    for key in ("speed","pace","connections","course","form","fundamental","shortener"):
        assert decisions[key]["program"] is None
    assert decisions["favorite"]["program"] == "1"


def test_real_predict_entrypoint_captures_only_one_paper_race(db):
    fresh = {}
    ingest.store_card(db, _card(_future(10), d=DAY), "fixture", fresh)
    out = predict.predict_date(db, DAY, fresh=fresh)
    assert out["snapshots_written"] == 1
    initial = db.one("SELECT * FROM paper_strategy_races")
    assert initial and len(json.loads(initial["choices"])) == 10
    assert all(c.get("odds", 1) > 0 for c in json.loads(initial["choices"]).values())
    # Re-analysis cannot overwrite the first prospective bet decision.
    predict.predict_date(db, DAY, fresh=fresh)
    assert db.query("SELECT * FROM paper_strategy_races") == [initial]
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE paper_strategy_races SET choices='{}' WHERE race_id=?", [RID])
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("DELETE FROM paper_strategy_races WHERE race_id=?", [RID])
    db.insert("paper_strategy_races",{**initial,"choices":"{}"},verb="INSERT OR REPLACE")
    assert db.one("SELECT choices FROM paper_strategy_races")["choices"] == initial["choices"]


def test_official_payout_and_losses_settle_not_projected_odds(db):
    row = _row(db)
    db.execute("UPDATE races SET post_time=? WHERE race_id=?", [_future(1), RID])
    db.execute("UPDATE races SET status='official' WHERE race_id=?", [RID])
    db.insert("results",{"race_id":RID,"source":"fixture"})
    for i in range(1,5):
        db.insert("result_finishers", dict(race_id=RID,program_number=str(i),
            horse_name=f"Horse {i}",finish_position=1 if i==2 else (2 if i==1 else i),
            win_payoff=11.2 if i==2 else None))
    result = grading.RaceResult(db,RID)
    scores = paper.settle_choices(row,result,False)
    assert scores["favorite"] == {"status":"lost","return":0.0}
    assert scores["king_value"] == {"status":"won","return":11.2}
    # Revised post must not imply the pick was made after the race began.
    result.race["post_time"] = _future(-10)
    late = paper.settle_choices(row,result,False)
    assert late["king_value"]["status"] == "unpriced"


def test_scratch_missing_finisher_and_missing_payoff_are_not_losses(db):
    row = _row(db)
    fake = SimpleNamespace(race={"post_time":row["post_time"]},official=True,cancelled=False,
        scratched={"1"},winners={"2"},pos={"2":1,"3":2,"4":3},payoffs=[],
        payoff_field=lambda e,field: None)
    assert paper.settle_choices(row,fake,False) is None
    final = paper.settle_choices(row,fake,True)
    assert final["favorite"]["status"] == "void"
    assert final["king_value"]["status"] == "unpriced"
    assert final["king_value"]["return"] is None
    fake.cancelled=True
    final = paper.settle_choices(row,fake,False)
    assert final["king_value"] == {"status":"void","return":2.0}


def test_pipeline_settle_and_resumable_day_cache(db, monkeypatch):
    row = _row(db)
    after = to_iso(parse_iso(row["post_time"]) + timedelta(minutes=15))
    monkeypatch.setattr(paper,"now_iso",lambda:after)
    # At settlement corrected post is unchanged and official result has all entries.
    db.execute("UPDATE races SET status='official' WHERE race_id=?", [RID])
    db.insert("results",{"race_id":RID,"source":"fixture"})
    for i in range(1,5):
        db.insert("result_finishers",dict(race_id=RID,program_number=str(i),horse_name=f"Horse {i}",
            finish_position=i,win_payoff=5.2 if i==1 else None))
    grading.grade_all(db)
    saved = db.one("SELECT settlement,settled_at FROM paper_strategy_races")
    assert saved["settled_at"] == after
    assert json.loads(saved["settlement"])["favorite"] == {"status":"won","return":5.2}
    data = json.loads(db.scalar("SELECT json FROM stats_cache WHERE key=?", [paper.CACHE_KEY]))
    favorite = next(r for r in data["records"] if r["id"]=="favorite")
    assert favorite["wins"] == 1 and favorite["net"] == 3.2
    assert favorite["roi"] == pytest.approx(1.6)
    assert "Track: AQU" in {g["group"] for g in favorite["breakdowns"]}
    assert data["leader"] is None
    assert db.scalar("SELECT COUNT(*) FROM paper_strategy_dirty_days")==0
    before = db.rows_written
    assert paper.settle(db,lambda rid:grading.RaceResult(db,rid)) == 0
    assert db.rows_written == before


def _days():
    start = datetime(2026,9,1,tzinfo=timezone.utc)
    rows = []
    for i in range(40):
        totals = {sid:paper._empty() for sid in paper.IDS}
        totals["favorite"].update(bets=15,wins=3,losses=12,returned=24.+i%2)
        totals["king_value"].update(bets=15,wins=6,losses=9,returned=42.+i%3,
            paired=15,paired_returned=42.+i%3,baseline_returned=24.+i%2)
        rows.append(((start+timedelta(days=i)).date().isoformat(),
                     {"races":15,"totals":totals,"groups":{sid:{} for sid in paper.IDS}}))
    return rows


def test_checkpoint_requires_prospective_sample_and_market_outperformance():
    days = _days()
    start = "2026-09-01"
    early = paper.aggregate(days,start,"2026-10-20T20:00:00Z")
    assert early["leader"] is None
    mature = paper.aggregate(days,start,"2026-11-10T20:00:00Z")
    assert mature["leader"] == "king_value"
    record = next(r for r in mature["records"] if r["id"]=="king_value")
    assert record["qualified"] and record["roi_lower"] > 0 and record["delta_lower"] > 0
    assert paper.aggregate(days,start,"2026-11-10T20:00:00Z",oldest_pending="2026-09-05")["leader"] is None
    days[0][1]["totals"]["king_value"]["unpriced"] = 1
    assert paper.aggregate(days,start,"2026-11-10T20:00:00Z")["leader"] is None


def test_quota_defers_optional_research_not_live_prediction(db, monkeypatch):
    monkeypatch.setenv("REINMAN_QUOTA_USED","100")
    monkeypatch.setenv("REINMAN_READ_QUOTA_USED","3050000")
    fresh={}
    ingest.store_card(db,_card(_future(10),d=DAY),"fixture",fresh)
    assert predict.predict_date(db,DAY,fresh=fresh)["snapshots_written"] == 1
    assert db.scalar("SELECT COUNT(*) FROM paper_strategy_races") == 0


def test_unpriced_result_retries_without_starving_new_races(db, monkeypatch):
    row = _row(db)
    after = to_iso(parse_iso(row["post_time"])+timedelta(minutes=20))
    monkeypatch.setattr(paper,"now_iso",lambda:after)
    db.insert("results",{"race_id":RID,"source":"fixture"})
    for i in range(1,5):
        db.insert("result_finishers",dict(race_id=RID,program_number=str(i),horse_name=f"Horse {i}",
            finish_position=i))
    calls = []
    def load(rid):
        calls.append(rid)
        return grading.RaceResult(db,rid)
    assert paper.settle(db,load) == 0
    assert calls == [RID]
    assert paper.settle(db,load) == 0
    assert calls == [RID]
    db.execute("UPDATE result_finishers SET win_payoff=4.2 WHERE race_id=? AND finish_position=1",[RID])
    monkeypatch.setattr(paper,"now_iso",lambda:to_iso(parse_iso(after)+timedelta(hours=3)))
    assert paper.settle(db,load) == 1
    assert db.scalar("SELECT COUNT(*) FROM paper_strategy_retry")==0
    assert json.loads(db.scalar("SELECT settlement FROM paper_strategy_races"))["favorite"]["return"] == 4.2


def test_dead_heat_and_conflicting_payout_are_not_guessed(db):
    row = _row(db)
    fake = SimpleNamespace(race={"post_time":row["post_time"]},official=True,cancelled=False,
        scratched=set(),winners={"1","2"},pos={"1":1,"2":1,"3":3,"4":4},payoffs=[],
        payoff_field=lambda e,field: 4.5 if e=="1" else 8.5)
    result = paper.settle_choices(row,fake,False)
    assert result["favorite"]["return"] == 4.5 and result["king_value"]["return"] == 8.5
    fake.payoffs = [{"wager_type":"WIN","winning_numbers":"1","base_amount":2,"payoff_amount":8}]
    assert paper.settle_choices(row,fake,False) is None
    assert paper.settle_choices(row,fake,True)["favorite"]["status"] == "unpriced"


@pytest.mark.parametrize("candidate_wins", [True,False])
def test_accuracy_training_never_changes_live_king_under_paper_policy(db, monkeypatch, candidate_wins):
    from reinman import train, registry
    start = datetime(2025,1,1)
    samples = [SimpleNamespace(race_date=(start+timedelta(days=d)).date().isoformat(),runners=[None]*4)
               for d in range(20) for _ in range(30)]
    candidate = SimpleNamespace(gbm=None)
    monkeypatch.setattr(train,"build_dataset",lambda db,end=None:samples)
    monkeypatch.setattr(train,"fit_candidate",lambda *_:(candidate,{"logit":{"features":[],"beta":[]}}))
    def evaluate(model, cohort):
        loss = (.5 if candidate_wins else 1.5) if model is candidate else 1.0
        return {"per_race_ll":[loss]*len(cohort),"ece":.01,"log_loss":loss}
    monkeypatch.setattr(train,"evaluate",evaluate)
    monkeypatch.setattr(train,"evaluate_rollback",lambda *_:pytest.fail("accuracy-only rollback is held"))
    result = train.train_and_maybe_promote(db)
    assert result["status"] == ("promotion_deferred" if candidate_wins else "rejected")
    assert db.scalar("SELECT model_version FROM models WHERE status='champion'") == registry.BASELINE_VERSION
    assert db.scalar("SELECT status FROM models WHERE model_version=?", [result["version"]]) == (
        "candidate" if candidate_wins else "rejected")
    if candidate_wins:
        assert "profitability" in result["promotion_reason"]
