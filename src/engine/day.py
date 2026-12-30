"""One trading day as plain arrays: a row for each minute, a column for each strike."""

from dataclasses import dataclass, field
from datetime import date

import numpy as np

from collector.market import at

OPEN_MINUTE = 9 * 60 + 15
MINUTES = 375  # bars from 9:15 to 15:29
EXIT_BAR = 15 * 60 + 29 - OPEN_MINUTE  # everything is sold at 15:29
FIRST_SIGNAL = 5  # this bar ends at 9:21. Earlier there is too little to go on
LAST_SIGNAL = 15 * 60 + 25 - OPEN_MINUTE - 1  # this bar ends at 15:25
# The first and last hours behave differently, so the report scores them apart. Each part is a
# name and the first signal bar that no longer belongs to it.
PARTS = (
    ("Before 9:30", 9 * 60 + 30 - OPEN_MINUTE - 1),
    ("9:30 to 14:30", 14 * 60 + 30 - OPEN_MINUTE),
    ("After 14:30", LAST_SIGNAL + 1),
)
FIELDS = ("open", "high", "low", "close", "volume", "oi")


def clock(bar: int) -> str:
    minute = OPEN_MINUTE + bar
    return f"{minute // 60:02d}:{minute % 60:02d}"


@dataclass
class Day:
    date: date
    expiry: date
    spot: np.ndarray  # (minutes, 4): open, high, low, close. The live screen has more minutes
    vix: np.ndarray  # (minutes,)
    strikes: np.ndarray  # (strikes,), evenly spaced without holes
    options: dict[str, np.ndarray]  # field -> (side, minutes, strikes)
    half_spread: np.ndarray | None = None  # same shape, only where quotes were recorded
    fingerprint: str = ""  # changes when the stored data changes
    step: int = field(kw_only=True)  # points between strikes

    def years_left(self) -> np.ndarray:
        """Time to expiry at the end of each bar."""
        seconds = (at(self.expiry, 15, 30) - at(self.date, 9, 15)).total_seconds()
        left = seconds - 60 * np.arange(1, len(self.spot) + 1)
        return np.maximum(left, 60) / (365 * 86400)


def empty_options(strikes: int, minutes: int = MINUTES) -> dict[str, np.ndarray]:
    return {name: np.full((2, minutes, strikes), np.nan, np.float32) for name in FIELDS}


def strike_grid(low: float, high: float, step: int) -> np.ndarray:
    return np.arange(np.floor(low / step), np.ceil(high / step) + 1) * step


@dataclass(frozen=True)
class DaySummary:
    date: date
    open: float
    high: float
    low: float
    close: float
    vix: float


@dataclass
class Past:
    """What is known about earlier days when a day begins."""

    days: list[DaySummary] = field(default_factory=list)
    KEEP = 21

    def after(self, day: Day) -> "Past":
        spot = day.spot[np.isfinite(day.spot[:, 3])]
        vix = day.vix[np.isfinite(day.vix)]
        summary = DaySummary(
            day.date,
            float(spot[0, 0]),
            float(np.nanmax(spot[:, 1])),
            float(np.nanmin(spot[:, 2])),
            float(spot[-1, 3]),
            float(vix[-1]) if len(vix) else float("nan"),
        )
        return Past((self.days + [summary])[-self.KEEP :])


def fill_forward(values: np.ndarray, limit: int, axis: int = 0) -> np.ndarray:
    """Repeat the last known value for at most `limit` missing minutes."""
    moved = np.moveaxis(values, axis, 0)
    index = np.arange(len(moved)).reshape((-1,) + (1,) * (moved.ndim - 1))
    last = np.maximum.accumulate(np.where(np.isfinite(moved), index, -1), axis=0)
    filled = np.take_along_axis(moved, np.maximum(last, 0), axis=0)
    filled = np.where((last >= 0) & (index - last <= limit), filled, np.nan)
    return np.moveaxis(filled, 0, axis)
