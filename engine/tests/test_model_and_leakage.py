import numpy as np
import pytest

import sim
from reinman import backtest, train
from reinman.features import FEATURES, HistoryBuilder, build_dataset, featurize_race, load_races
from reinman.models import Ensemble, MarketBaseline, load_model
from reinman.config import Policy


@pytest.fixture(scope="module")
def world_db():
    from reinman.db import SQLiteDatabase
    from reinman.registry import ensure_baseline
    db = SQLiteDatabase(":memory:")
    db.migrate()
    ensure_baseline(db)
    w = sim.World(seed=3)
    sim.history(w, db, "2025-01-01", days=130, races_per_track=8)
    return db


def test_features_are_point_in_time(world_db):
    races, runners, fin, _ = load_races(world_db, official_only=True)
    rid = next(r for r in races if races[r]["race_date"] == "2025-03-01")
    race = races[rid]
    h = HistoryBuilder()
    # history built only from earlier dates
    for k, r in races.items():
        if r["race_date"] < race["race_date"] and fin.get(k):
            h.add_race(r, runners[k], fin[k])
    X1, _ = featurize_race(h, race, runners[rid])
    # adding this race's own result (and same-day results) must not change its features
    for k, r in races.items():
        if r["race_date"] == race["race_date"] and fin.get(k):
            h.add_race(r, runners[k], fin[k])
    X2, _ = featurize_race(h, race, runners[rid])
    assert np.array_equal(np.nan_to_num(X1, nan=-9), np.nan_to_num(X2, nan=-9))
    assert X1.shape[1] == len(FEATURES)


def test_trained_model_beats_baseline_out_of_sample(world_db):
    samples = build_dataset(world_db)
    assert len(samples) > 2500
    tr, va, te = train.split(samples)
    assert tr[-1].race_date < va[0].race_date <= va[-1].race_date < te[0].race_date  # strictly chronological
    model, artifact = train.fit_candidate(tr, va)
    import math
    def ll(f):
        return float(np.mean([-math.log(max(f(s)[s.finish == 1].sum(), 1e-12)) for s in te]))
    fundamental = ll(lambda s: model.predict(s.X, None)[0])        # no tote odds used
    morning_line = ll(lambda s: MarketBaseline().predict(s.X, None)[0])
    closing_market = ll(lambda s: MarketBaseline().predict(s.X, train.market_odds(s))[0])
    blended = ll(lambda s: model.predict(s.X, train.market_odds(s))[0])
    uniform = ll(lambda s: np.ones(len(s.X)) / len(s.X))
    assert fundamental < morning_line < uniform      # learns real signal beyond the morning line
    assert blended < closing_market + 0.02            # blend never strays far from an efficient market
    # artifact round-trip reproduces predictions exactly
    m2 = load_model(artifact)
    s = te[0]
    p1, _ = model.predict(s.X, train.market_odds(s))
    p2, _ = m2.predict(s.X, train.market_odds(s))
    assert np.allclose(p1, p2)
    assert isinstance(m2, Ensemble) and len(artifact["lambdas"]) == 4


def test_promotion_gate_and_audit_trail(world_db, monkeypatch):
    monkeypatch.setattr(train, "POLICY", Policy(min_train_races=500, min_valid_races=100))
    out = train.train_and_maybe_promote(world_db, allow_accuracy_promotion=True)
    assert out["status"] in ("promoted", "rejected")
    events = world_db.query("SELECT event FROM model_events ORDER BY id")
    assert [e["event"] for e in events][-1] == out["status"]
    if out["status"] == "promoted":
        assert world_db.scalar("SELECT COUNT(*) FROM models WHERE status='champion'") == 1
        assert world_db.scalar("SELECT status FROM models WHERE model_version='v0-market-baseline'") == "retired"
    with pytest.raises(Exception):
        world_db.execute("UPDATE models SET artifact='{}'")
    with pytest.raises(Exception):
        world_db.execute("DELETE FROM model_events")


def test_walk_forward_backtest(world_db):
    m = backtest.run(world_db, min_train=1800)
    assert m["races"] > 0 and m["folds"]
    assert m["mean"]["ll_model"] < m["mean"]["ll_ml"]
    assert "top_pick_flat" in m["bets"]


def test_end_to_end_with_trained_champion(world_db, tmp_path):
    import json
    from datetime import datetime, timedelta, timezone
    from reinman import predict, registry
    from reinman.cli import do_import
    samples = build_dataset(world_db)
    tr, va, _ = train.split(samples)
    _, artifact = train.fit_candidate(tr, va)
    registry.register(world_db, "vtest-ensemble", "ensemble", artifact, {}, "test")
    registry.promote(world_db, "vtest-ensemble", {"test": True})
    # tomorrow's card arrives through the canonical file importer
    w = sim.World(seed=3)
    d = "2025-05-15"
    post = datetime.now(timezone.utc) + timedelta(hours=2)
    card, _ = w.meet(d, "AQU", 4, post, finished=False)
    f = tmp_path / "card.json"
    f.write_text(json.dumps({"source": "test_file", "cards": [card], "results": []}))
    assert do_import(world_db, str(f))["cards"] == 1
    out = predict.predict_date(world_db, d)
    assert out["model_version"] == "vtest-ensemble" and out["snapshots_written"] == 4
    preds = world_db.query("SELECT * FROM predictions WHERE race_id LIKE 'AQU-20250515-%'")
    for p in preds:
        assert p["top1"] and p["top2"] and p["top3"] and "Cold-start" not in p["take"]
        notes = json.loads(p["data_notes"])
        assert "speed_figures" in notes["unavailable"]   # honestly reported as unavailable
        pr = world_db.query("SELECT * FROM prediction_runners WHERE prediction_id=?", [p["prediction_id"]])
        assert any(f.startswith("+ ") for r in pr for f in json.loads(r["factors"]))
        assert abs(sum(r["win_prob"] for r in pr) - 1) < 1e-9
        assert all(r["place_prob"] >= r["win_prob"] and r["show_prob"] >= r["place_prob"] for r in pr)


def test_early_candidate_learns_without_tree_model():
    samples = []
    rng = np.random.default_rng(11)
    from reinman.features import RaceSample
    for i in range(260):
        X = np.zeros((5, len(FEATURES)))
        X[:, FEATURES.index("pp_last_speed")] = rng.normal(size=5)
        order = np.argsort(-X[:, FEATURES.index("pp_last_speed")])
        finish = np.empty(5)
        finish[order] = np.arange(1, 6)
        runners = [{"ml_odds": None, "live_odds": None} for _ in finish]
        samples.append(RaceSample(str(i), "2025-01-01", "FL", {}, runners, X, [], finish))
    model, artifact = train.fit_candidate(samples[:200], samples[200:])
    assert model.gbm is None
    restored = load_model(artifact)
    assert train.evaluate(restored, samples[200:])["top_pick_win_pct"] > 0.9


def test_dead_heat_calibration_uses_one_race_outcome():
    from types import SimpleNamespace

    class FixedModel:
        def predict(self, features, odds):
            return np.array([0.5, 0.5]), None

    race = SimpleNamespace(
        X=np.zeros((2, 1)), finish=np.array([1, 1]),
        runners=[{"ml_odds": None}, {"ml_odds": None}],
    )
    metrics = train.evaluate(FixedModel(), [race])
    assert metrics["ece"] == 0
    assert metrics["brier"] == 0


def test_promotion_waits_for_fresh_races_after_a_registered_candidate(db, monkeypatch):
    from datetime import date, timedelta
    from types import SimpleNamespace

    start = date(2025, 1, 1)
    samples = [SimpleNamespace(race_date=(start + timedelta(days=day)).isoformat(), runners=[None] * 3)
               for day in range(20) for _ in range(30)]
    monkeypatch.setattr(train, "build_dataset", lambda db, end=None: samples)
    monkeypatch.setattr(train, "fit_candidate", lambda *_: pytest.fail("The holdout was already evaluated"))
    db.insert("models", {
        "model_version": "previous", "kind": "ensemble", "status": "rejected", "artifact": "{}",
        "train_window": "train 2025-01-01..2025-01-14; valid 2025-01-15..2025-01-17; test 2025-01-18..2025-01-19",
    })

    result = train.train_and_maybe_promote(db)
    assert result["status"] == "awaiting_fresh_test"
    assert result["fresh_test_races"] == 30
    assert result["fresh_test_required"] == 50
    assert db.scalar("SELECT COUNT(*) FROM models WHERE kind='ensemble'") == 1


def test_rollback_requires_a_sufficient_fresh_sample_and_improvement(db, monkeypatch):
    from types import SimpleNamespace
    from reinman import registry

    registry.register(db, "current", "ensemble", {}, {}, "fixture")
    assert registry.promote(db, "current", {}, registry.BASELINE_VERSION)
    samples = [SimpleNamespace(race_date=f"2025-01-{29 + i * 3 // train.MIN_ROLLBACK_RACES:02d}")
               for i in range(train.MIN_ROLLBACK_RACES)]
    current_metrics = {"per_race_ll": [1.0] * len(samples), "ece": 0.05}
    assert train.evaluate_rollback(db, "current", current_metrics, samples[:-1]) is None
    assert train.evaluate_rollback(db, "current", current_metrics, [samples[0]] * len(samples)) is None

    restored_metrics = {"per_race_ll": [0.5] * len(samples), "ece": 0.08}
    monkeypatch.setattr(train, "evaluate", lambda *_: restored_metrics)
    assert train.evaluate_rollback(db, "current", current_metrics, samples) is None

    restored_metrics["ece"] = 0.05
    assert train.evaluate_rollback(db, "current", current_metrics, samples) == registry.BASELINE_VERSION
    assert db.scalar("SELECT model_version FROM models WHERE status='champion'") == registry.BASELINE_VERSION
    assert db.scalar("SELECT event FROM model_events ORDER BY id DESC LIMIT 1") == "rolled_back"


def test_data_coverage_distinguishes_partial_and_missing_runner_evidence():
    from reinman.features import data_coverage

    fields = np.full((4, len(FEATURES)), np.nan)
    fields[:2, FEATURES.index("has_ml")] = 1
    fields[0, FEATURES.index("h_no_history")] = 0
    fields[1:, FEATURES.index("h_no_history")] = 1
    fields[1, FEATURES.index("beyer_latest")] = 80
    coverage = data_coverage(fields)
    assert coverage["morning_line"] == 2
    assert coverage["horse_history"] == 1
    assert coverage["speed_figures"] == 1
    assert coverage["jockey_trainer"] == 0


def test_market_baseline_uses_uniform_prior_for_an_incomplete_line():
    fields = np.zeros((3, len(FEATURES)))
    fields[:, FEATURES.index("ml_logp")] = np.log([0.6, 0.25, 0.15])
    fields[:, FEATURES.index("has_ml")] = [1, 0, 1]
    model = MarketBaseline()
    for market in (None, np.array([1.0, -1.0, 4.0])):
        probabilities, _ = model.predict(fields, market)
        assert probabilities == pytest.approx([1 / 3] * 3)


def test_backtest_excludes_winners_without_payoffs():
    record = {"n": 0, "unpriced": 0, "wagered": 0.0, "returned": 0.0}
    backtest._bet(record, "2", {}, {"2", "3"})
    backtest._bet(record, "3", {"3": 10.0}, {"2", "3"})
    backtest._bet(record, "1", {}, {"2", "3"})
    assert record == {"n": 2, "unpriced": 1, "wagered": 4.0, "returned": 10.0}


def test_published_picks_cannot_change_handicapping_features():
    import json
    from reinman.features import HistoryBuilder, featurize_race

    race = {"race_id": "AQU-20261130-1", "race_date": "2026-11-30", "track_id": "AQU"}
    runners = [{"horse_id": str(i), "program_number": str(i), "horse_name": f"Horse {i}", "scratched": 0}
               for i in range(1, 4)]
    contaminated = [
        {**runner, "extra": json.dumps({"suggested_picks": ["3", "1"], "consensus_rank": i,
                                      "recommended_wager": "3 to win", "handicapping_tips": ["Horse 3"]})}
        for i, runner in enumerate(runners)
    ]
    original, original_evidence = featurize_race(HistoryBuilder(), race, runners)
    replay, replay_evidence = featurize_race(HistoryBuilder(), race, contaminated)
    np.testing.assert_array_equal(original, replay)
    assert original_evidence == replay_evidence


def test_learning_refresh_skips_feature_build_when_official_dates_are_sparse(db, monkeypatch):
    monkeypatch.setattr(train, "build_dataset", lambda *_: pytest.fail("The cohort cannot qualify"))
    result = train.refresh(db)
    assert result["status"] == "insufficient_data"
    assert result["official_races"] == 0
    assert result["official_race_days"] == 0
    assert result["race_days_required"] == train.MIN_RACE_DAYS
