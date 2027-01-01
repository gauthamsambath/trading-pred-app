"""The index as one long line of candles, from the first stored day to the minute that just ended.

The ready conditions in `conditions` start afresh every morning. Your own comparisons use this line
instead, so that an average over many candles, and hourly and daily candles, already mean something
at 9:15. A value at a minute uses only candles that had ended by then.
"""

from datetime import date

import numpy as np

from .day import MINUTES

DAY = MINUTES  # the candle size that stands for whole days
SIZES = (1, 3, 5, 10, 15, 30, 60, DAY)
USUAL, HEIKIN = "usual", "heikin"
KEEP = 24  # results kept in memory. Each is a number a minute for all the days


def _filled(table: np.ndarray) -> np.ndarray:
    """Open, high, low and close without holes. A minute without a price repeats the last one. The
    minutes before the first price get that price, and no rule trades in them."""
    close = table[:, 3].astype(float)
    known = np.flatnonzero(np.isfinite(close))
    last = np.searchsorted(known, np.arange(len(close)), side="right") - 1
    close = np.where(last >= 0, close[known[np.maximum(last, 0)]], table[known[0], 0])
    rows = [np.where(np.isfinite(table[:, n]), table[:, n], close) for n in range(3)]
    return np.stack([*rows, close], axis=1)


class Track:
    def __init__(self, days: dict[date, np.ndarray]):
        """`days` has each day's minutes as rows of open, high, low and close. Only the last day
        may still be running, which is one with fewer rows."""
        kept = {day: days[day] for day in sorted(days) if np.isfinite(days[day][:, 3]).any()}
        self.place = {day: n for n, day in enumerate(kept)}
        tables = [_filled(table[:MINUTES]) for table in kept.values()]
        running = bool(tables) and len(tables[-1]) < MINUTES
        self._today = tables.pop() if running else None
        self._full = np.stack(tables) if tables else np.zeros((0, MINUTES, 4))
        self._candles: dict[tuple[int, str], tuple[np.ndarray, ...]] = {}
        self._kept: dict[str, np.ndarray] = {}

    def __len__(self) -> int:
        return len(self.place)

    def days(self) -> np.ndarray:
        """(day, minute, open high low close). Minutes that are still to come are NaN."""
        if self._today is None:
            return self._full
        today = np.full((1, MINUTES, 4), np.nan)
        today[0, : len(self._today)] = self._today
        return np.concatenate([self._full, today])

    def candles(self, size: int, style: str = USUAL) -> tuple[np.ndarray, ...]:
        """Open, high, low and close of every finished candle. The last one of a day is shorter
        when the day can't be divided evenly."""
        if (size, style) not in self._candles:
            if style == HEIKIN:
                made = heikin(*self.candles(size))
            else:
                parts = [_group(self._full, size)]
                if self._today is not None:
                    count = len(self._today) // size * size
                    parts.append(_group(self._today[None, :count], size))
                made = tuple(np.concatenate(rows) for rows in zip(*parts, strict=True))
            self._candles[size, style] = made
        return self._candles[size, style]

    def by_minute(self, values: np.ndarray, size: int, back: int = 0) -> np.ndarray:
        """(day, minute): what the last finished candle said, or the one `back` candles earlier."""
        each = -(-MINUTES // size)
        inside = (np.arange(MINUTES) + 1) // size
        inside[-1] = each
        last = np.arange(len(self))[:, None] * each + inside - 1 - back
        out = np.where(last >= 0, np.r_[values, np.nan][np.clip(last, 0, len(values))], np.nan)
        if self._today is not None:
            out[-1, len(self._today) :] = np.nan
        return out

    def remember(self, key: str, make) -> np.ndarray:
        """`make()`, or what it gave before for the same key."""
        found = self._kept.pop(key, None)
        self._kept[key] = make() if found is None else found
        while len(self._kept) > KEEP:
            del self._kept[next(iter(self._kept))]
        return self._kept[key]


def _group(days: np.ndarray, size: int) -> tuple[np.ndarray, ...]:
    minutes = days.shape[1]
    if not minutes or not len(days):
        return tuple(np.zeros(0) for _ in range(4))
    starts = np.arange(0, minutes, size)
    ends = np.minimum(starts + size, minutes) - 1
    return (
        days[:, starts, 0].ravel(),
        np.maximum.reduceat(days[:, :, 1], starts, axis=1).ravel(),
        np.minimum.reduceat(days[:, :, 2], starts, axis=1).ravel(),
        days[:, ends, 3].ravel(),
    )


def heikin(o, h, low, c) -> tuple[np.ndarray, ...]:
    """Heikin Ashi candles: each opens in the middle of the one before."""
    close = (o + h + low + c) / 4
    opened = np.empty(len(o))
    last = (o[0] + c[0]) / 2 if len(o) else 0.0
    for n, value in enumerate(close.tolist()):
        opened[n] = last
        last = (last + value) / 2
    return (
        opened,
        np.maximum.reduce([h, opened, close]),
        np.minimum.reduce([low, opened, close]),
        close,
    )
