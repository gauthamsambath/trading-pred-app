"""Statistics that separate skill from luck."""

import numpy as np
from scipy.stats import kurtosis, norm, skew

EULER = 0.5772156649015329


def sharpe(daily: np.ndarray) -> float:
    """Average daily result divided by its spread. Not annualised."""
    spread = daily.std(ddof=1) if len(daily) > 1 else 0.0
    return float(daily.mean() / spread) if spread > 0 else 0.0


def deflated_sharpe(daily: np.ndarray, tried: list[float]) -> float:
    """Probability that the true Sharpe ratio is above what luck alone would give the best
    of `tried` ideas (Bailey and Lopez de Prado, 2014)."""
    count = len(daily)
    if count < 30 or daily.std() == 0:
        return 0.0
    ideas = max(1, len(tried))
    lucky = 0.0
    if ideas > 1:
        # With few ideas their spread is a poor estimate, so never go below pure chance.
        spread = np.sqrt(max(np.var(tried, ddof=1), 1 / (count - 1)))
        lucky = spread * (
            (1 - EULER) * norm.ppf(1 - 1 / ideas) + EULER * norm.ppf(1 - 1 / (ideas * np.e))
        )
    ratio = sharpe(daily)
    shape = 1 - skew(daily) * ratio + (kurtosis(daily, fisher=False) - 1) / 4 * ratio**2
    return float(norm.cdf((ratio - lucky) * np.sqrt(count - 1) / np.sqrt(max(shape, 1e-9))))


def deepest_fall(daily: np.ndarray) -> float:
    """Largest drop from a high point, in the same units. Works on the last axis."""
    total = np.cumsum(daily, axis=-1)
    peak = np.maximum(np.maximum.accumulate(total, axis=-1), 0)
    return (peak - total).max(axis=-1)


def shuffled_falls(daily: np.ndarray, times: int = 5000, block: int = 5) -> np.ndarray:
    """Deepest falls when weeks of results are drawn again in random order."""
    random = np.random.default_rng(11)
    count = len(daily)
    starts = random.integers(0, count, (times, count // block + 1))
    order = (starts[:, :, None] + np.arange(block)).reshape(times, -1)[:, :count] % count
    return deepest_fall(daily[order])


def longest_losing_run(won: np.ndarray) -> np.ndarray:
    """Longest run of losses along the last axis."""
    run = np.zeros(won.shape[:-1], int)
    longest = run.copy()
    for place in range(won.shape[-1]):
        run = np.where(won[..., place], 0, run + 1)
        longest = np.maximum(longest, run)
    return longest


def shuffled_losing_runs(won: np.ndarray, times: int = 5000) -> np.ndarray:
    random = np.random.default_rng(12)
    return longest_losing_run(won[random.integers(0, len(won), (times, len(won)))])
