"""Three fixed rules found by searching past days. They trade on trial in the app, and the trained
models get their directions as inputs. Changing a number here changes both.
"""

import numpy as np
from scipy.special import expit, logit

from .features import MINUTES_A_YEAR, lag, rolling_sum

# The signal screen's trend score.
WEIGHTS = {"move_5m": 0.45, "move_15m": 0.45, "from_day_average": 0.4}
BASE = 0.40  # a coin-flip market reaches +45 before -30 about 40% of the time
STRENGTH = 0.55

# Everything a rule may look at, as one value a minute: "close" of the index and "vol", both
# without gaps, and the engine's index inputs under their own names.
Minutes = dict[str, np.ndarray]


def fill(values: np.ndarray) -> np.ndarray:
    """Repeat the last value over minutes without one."""
    known = np.where(np.isfinite(values), np.arange(len(values)), 0)
    return values[np.maximum.accumulate(known)]


def move(close: np.ndarray, vol: np.ndarray, minutes: int) -> np.ndarray:
    """The move over some minutes, where 1 is the usual size going by implied volatility."""
    usual = close * vol * np.sqrt(minutes / MINUTES_A_YEAR)
    with np.errstate(all="ignore"):
        return (close - lag(close, minutes)) / usual


def steady(minutes: Minutes) -> tuple[np.ndarray, np.ndarray]:
    """Direction (1 call, -1 put, 0 nothing) and setup at the end of every minute."""
    close, vol = minutes["close"], minutes["vol"]
    path = rolling_sum(np.abs(close - lag(close, 1)), 30)
    straight = np.abs(close - lag(close, 30)) > 0.25 * np.maximum(path, 1e-9)
    strong = move(close, vol, 15)
    hour, dip = move(close, vol, 60), move(close, vol, 5)
    follow = np.where(strong > 1.5, 1, np.where(strong < -1.5, -1, 0))
    pullback = np.where((hour > 0.7) & (dip < -0.3), 1, 0)
    pullback = np.where((hour < -0.7) & (dip > 0.3), -1, pullback)
    return np.where(straight, follow, pullback), np.where(straight, 0, 1)


def at_midday(way: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Only the minutes ending from 11:31 am to 2:01 pm. There is one setup."""
    bar = np.arange(len(way))
    return np.where((bar >= 135) & (bar <= 285), way, 0), np.zeros(len(way), int)


def midday(minutes: Minutes) -> tuple[np.ndarray, np.ndarray]:
    strong = move(minutes["close"], minutes["vol"], 15)
    return at_midday(np.where(strong > 2, 1, np.where(strong < -2, -1, 0)))


def midday_trend(minutes: Minutes) -> tuple[np.ndarray, np.ndarray]:
    """The signal screen's trend score, at 65% or more for two minutes in a row."""
    total = sum(weight * np.nan_to_num(minutes[name]) for name, weight in WEIGHTS.items())
    score = STRENGTH * np.where(np.isfinite(minutes["move_5m"]), np.clip(total, -4, 4), 0)
    call, put = (expit(logit(BASE) + side * score) >= 0.65 for side in (1, -1))
    way = call.astype(int) - put
    return at_midday(np.where(way == lag(way.astype(float), 1), way, 0))
