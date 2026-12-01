"""Seeded pace sensitivity scenarios for pre-post prediction snapshots."""
from __future__ import annotations

import numpy as np

from .probability import _seed, simulate

SCENARIO_VERSION = 1
SIMULATIONS = 4096


def scenarios(probabilities, programs, early_calls, key, lambdas):
    """Resample each observed running style, then test two shared pace assumptions.

    The finish scenarios use fixed, illustrative utility shifts. These are
    sensitivity tests around the recorded model, and never feed rankings or wagers.
    """
    valid = {i: [float(x) for x in calls if np.isfinite(x) and 0 < x <= 1]
             for i, calls in enumerate(early_calls)}
    valid = {i: calls for i, calls in valid.items() if calls}
    n = len(programs)
    if len(valid) < max(3, (n + 1) // 2):
        return None

    rng = np.random.default_rng(_seed(f"{key}:pace:{SCENARIO_VERSION}"))
    early = np.column_stack([rng.choice(calls, SIMULATIONS) for calls in valid.values()])
    # These are relative historical call positions, so gaps and ties are possible.
    runners = [{"program_number": programs[i], "calls": len(valid[i]),
                "early_position": round(float(early[:, col].mean()), 3),
                "front_third_rate": round(float((early[:, col] < 0.34).mean()), 3)}
               for col, i in enumerate(valid)]
    result = {"version": SCENARIO_VERSION, "simulations": SIMULATIONS, "field_size": n,
              "runners": sorted(runners, key=lambda row: row["early_position"])}
    if len(valid) < n:
        return result

    early_style = 1 - 2 * np.asarray([np.mean(calls) for calls in valid.values()])
    result["scenarios"] = {}
    for label, direction in (("slow", 1), ("hot", -1)):
        adjusted = probabilities * np.exp(0.35 * direction * early_style)
        adjusted /= adjusted.sum()
        orders = simulate(adjusted, SIMULATIONS, f"{key}:pace:finish", lambdas)
        finish = np.argsort(orders, axis=1) + 1
        # The same scenario affects every runner. Each simulated finish order is a permutation.
        pair, freq = np.unique(orders[:, :2], axis=0, return_counts=True)
        first, second = pair[np.argmax(freq)]
        result["scenarios"][label] = {
            "runners": {program: {"win": float((finish[:, i] == 1).mean()),
                                  "place": float((finish[:, i] <= 2).mean()),
                                  "show": float((finish[:, i] <= 3).mean()),
                                  "expected_finish": round(float(finish[:, i].mean()), 2)}
                        for i, program in enumerate(programs)},
            "most_frequent_exacta": [programs[first], programs[second]],
            "exacta_frequency": round(float(freq.max() / SIMULATIONS), 4),
        }
    return result
