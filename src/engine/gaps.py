"""Fill in option prices that the history does not have.

Dhan's history before May 2026 has only the four strikes on each side of the money. An option that
ran further has no price, and repeating its last one would hide the biggest wins and losses. So
the last price is moved on by what the index and the time have done since. On days with every
strike known, half of the prices filled in this way were within about 1.2 points.
"""

from dataclasses import replace

import numpy as np

from .day import Day
from .features import read_chain
from .pricing import CALL, PUT, price

FAR = 3.4  # strikes from the money. Closer than this, a missing price means nobody traded


def _carried(values: np.ndarray) -> np.ndarray:
    """For each minute, the last one with a value."""
    return np.maximum.accumulate(np.where(np.isfinite(values), np.arange(len(values)), 0))


def fill_gaps(day: Day) -> Day:
    chain = read_chain(day)
    known = _carried(day.spot[:, 3])
    spot = np.where(np.isfinite(day.spot), day.spot, day.spot[known][:, 3:4])
    vol = chain.vol[_carried(chain.vol)]
    vol = np.where(np.isfinite(vol), vol, np.nanmedian(chain.vol))
    ahead = (chain.forward - chain.spot)[_carried(chain.forward - chain.spot)]
    ahead = np.nan_to_num(ahead)
    options = dict(day.options)
    for name in ("open", "high", "low", "close"):
        options[name] = day.options[name].copy()
    for side in (CALL, PUT):
        for place, strike in enumerate(day.strikes):
            close = day.options["close"][side, :, place].astype(float)
            seen = np.isfinite(close)
            if not seen.any():
                continue
            far = np.abs(spot[:, 3] - strike) > FAR * day.step
            missing = ~seen & far & (np.arange(len(close)) > seen.argmax())
            if not missing.any():
                continue
            by_formula = [
                price(side, spot[:, n] + ahead, strike, chain.years, vol) for n in range(4)
            ]
            off = (close - by_formula[3])[_carried(close)]
            moved = [np.maximum(values + off, 0.05) for values in by_formula]
            bars = {
                "open": moved[0],
                "high": np.maximum.reduce(moved),
                "low": np.minimum.reduce(moved),
                "close": moved[3],
            }
            for name, values in bars.items():
                options[name][side, missing, place] = values[missing]
    return replace(day, options=options)
