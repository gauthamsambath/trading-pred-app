"""A simple trend rule that stands in for a trained model while prices are simulated.

It has never been tested on real prices, so it is not used with them.
"""

import numpy as np
from scipy.special import expit, logit

from engine.rules import BASE, STRENGTH, WEIGHTS

FLAT = 0.25
WORDS = {
    "move_5m": ("Rising over 5 minutes", "Falling over 5 minutes", "Little movement in 5 minutes"),
    "move_15m": ("Rising over 15 minutes", "Falling over 15 minutes", "No clear 15-minute trend"),
    "from_day_average": (
        "Trading above today’s average",
        "Trading below today’s average",
        "Close to today’s average",
    ),
}


def trend(readings: dict[str, np.ndarray], bar: int) -> float | None:
    """Above zero favours calls. None until there is enough history."""
    values = [readings[name][bar] for name in WEIGHTS]
    if not np.isfinite(readings["move_5m"][bar]):
        return None
    total = sum(w * v for w, v in zip(WEIGHTS.values(), values, strict=True) if np.isfinite(v))
    return float(np.clip(total, -4, 4))


def chance(trend_for_side: float, base: float = BASE) -> float:
    """Chance of the target coming before the stop, starting from `base` with no trend."""
    return float(expit(logit(min(max(base, 0.02), 0.98)) + STRENGTH * trend_for_side))


def reasons(readings: dict[str, np.ndarray], bar: int, way: int) -> list[dict]:
    """`way` is 1 for calls and -1 for puts."""
    result = []
    for name, (up, down, flat) in WORDS.items():
        value = readings[name][bar]
        if not np.isfinite(value):
            continue
        if abs(value) < FLAT:
            result.append({"way": 0, "text": flat})
        else:
            result.append({"way": way if value > 0 else -way, "text": up if value > 0 else down})
    return result
