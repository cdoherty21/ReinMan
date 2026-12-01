"""Walk-forward challenger. The registered production model is independent of this experiment."""
from __future__ import annotations

import hashlib
import json
from collections import Counter

import numpy as np

from .features import FEATURES
from .models.core import Standardizer, _top_k_orders, fit_conditional_logit, market_logp, race_softmax
from .train import market_odds

VERSION = "specialists-v1"
MIN_RACES = 50
GROUPS = {
    "speed_pace": ("pp_last_speed", "pp_best_speed3", "pp_early_pos", "pp_pace_adv",
                   "profile_position_gain", "beyer_latest", "rm_speed_last", "rm_early_avg3", "rm_late_avg3"),
    "form_fitness": ("h_win_rate", "h_last3_itm", "h_days_log", "h_surface_itm", "h_dist_itm",
                     "h_offtrack_itm", "class_change", "weight_change", "equip_change", "first_lasix",
                     "pp_works_30d", "pp_best_work_pct", "pp_last_trouble"),
    "pedigree": ("sire_surface_win", "sire_dist_win", "sire_offtrack_win", "dam_surface_win",
                 "damsire_dist_win", "damsire_surface_win"),
    "connections": ("j_win", "j_win_30d", "j_track_win", "j_surface_win", "j_change_delta",
                    "t_win", "t_win_30d", "t_track_win", "t_layoff_win", "t_debut_win", "jt_win",
                    "trainer_change", "trainer_snapshot_win", "jockey_snapshot_win"),
    "track_bias": ("post_rel", "post_bias"),
}


def dataset_digest(samples) -> str:
    """Hash the effective training inputs, runner alignment and outcomes without exporting rows."""
    digest = hashlib.sha256()
    digest.update(json.dumps([VERSION, FEATURES]).encode())
    for sample in samples:
        digest.update(json.dumps([sample.race_id, sample.race_date, sample.track_id,
                                  sample.race.get("surface"), sample.race.get("race_class"),
                                  sample.race.get("track_condition"), sample.race.get("weather_desc"),
                                  sample.race.get("distance_yards"),
                                  [runner["program_number"] for runner in sample.runners]]).encode())
        for array in (sample.X, market_odds(sample), sample.finish):
            if array is None:
                digest.update(b"missing")
            else:
                values = np.asarray(array, dtype="<f8")
                digest.update(np.where(np.isnan(values), np.nan, values).tobytes())
    return digest.hexdigest()


def _contexts(sample):
    race = sample.race
    yards = race.get("distance_yards")
    raw = {
        "track": sample.track_id, "surface": race.get("surface"), "class": race.get("race_class"),
        "condition": race.get("track_condition"), "weather": race.get("weather_desc"),
        "distance": ("sprint" if yards < 1760 else "route") if yards else None,
        "field": "small" if len(sample.X) <= 6 else "large" if len(sample.X) >= 10 else "medium",
    }
    return tuple(f"{key}={value}" for key, value in raw.items() if value)


class SpecialistChallenger:
    def __init__(self, reference, experts, context_names=(), weights=None):
        self.reference = reference
        self.experts = experts
        self.context_names = tuple(context_names)
        self.weights = weights

    @staticmethod
    def _reference_offset(reference, X, odds):
        baseline, _ = reference.predict(X, odds)
        return np.log(np.clip(baseline, 1e-12, 1.0))

    def components(self, X, odds):
        scores = {}
        for name, (standardizer, beta) in self.experts.items():
            values = X[:, standardizer.cols]
            # A column must distinguish at least two observed runners to contribute.
            observed = np.isfinite(values)
            comparable = observed.sum(axis=0) >= 2
            if comparable.any():
                utility = standardizer.transform(X)[:, comparable] @ beta[comparable]
                # Missing runners contribute zero utility. Sparse fields shrink the expert toward uniform.
                scores[name] = utility * float(observed[:, comparable].any(axis=1).mean())
        market = market_logp(odds)
        if market is not None:
            scores["market"] = market - market.mean()
        return scores

    def _design(self, sample):
        scores = self.components(sample.X, market_odds(sample))
        zero = np.zeros(len(sample.X))
        base = np.column_stack([scores.get(name, zero) for name in (*self.experts, "market")])
        contexts = set(_contexts(sample))
        if self.context_names:
            # Context adjustments are shrunk more strongly than the global adjustments.
            return np.hstack([base, *(base * 0.25 if key in contexts else np.zeros_like(base)
                                      for key in self.context_names)])
        return base

    def predict_sample(self, sample):
        offset = self._reference_offset(self.reference, sample.X, market_odds(sample))
        return race_softmax(offset + self._design(sample) @ self.weights)

    def artifact(self):
        return {
            "version": VERSION, "features": FEATURES, "contexts": list(self.context_names),
            "reference": self.reference.to_json(),
            "experts": {key: {"standardizer": std.to_json(), "beta": beta.tolist()}
                        for key, (std, beta) in self.experts.items()},
            "weights": self.weights.tolist(),
        }

    @classmethod
    def from_artifact(cls, artifact):
        from .models import load_model
        if artifact["version"] != VERSION or artifact["features"] != FEATURES:
            raise ValueError("Incompatible specialist feature definitions")
        experts = {key: (Standardizer.from_json(values["standardizer"]), np.array(values["beta"]))
                   for key, values in artifact["experts"].items()}
        return cls(load_model(artifact["reference"]), experts, artifact["contexts"], np.array(artifact["weights"]))

    @classmethod
    def fit(cls, reference, training, validation):
        experts = {}
        if len(validation) < MIN_RACES:
            return None
        for name, features in GROUPS.items():
            cols = [FEATURES.index(feature) for feature in features]
            comparable = [s for s in training if (np.isfinite(s.X[:, cols]).sum(axis=0) >= 2).any()]
            if len(comparable) < MIN_RACES:
                continue
            std = Standardizer(cols).fit([s.X for s in comparable])
            orders = [_top_k_orders(s.finish, 1) if np.count_nonzero(s.finish == 1) == 1 else []
                      for s in comparable]
            if sum(bool(order) for order in orders) < MIN_RACES:
                continue
            experts[name] = (std, fit_conditional_logit([std.transform(s.X) for s in comparable], orders, 0.05))
        if not experts:
            return None
        validation = [s for s in validation if np.count_nonzero(s.finish == 1) == 1]
        if len(validation) < MIN_RACES:
            return None
        counts = Counter(key for sample in validation for key in _contexts(sample))
        # Cap the design matrix as the number of supported tracks grows.
        keys = sorted(counts, key=lambda key: (-counts[key], key))
        model = cls(reference, experts, [key for key in keys[:24] if counts[key] >= MIN_RACES])
        model.weights = fit_conditional_logit(
            [model._design(s) for s in validation], [_top_k_orders(s.finish, 1) for s in validation], 0.05,
            offsets=[model._reference_offset(reference, s.X, market_odds(s)) for s in validation],
        )
        return model
