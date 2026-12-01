"""Historical walk-forward backtesting.

For each calendar month M: fit on every race before M (validation = the most recent
15% of that history), then predict M blind. Features are point-in-time, so the
model never sees a result before predicting it. Betting simulations use only odds
knowable before the race (the morning line) for decisions; payouts are official.
A separate line uses complete, matched result-chart closing prices. These quotes
are only observable after betting closes.
"""
from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np

from .config import POLICY
from .db import Database
from .features import build_dataset
from .grading import entry
from .models import MarketBaseline
from .probability import odds_array
from .train import evaluate_predictions, fit_candidate, market_odds, win_log_loss


def _payoffs(db: Database) -> dict:
    out = defaultdict(dict)
    for r in db.query("SELECT race_id, program_number, win_payoff FROM result_finishers WHERE win_payoff IS NOT NULL"):
        if r["program_number"]:
            out[r["race_id"]][entry(r["program_number"])] = float(r["win_payoff"])
    return out


def run(db: Database, start_month: str | None = None, min_train: int = 1000, *, specialists: bool = False, checkpoint_dir=None) -> dict:
    samples = build_dataset(db)
    if not samples:
        return {"status": "no data"}
    pay = _payoffs(db)
    months = sorted({s.race_date[:7] for s in samples})
    agg = defaultdict(list)
    bets = defaultdict(lambda: {"n": 0, "unpriced": 0, "wagered": 0.0, "returned": 0.0})
    folds = []
    paired_predictions = []
    paired_bets = {
        "reference": {"n": 0, "unpriced": 0, "wagered": 0.0, "returned": 0.0},
        "challenger": {"n": 0, "unpriced": 0, "wagered": 0.0, "returned": 0.0},
    }
    for m in months:
        if start_month and m < start_month:
            continue
        hist = [s for s in samples if s.race_date[:7] < m]
        test = [s for s in samples if s.race_date[:7] == m]
        if len(hist) < min_train or not test:
            continue
        cut = hist[int(len(hist) * 0.85)].race_date
        train = [s for s in hist if s.race_date < cut]
        valid = [s for s in hist if s.race_date >= cut]
        if not train or not valid:
            continue  # all training races on one date cannot produce a distinct validation set
        model, _ = fit_candidate(train, valid)
        challenger = None
        if specialists:
            from .specialists import SpecialistChallenger, VERSION, dataset_digest
            challenger = SpecialistChallenger.fit(model, train, valid)
        base = MarketBaseline()
        fold = {"month": m, "train": len(train), "test": len(test)}
        for s in test:
            win = s.finish == 1
            progs = [entry(r["program_number"]) for r in s.runners]
            winners = {prog for prog, won in zip(progs, win) if won}
            ml = odds_array(s.runners, "ml_odds")
            close = s.closing_odds
            p, _ = model.predict(s.X, market_odds(s))
            pb, _ = base.predict(s.X, market_odds(s))
            if challenger is not None:
                shadow = challenger.predict_sample(s)
                paired_predictions.append((s, p, shadow))
                for name, probabilities in (("reference", p), ("challenger", shadow)):
                    _bet(paired_bets[name], progs[int(np.argmax(probabilities))], pay.get(s.race_id, {}), winners)
            agg["ll_model"].append(win_log_loss(p, win))
            agg["ll_ml"].append(win_log_loss(pb, win))
            agg["top_model"].append(float(win[int(np.argmax(p))]))
            if np.all(np.isfinite(ml)):
                agg["top_ml_fav"].append(float(win[int(np.argmin(ml))]))
            if close is not None:
                pc = 1 / (close + 1)
                pc /= pc.sum()
                agg["ll_close"].append(win_log_loss(pc, win))
                agg["ll_model_paired_close"].append(agg["ll_model"][-1])
                agg["top_close_fav"].append(float(win[int(np.argmin(close))]))
            payoffs = pay.get(s.race_id, {})
            i = int(np.argmax(p))
            _bet(bets["top_pick_flat"], progs[i], payoffs, winners)
            for j in range(len(p)):
                if np.isfinite(ml[j]) and p[j] >= POLICY.win_min_prob and ml[j] <= POLICY.win_max_odds \
                        and p[j] * (ml[j] + 1) - 1 >= POLICY.win_min_edge_ml:
                    _bet(bets["value_vs_morning_line"], progs[j], payoffs, winners)
                if close is not None and p[j] >= POLICY.win_min_prob and close[j] <= POLICY.win_max_odds \
                        and p[j] * (close[j] + 1) - 1 >= POLICY.win_min_edge_live:
                    _bet(bets["value_at_closing_odds_unattainable"], progs[j], payoffs, winners)
        if challenger is not None:
            fold["specialists"] = {
                "version": VERSION, "fit": dataset_digest(train), "validation": dataset_digest(valid),
                "test": dataset_digest(test), "components": [*challenger.experts, "market"],
                "reference": _metrics((s, p) for s, p, _ in paired_predictions[-len(test):]),
                "challenger": _metrics((s, c) for s, _, c in paired_predictions[-len(test):]),
            }
            if checkpoint_dir is not None:
                payload = json.dumps({"artifact": challenger.artifact(), "evaluation": fold["specialists"]}).encode()
                digest = hashlib.sha256(payload).hexdigest()
                checkpoint = checkpoint_dir / f"{VERSION}-{m}-{digest[:16]}.json"
                if not checkpoint.exists():
                    with NamedTemporaryFile(dir=checkpoint_dir, delete=False) as pending:
                        pending.write(payload)
                        temp = Path(pending.name)
                    temp.replace(checkpoint)
        folds.append(fold)
    mean = {k: (float(np.mean(v)) if v else None) for k, v in agg.items()}
    for b in (*bets.values(), *paired_bets.values()):
        b["roi"] = (b["returned"] - b["wagered"]) / b["wagered"] if b["wagered"] else None
    metrics = {"folds": folds, "races": len(agg["ll_model"]), "mean": mean, "bets": dict(bets),
               "policy": POLICY.to_dict(), "closing_odds_source": "matched_result_chart"}
    if specialists:
        metrics["status"] = "evaluated" if paired_predictions else "insufficient_chronological_history"
        by_context = defaultdict(list)
        from .specialists import _contexts
        for row in paired_predictions:
            for key in _contexts(row[0]):
                by_context[key].append(row)
        metrics["specialists"] = {
            "evaluation": "historical reconstruction", "paired_races": len(paired_predictions),
            "hypothetical_top_pick_returns": paired_bets,
            "reference": _metrics((s, p) for s, p, _ in paired_predictions),
            "challenger": _metrics((s, c) for s, _, c in paired_predictions),
            "by_context": {key: {"reference": _metrics((s, p) for s, p, _ in rows),
                                 "challenger": _metrics((s, c) for s, _, c in rows)}
                           for key, rows in sorted(by_context.items()) if len(rows) >= 25},
        }
    elif folds:
        db.insert("backtests", {"model_kind": "ensemble-walk-forward",
                                "test_window": f"{folds[0]['month']}..{folds[-1]['month']}",
                                "metrics": json.dumps(metrics)})
    return metrics


def _metrics(predictions):
    metrics = evaluate_predictions(predictions)
    del metrics["per_race_ll"]
    return metrics


def _bet(acc: dict, prog: str, payoffs: dict, winners: set[str]) -> None:
    if prog in winners and prog not in payoffs:
        acc["unpriced"] += 1
        return
    acc["n"] += 1
    acc["wagered"] += 2.0
    acc["returned"] += payoffs.get(prog, 0.0)
