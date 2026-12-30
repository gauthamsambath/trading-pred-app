"""Two fixed rules found by searching past days. They trade on trial in the app, and the trained
models get their directions as inputs. Changing a number here changes both.
"""

import numpy as np

from .features import MINUTES_A_YEAR, lag, rolling_sum


def fill(values: np.ndarray) -> np.ndarray:
    """Repeat the last value over minutes without one."""
    known = np.where(np.isfinite(values), np.arange(len(values)), 0)
    return values[np.maximum.accumulate(known)]


def move(close: np.ndarray, vol: np.ndarray, minutes: int) -> np.ndarray:
    """The move over some minutes, where 1 is the usual size going by implied volatility."""
    usual = close * vol * np.sqrt(minutes / MINUTES_A_YEAR)
    with np.errstate(all="ignore"):
        return (close - lag(close, minutes)) / usual


def steady(close: np.ndarray, vol: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Direction (1 call, -1 put, 0 nothing) and setup at the end of every minute."""
    path = rolling_sum(np.abs(close - lag(close, 1)), 30)
    straight = np.abs(close - lag(close, 30)) > 0.25 * np.maximum(path, 1e-9)
    strong = move(close, vol, 15)
    hour, dip = move(close, vol, 60), move(close, vol, 5)
    follow = np.where(strong > 1.5, 1, np.where(strong < -1.5, -1, 0))
    pullback = np.where((hour > 0.7) & (dip < -0.3), 1, 0)
    pullback = np.where((hour < -0.7) & (dip > 0.3), -1, pullback)
    return np.where(straight, follow, pullback), np.where(straight, 0, 1)


def midday(close: np.ndarray, vol: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    strong, bar = move(close, vol, 15), np.arange(len(close))
    way = np.where(strong > 2, 1, np.where(strong < -2, -1, 0))
    return np.where((bar >= 135) & (bar <= 285), way, 0), np.zeros(len(close), int)
