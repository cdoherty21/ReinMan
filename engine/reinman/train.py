"""Continuous learning: train candidates, validate out-of-sample, retain or reject.

Chronological protocol (no shuffling, no look-ahead):
    train  : races before  T_valid
    valid  : races in [T_valid, T_test)  — early stopping, blend weights, λ fit
    test   : races in [T_test, end]      — untouched until the promotion decision
Accuracy screening requires lower mean log loss on the same test races, a
paired bootstrap 95% interval excluding zero, and non-inferior calibration.
The profitability-first production policy retains accuracy-qualified candidates in
shadow mode rather than changing the official champion without prospective profit
evidence. Every decision is written to the append-only model_events audit trail.
"""
from __future__ import annotations

import logging
import math

import numpy as np

from .config import POLICY
from .db import Database
from .features import RaceSample, build_dataset
from .models import Ensemble, ExplodedLogit, GBMScorer, load_model
from .probability import DEFAULT_LAMBDAS, fit_lambdas, odds_array
from .registry import champion, log_event, new_version, promote, register, reject, roll_back

log = logging.getLogger("reinman.train")


def market_odds(s: RaceSample) -> np.ndarray | None:
    # Historical runner rows may contain closing odds updated after the race.
    # Morning lines are the reproducible pre-race market input.
    ml = odds_array(s.runners, "ml_odds")
    return ml if np.all(np.isfinite(ml)) else None


def win_log_loss(probabilities, winners):
    """Cross-entropy against a unit outcome divided evenly among dead-heat winners."""
    return float(-np.log(np.clip(probabilities[winners], 1e-12, 1.0)).mean())


def evaluate(model, samples: list[RaceSample]) -> dict:
    return evaluate_predictions((sample, model.predict(sample.X, market_odds(sample))[0]) for sample in samples)


def evaluate_predictions(predictions) -> dict:
    lls, briers, reciprocal_ranks = [], [], []
    hits = top_three = 0
    ece_acc = np.zeros((10, 3))
    for s, p in predictions:
        win = (s.finish == 1).astype(float)
        if win.sum() == 0:
            continue
        lls.append(win_log_loss(p, win.astype(bool)))
        briers.append(float(((p - win / win.sum()) ** 2).sum()))
        order = np.argsort(-p, kind="stable")
        winner_rank = int(np.flatnonzero(win[order])[0]) + 1
        hits += int(winner_rank == 1)
        top_three += int(winner_rank <= 3)
        reciprocal_ranks.append(1.0 / winner_rank)
        for pi, wi in zip(p, win / win.sum()):
            b = min(9, int(pi * 10))
            ece_acc[b] += (pi, wi, 1)
    n = len(lls)
    ece = float(sum(abs(a[0] - a[1]) for a in ece_acc if a[2]) / max(1, ece_acc[:, 2].sum()))
    return {"races": n, "log_loss": float(np.mean(lls)) if n else None, "brier": float(np.mean(briers)) if n else None,
            "top_pick_win_pct": hits / n if n else None, "top_three_win_pct": top_three / n if n else None,
            "mean_reciprocal_rank": float(np.mean(reciprocal_ranks)) if n else None,
            "ece": ece if n else None, "per_race_ll": lls}


def paired_bootstrap(a: list[float], b: list[float], n_boot: int = 2000, seed: int = 11) -> tuple[float, float, float]:
    d = np.array(a) - np.array(b)
    rng = np.random.default_rng(seed)
    means = [float(d[rng.integers(0, len(d), len(d))].mean()) for _ in range(n_boot)]
    return float(d.mean()), float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def paired_date_bootstrap(a, b, dates, n_boot=2000, seed=11):
    """Resample whole race dates so same-day races stay together."""
    if len(a) != len(b) or len(a) != len(dates) or not dates:
        raise ValueError("Paired evaluation must cover the same races")
    by_date = {}
    for x, y, day in zip(a, b, dates):
        by_date.setdefault(day, []).append(x - y)
    sums = np.array([sum(group) for group in by_date.values()])
    sizes = np.array([len(group) for group in by_date.values()])
    draws = np.random.default_rng(seed).integers(len(sums), size=(n_boot, len(sums)))
    means = sums[draws].sum(axis=1) / sizes[draws].sum(axis=1)
    return float(sums.sum() / sizes.sum()), *map(float, np.percentile(means, [2.5, 97.5]))


def split(samples: list[RaceSample], valid_frac=0.15, test_frac=0.15):
    dates = sorted({s.race_date for s in samples})
    if len(dates) < 10:
        raise ValueError("not enough race dates for a chronological split")
    n = len(samples)
    i_test = int(n * (1 - test_frac))
    i_valid = int(n * (1 - test_frac - valid_frac))
    # snap to date boundaries so no date straddles two sets
    d_test, d_valid = samples[i_test].race_date, samples[i_valid].race_date
    train = [s for s in samples if s.race_date < d_valid]
    valid = [s for s in samples if d_valid <= s.race_date < d_test]
    test = [s for s in samples if s.race_date >= d_test]
    return train, valid, test


def fit_candidate(train: list[RaceSample], valid: list[RaceSample]) -> tuple[Ensemble, dict]:
    Xs, fs = [s.X for s in train], [s.finish for s in train]
    Xv, fv = [s.X for s in valid], [s.finish for s in valid]
    # Begin learning with a heavily regularized, lower-variance model. Add
    # nonlinear trees only when the training set is large enough.
    early = len(train) < 1500
    logit = ExplodedLogit(l2=0.05 if early else 1e-3).fit(Xs, fs)
    gbm = None if early else GBMScorer().fit(Xs, fs, Xv, fv)
    ens = Ensemble(logit, gbm).fit_blend(Xv, fv, [market_odds(s) for s in valid])
    lam_samples = []
    for s in train[-3000:] + valid:
        p, _ = ens.predict(s.X, market_odds(s))
        order = [int(i) for i in np.argsort(s.finish) if np.isfinite(s.finish[i])][:3]
        if len(order) == 3 and s.finish[order[0]] == 1:
            lam_samples.append((p, order))
    lambdas = fit_lambdas(lam_samples) if lam_samples else DEFAULT_LAMBDAS
    artifact = ens.to_json()
    artifact["lambdas"] = list(lambdas)
    return ens, artifact


MIN_ROLLBACK_RACES = 100
MIN_ROLLBACK_DAYS = 3
MIN_ROLLBACK_LOG_LOSS_GAIN = 0.01
MIN_TEST_DAYS = 3
MIN_RACE_DAYS = 10  # spread over enough days that the test set is not one afternoon


def training_thresholds() -> tuple[int, int, int]:
    min_train = min(POLICY.min_train_races, 200)
    min_holdout = min(POLICY.min_valid_races, 50)
    required = max(math.ceil(min_train / .70), math.ceil(min_holdout / .15))
    return min_train, min_holdout, required


def refresh(db: Database) -> dict:
    """Skip the historical feature build if even all official cards fall short."""
    _, _, required = training_thresholds()
    coverage = db.one("""
        SELECT COUNT(*) AS official_races, COUNT(DISTINCT race_date) AS official_race_days
          FROM races WHERE status='official' AND is_cancelled=0
    """)
    if coverage["official_races"] >= required and coverage["official_race_days"] >= MIN_RACE_DAYS:
        return train_and_maybe_promote(db)
    return {"status": "insufficient_data", **coverage, "required": required,
            "race_days_required": MIN_RACE_DAYS}

def train_and_maybe_promote(db: Database, end: str | None = None, force_register: bool = False,
                            *, allow_accuracy_promotion: bool = False) -> dict:
    """Fit and evaluate forward-only challengers.

    Routine training is shadow-only under the profitability-first policy.
    An accuracy/calibration win is not evidence of net pari-mutuel profit.
    The explicit legacy accuracy-only switch is retained for controlled tests;
    the scheduled/manual CLI never enables it.
    """
    samples = build_dataset(db, end=end)
    min_train, min_holdout, required = training_thresholds()
    days = len({s.race_date for s in samples})
    readiness = {"races": len(samples), "required": required, "race_days": days,
                 "race_days_required": MIN_RACE_DAYS,
                 "runner_starts": sum(len(s.runners) for s in samples)}
    if len(samples) < required or days < MIN_RACE_DAYS:
        msg = {"status": "insufficient_data", **readiness}
        log_event(db, None, "training_skipped", msg)
        return msg
    train, valid, test = split(samples)
    if len(train) < min_train or min(len(valid), len(test)) < min_holdout:
        msg = {"status": "insufficient_data", **readiness,
               "train_races": len(train), "valid_races": len(valid), "test_races": len(test)}
        log_event(db, None, "training_skipped", msg)
        return msg
    # Registered candidates consumed their test set even if a later promotion
    # write failed. The canonical window also covers models from older releases.
    previous_test_end = db.scalar(
        "SELECT MAX(substr(train_window, -10)) FROM models "
        "WHERE kind='ensemble' AND train_window GLOB '*; test ????-??-??..????-??-??'"
    )
    fresh_test = [sample for sample in test if previous_test_end is None or sample.race_date > previous_test_end]
    fresh_days = {sample.race_date for sample in fresh_test}
    if len(fresh_test) < min_holdout or len(fresh_days) < MIN_TEST_DAYS:
        msg = {"status": "awaiting_fresh_test", **readiness, "previous_test_end": previous_test_end,
               "fresh_test_races": len(fresh_test), "fresh_test_required": min_holdout,
               "fresh_test_days": len(fresh_days), "fresh_test_days_required": MIN_TEST_DAYS}
        log_event(db, None, "training_skipped", msg)
        return msg
    test = fresh_test
    cand, artifact = fit_candidate(train, valid)
    champ_version, champ_model, _ = champion(db)
    cm = evaluate(cand, test)
    hm = evaluate(champ_model, test)
    diff, lo, hi = paired_date_bootstrap(
        cm["per_race_ll"], hm["per_race_ll"], [sample.race_date for sample in test])
    window = f"train {train[0].race_date}..{train[-1].race_date}; valid {valid[0].race_date}..{valid[-1].race_date}; " \
             f"test {test[0].race_date}..{test[-1].race_date}"
    metrics = {k: v for k, v in cm.items() if k != "per_race_ll"}
    metrics.update(champion_version=champ_version,
                   champion_metrics={k: v for k, v in hm.items() if k != "per_race_ll"},
                   ll_diff=diff, ll_diff_ci=[lo, hi], train_races=len(train), valid_races=len(valid),
                   test_races=len(test), policy=POLICY.to_dict(),
                   logit_coefficients=dict(zip(artifact["logit"]["features"], artifact["logit"]["beta"])),
                   feature_importance=_importance(cand), learning_stage="regularized_logit" if cand.gbm is None else "ensemble")
    version = new_version("ensemble")
    register(db, version, "ensemble", artifact, metrics, window)
    evidence = {**readiness, "ll_diff": diff, "ci": [lo, hi], "ece_candidate": cm["ece"], "ece_champion": hm["ece"],
                "test_races": len(test), "test_days": len(fresh_days), "bootstrap_unit": "race_date"}
    if hi < 0 and cm["ece"] <= hm["ece"] + 0.01:
        if not allow_accuracy_promotion:
            status = "promotion_deferred"
            evidence["promotion_reason"] = "accuracy passed; prospective profitability evidence and review required"
            log_event(db, version, status, {**evidence, "expected_champion": champ_version})
        elif promote(db, version, evidence, expected_champion=champ_version):
            status = "promoted"
        else:
            status = "promotion_deferred"
            log_event(db, version, status, {**evidence, "expected_champion": champ_version})
    else:
        reject(db, version, evidence)
        status = "rejected"
        restored = evaluate_rollback(db, champ_version, hm, test) if allow_accuracy_promotion else None
        if restored:
            return {"status": "rolled_back", "version": version, "restored_version": restored, **evidence}
    return {"status": status, "version": version, **evidence}


def evaluate_rollback(db: Database, current: str, current_metrics: dict, test: list[RaceSample]) -> str | None:
    """Compare the last retired champion on the fresh holdout after candidate rejection."""
    if len(test) < MIN_ROLLBACK_RACES or len({sample.race_date for sample in test}) < MIN_ROLLBACK_DAYS:
        return None
    previous = db.one(
        """SELECT m.model_version, m.artifact FROM model_events e
           JOIN models m ON m.model_version=e.model_version
           WHERE e.event='retired' AND m.status='retired'
             AND json_extract(e.details, '$.replaced_by')=?
           ORDER BY e.id DESC LIMIT 1""",
        [current],
    )
    if previous is None:
        return None
    restored = evaluate(load_model(previous["artifact"]), test)
    diff, lo, hi = paired_date_bootstrap(
        restored["per_race_ll"], current_metrics["per_race_ll"], [sample.race_date for sample in test])
    if hi >= -MIN_ROLLBACK_LOG_LOSS_GAIN or restored["ece"] > current_metrics["ece"] + 0.01:
        return None
    evidence = {"replaced_version": current, "ll_diff": diff, "ci": [lo, hi],
                "ece_restored": restored["ece"], "ece_champion": current_metrics["ece"],
                "test_races": len(test), "first_test_date": test[0].race_date, "last_test_date": test[-1].race_date}
    restored_version = previous["model_version"]
    return restored_version if roll_back(db, restored_version, evidence, current) else None


def _importance(ens: Ensemble) -> dict:
    from .features import FEATURES
    if ens.gbm is None:
        return {}
    gains = ens.gbm.booster.feature_importance("gain")
    names = FEATURES + [f"rel_{f}" for f in FEATURES]
    tot = gains.sum() or 1.0
    pairs = sorted(zip(names, gains / tot), key=lambda x: -x[1])[:25]
    return {k: float(v) for k, v in pairs}

