"""Diagnostics from the exact locked runner identities and official finishes."""
from __future__ import annotations

import json
import math

from .ingest import result_name_key


def evaluate(prediction, runners, result):
    official = {row["program_number"]: row for row in result.fin}
    starts = []
    unresolved = 0
    for runner in runners:
        program = runner["program_number"]
        row = official.get(program)
        if (row and result_name_key(row["horse_name"]) == result_name_key(runner["horse_name"])
                and result_name_key(row["horse_name"])):
            starts.append((runner, row["finish_position"]))
        elif row or program not in result.scratched_programs:
            unresolved += 1
    if not starts:
        return None
    eligible_winners = sum(finish == 1 for _, finish in starts)
    winner_count = sum(row["finish_position"] == 1 for row in official.values())
    complete = (
        not unresolved and len(starts) == len(official) == len(result.fin)
        and eligible_winners == winner_count and eligible_winners > 0
    )
    out = {"matched_runners": len(starts), "unresolved_runners": unresolved, "complete_field": complete}
    by_program = {runner["program_number"]: (runner, finish) for runner, finish in starts}
    if prediction["top1"] in by_program:
        pick, actual = by_program[prediction["top1"]]
        out["top_pick"] = {"expected_finish": pick["exp_finish"], "finish": actual}
    if complete:
        raw = prediction.get("data_notes")
        try:
            notes = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError:
            notes = {}
        notes = notes if isinstance(notes, dict) else {}
        if len(starts) == len(runners):
            out["mean_finish_error"] = sum(abs(r["exp_finish"] - pos) for r, pos in starts) / len(starts)
            for rank, key in ((2, "place"), (3, "show")):
                out[f"{key}_brier"] = sum((r[f"{key}_prob"] - (pos <= rank)) ** 2 for r, pos in starts) / len(starts)
        model = race_score(starts, [r["win_prob"] for r, _ in starts])
        if model is not None:
            out["win_log_loss"], out["win_brier"] = model
        market = race_score(starts, [r.get("market_prob") for r, _ in starts])
        if market is not None:
            out["market_log_loss"], out["market_brier"] = market
            if len(starts) == len(runners):
                post = _post_groups(notes, starts)
                if post:
                    out["market_adjusted_posts"] = post
        component_scores = {}
        components = notes.get("model_components")
        if isinstance(components, dict):
            for label, probabilities in components.items():
                if isinstance(probabilities, dict):
                    values = [probabilities.get(runner["program_number"]) for runner, _ in starts]
                    score = race_score(starts, values)
                    if score is not None:
                        component_scores[label] = {"log_loss": score[0], "brier": score[1]}
        if component_scores:
            out["component_scores"] = component_scores
        # These observations describe the miss. They do not attribute a cause.
        observations = []
        if prediction["top1"] not in by_program:
            observations.append("top_pick_scratched")
        elif by_program[prediction["top1"]][1] > 3:
            observations.append("top_pick_outside_top_three")
        if all(r["rank"] > 3 for r, pos in starts if pos == 1):
            observations.append("winner_outside_top_three")
        if market is not None and model is not None and market[0] < model[0]:
            observations.append("market_assigned_winner_more_probability")
        out["observations"] = observations
    return out


def race_score(starts, values):
    winners = sum(pos == 1 for _, pos in starts)
    if any(not isinstance(value, (float, int)) or not math.isfinite(value) or value < 0 for value in values) or not sum(values) or not winners:
        return None
    total = sum(values)
    target = [float(pos == 1) / winners for _, pos in starts]
    probs = [value / total for value in values]
    loss = -sum(y * math.log(max(p, 1e-12)) for p, y in zip(probs, target))
    return loss, sum((p - y) ** 2 for p, y in zip(probs, target))


def _post_groups(notes, starts):
    posts = notes.get("post_positions")
    if not isinstance(posts, dict):
        return None
    gates = [posts.get(r["program_number"]) for r, _ in starts]
    if len(gates) < 3 or any(not isinstance(gate, int) or gate <= 0 for gate in gates) or len(set(gates)) != len(gates):
        return None
    total = sum(r["market_prob"] for r, _ in starts)
    winners = sum(pos == 1 for _, pos in starts)
    groups = {"Inside": [0.0, 0.0], "Middle": [0.0, 0.0], "Outside": [0.0, 0.0]}
    order = sorted(zip(gates, starts))
    for idx, (_, (runner, finish)) in enumerate(order):
        group = tuple(groups)[min(2, 3 * idx // len(order))]
        groups[group][0] += (finish == 1) / winners
        groups[group][1] += runner["market_prob"] / total
    return groups
