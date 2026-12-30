"""One account carried from day to day: what each year would have made of the same first money.

The other results in the report give every day a fresh start, so that days can be compared. Here
a gain or loss stays in the account, so one more lot is bought each time it grows by the starting
capital, and an account that has lost too much can no longer buy anything.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date
from itertools import groupby

import numpy as np

from .replay import Trade
from .samples import DaySamples
from .settings import Settings

# Assumptions. More lots than this would not fit in one order at NSE for every index, and a large
# order moves the price: each lot after the first adds this share of the usual slippage.
MAX_LOTS = 20
SLIPPAGE_PER_LOT = 0.05

Play = Callable[[DaySamples, Settings], list[Trade]]


@dataclass(frozen=True)
class Year:
    first: date
    last: date
    start: float
    end: float
    lowest: float
    fall: float  # deepest drop from a high point, as a share of that high point
    trades: int
    most_lots: int
    too_poor: int  # days when the account could not buy a single lot that fits the rules

    @property
    def growth(self) -> float:
        """Zero when nothing changed, and the same size for doubling as for halving."""
        return float(np.log(max(self.end, 1.0) / self.start))


def _year(days: list[DaySamples], settings: Settings, play: Play) -> Year:
    start = balance = high = lowest = settings.capital
    fall, count, most, poor = 0.0, 0, 0, 0
    for day in days:
        prices = day.paid[day.allowed & np.isfinite(day.paid)]
        if not len(prices):
            continue  # nothing fitted the rules, whatever the balance
        if balance < prices.min() * settings.lot_size:
            poor += 1
            continue
        lots = min(max(1, int(settings.lots * balance / start)), MAX_LOTS)
        for trade in play(day, replace(settings, capital=balance, lots=lots)):
            extra = SLIPPAGE_PER_LOT * (trade.lots - 1) * (trade.rupees - trade.rupees_wide)
            balance = max(balance + trade.rupees - extra, 0.0)
            high, lowest = max(high, balance), min(lowest, balance)
            fall = max(fall, 1 - balance / high)
            count, most = count + 1, max(most, trade.lots)
    return Year(days[0].date, days[-1].date, start, balance, lowest, fall, count, most, poor)


def carry(days: list[DaySamples], settings: Settings, play: Play) -> list[Year]:
    """Start again with the same capital on the first day of each calendar year."""
    years = groupby(days, key=lambda day: day.date.year)
    return [_year(list(group), settings, play) for _, group in years]


def growth(years: list[Year]) -> float:
    """Average yearly growth. A lucky year cannot hide one that lost nearly everything."""
    return float(np.mean([year.growth for year in years])) if years else 0.0
