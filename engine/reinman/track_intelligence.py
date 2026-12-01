"""Market-adjusted post results from locked fields, grouped by race and context."""
from __future__ import annotations

import math
from collections import defaultdict

MIN_RACES = 20
PRIOR_RACES = 20


def summarize(races):
    """Inputs are (race metadata, grade diagnostics); one outcome per race."""
    groups = defaultdict(list)
    latest_date = max((row["race_date"] for row, _ in races), default=None)
    today = []
    for row, diagnostics in races:
        posts = diagnostics.get("market_adjusted_posts")
        if not posts:
            continue
        if row["race_date"] == latest_date:
            today.append((row, posts))
            continue
        for gate, (actual, expected) in posts.items():
            key = (_label(row), gate)
            groups[key].append((actual, expected))
    timelines = []
    card_residuals = defaultdict(list)
    for row, posts in sorted(today, key=lambda item: item[0]["race_number"]):
        context = _label(row)
        estimates = {}
        for gate, (actual, expected) in posts.items():
            key = (context, gate)
            residuals = card_residuals[key]
            residuals.append(actual - expected)
            history = groups.get(key, [])
            # Shrink the historical prior toward zero as historical support falls.
            prior = sum(a - e for a, e in history) / (len(history) + PRIOR_RACES)
            estimates[gate] = (sum(residuals) + PRIOR_RACES * prior) / (len(residuals) + PRIOR_RACES)
        timelines.append({"race_number": row["race_number"], "context": context,
                          "gates": posts, "estimates": estimates})
    return {
        "historical": [
            {"context": context, "gate": gate, **_summary(pairs)}
            for (context, gate), pairs in sorted(groups.items())
        ],
        "latest_date": latest_date,
        "latest_card": timelines,
    }


def _label(race):
    surface = race.get("surface")
    surface = {"D": "Dirt", "T": "Turf", "S": "Synthetic"}.get(surface, surface or "Unknown surface")
    condition = race.get("track_condition") or "Unknown condition"
    yards = race.get("distance_yards")
    distance = ("Sprint" if yards < 1760 else "Route") if yards else "Unknown distance"
    return f"{surface} · {distance} · {condition}"


def _summary(pairs):
    n = len(pairs)
    actual, expected = (sum(values) for values in zip(*pairs))
    interval = None
    if n >= MIN_RACES:
        residual = (actual - expected) / n
        variance = sum((a - e - residual) ** 2 for a, e in pairs) / (n - 1)
        half_width = 1.96 * math.sqrt(variance / n)
        interval = [max(-1.0, residual - half_width), min(1.0, residual + half_width)]
    return {"races": n, "actual": actual, "expected": expected, "difference_ci": interval}
