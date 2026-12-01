from types import SimpleNamespace

import numpy as np
import pytest

from reinman import intelligence_audit, postrace, track_intelligence
from reinman.features import FEATURES, RaceSample
from reinman.models import MarketBaseline
from reinman.pace import scenarios
from reinman.probability import DEFAULT_LAMBDAS, ordered_prob, position_matrix
from reinman.specialists import SpecialistChallenger, dataset_digest
from reinman.train import paired_date_bootstrap


def test_specialist_trains_and_serializes_only_supported_groups():
    rng = np.random.default_rng(42)

    def sample(index):
        X = np.full((4, len(FEATURES)), np.nan)
        speeds = rng.normal(size=4)
        X[:, FEATURES.index("pp_last_speed")] = speeds
        X[:, FEATURES.index("has_ml")] = 0
        runners = [{"program_number": str(i), "ml_odds": None} for i in range(4)]
        finish = np.argsort(np.argsort(-speeds)) + 1
        return RaceSample(str(index), "2026-01-01", "AQU", {"surface": "D"}, runners, X, [], finish)

    samples = [sample(i) for i in range(130)]
    model = SpecialistChallenger.fit(MarketBaseline(), samples[:65], samples[65:125])
    assert list(model.experts) == ["speed_pace"]
    assert "surface=D" in model.context_names
    restored = SpecialistChallenger.from_artifact(model.artifact())
    for race in samples[125:]:
        p = model.predict_sample(race)
        assert p.sum() == pytest.approx(1)
        assert p.argmax() == race.finish.argmin()
        np.testing.assert_allclose(restored.predict_sample(race), p)
    assert dataset_digest(samples) != dataset_digest(samples[:-1])


def test_date_bootstrap_accounts_for_correlated_races():
    mean, low, high = paired_date_bootstrap([0, 0, 0, 2, 2, 2], [1] * 6, ["day1"] * 3 + ["day2"] * 3)
    assert (mean, low, high) == (0.0, -1.0, 1.0)


def test_pace_is_seeded_and_partial_evidence_does_not_rank_missing_runners():
    arguments = (np.array([0.4, 0.3, 0.2, 0.1]), list("1234"), [[.1, .4], [.4], [.6], [.8]])
    result = scenarios(*arguments, "race", DEFAULT_LAMBDAS)
    assert result == scenarios(*arguments, "race", DEFAULT_LAMBDAS)
    for scenario in result["scenarios"].values():
        runners = list(scenario["runners"].values())
        assert sum(r["win"] for r in runners) == 1
        assert sum(r["place"] for r in runners) == 2
        assert sum(r["show"] for r in runners) == 3
        assert all(r["win"] <= r["place"] <= r["show"] for r in runners)
    partial = scenarios(*arguments[:2], [[.1], [], [.6], [.8]], "race", DEFAULT_LAMBDAS)
    assert "scenarios" not in partial
    assert len(partial["runners"]) == 3


def test_exact_position_mass_matches_the_order_probabilities():
    p = np.array([.99, .00999, .00001])
    X = position_matrix(p)
    assert X[0, 0] == pytest.approx(.99)
    assert X[2, 2] == pytest.approx(ordered_prob(p, (0, 1, 2)) + ordered_prob(p, (1, 0, 2)))
    assert X.sum(axis=0) == pytest.approx([1, 1, 1])


def test_new_grades_distinguish_official_horses_with_coupled_programs():
    runners = [
        {"program_number": p, "horse_name": n, "rank": i + 1, "win_prob": prob, "market_prob": 1/3,
         "place_prob": .7, "show_prob": 1, "exp_finish": 2.0}
        for i, (p, n, prob) in enumerate(zip(["1", "1A", "2"], ["Alpha", "Beta", "Gamma"], [.4, .3, .3]))
    ]
    official = [{"program_number": r["program_number"], "horse_name": r["horse_name"], "finish_position": finish}
                for r, finish in zip(runners, [2, 1, 1])]
    result = SimpleNamespace(fin=official, scratched_programs=set())
    prediction = {"top1": "1", "data_notes": {"post_positions": {"1": 1, "1A": 2, "2": 3},
                                                "model_components": {"logit": {"1": .2, "1A": .4, "2": .4}}}}
    grade = postrace.evaluate(prediction, runners, result)
    assert grade["top_pick"]["finish"] == 2
    assert grade["win_log_loss"] == pytest.approx(-np.log(.3))
    assert grade["component_scores"]["logit"]["log_loss"] == pytest.approx(-np.log(.4))
    assert grade["market_adjusted_posts"]["Middle"] == pytest.approx([.5, 1/3])
    result.fin[1]["horse_name"] = "Replacement"
    assert not postrace.evaluate(prediction, runners, result)["complete_field"]


def test_track_profile_separates_latest_card_and_flags_small_samples():
    race = {"race_number": 1, "race_date": "2026-01-01", "surface": "D", "distance_yards": 1320}
    observed = {"market_adjusted_posts": {"Inside": [1, .4]}}
    profile = track_intelligence.summarize([(race, observed), ({**race, "race_date": "2026-01-02"}, observed)])
    assert profile["historical"][0]["races"] == 1
    assert profile["historical"][0]["difference_ci"] is None
    assert len(profile["latest_card"]) == 1
    assert 0 < profile["latest_card"][0]["estimates"]["Inside"] < .1


def test_audit_reports_only_aggregates_and_writes_no_rows(db):
    before = db.rows_written
    report = intelligence_audit.report(db)
    assert report["champion"][0]["model_version"] == "v0-market-baseline"
    assert report["locked_prediction_baseline"] == []
    assert db.rows_written == before
