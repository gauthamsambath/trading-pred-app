"""Invented market days, to check the engine where the right answer is known."""

from bisect import bisect_left
from datetime import date, timedelta

import numpy as np

from collector.indexes import BANKNIFTY
from collector.market import monthly_expiries
from engine.day import MINUTES, Day
from engine.sources import Item, formula_day


class PracticeSource:
    """Invented prices. `edge` plants a real pattern: mornings that trend keep trending."""

    name = "practice"
    can_go_live = False

    def __init__(self, days: int = 500, edge: float = 0.0, seed: int = 1):
        self._days, self._edge, self._seed = days, edge, seed

    def items(self) -> list[Item]:
        weekdays: list[date] = []
        day = date(2024, 1, 1)
        while len(weekdays) < self._days:
            if day.weekday() < 5:
                weekdays.append(day)
            day += timedelta(days=1)
        mark = f"practice-{self._days}-{self._edge}-{self._seed}"
        self._expiries = monthly_expiries(weekdays)
        self._levels = self._walk(len(weekdays))
        self._order = {day: n for n, day in enumerate(weekdays)}
        return [Item(day, mark, "practice") for day in weekdays]

    def _walk(self, count: int) -> tuple[np.ndarray, np.ndarray]:
        random = np.random.default_rng(self._seed)
        vix, level = np.empty(count), 14.0
        for n in range(count):
            level = float(np.clip(level + 0.1 * (14 - level) + random.normal(0, 0.7), 9, 35))
            vix[n] = level
        return vix, 50_000 * np.exp(np.cumsum(random.normal(0, 0.004, count)))

    def load(self, item: Item) -> Day:
        n = self._order[item.date]
        random = np.random.default_rng([self._seed, n])
        vix_level, start = self._levels[0][n], self._levels[1][n]
        vol = np.full(MINUTES, vix_level / 100 * BANKNIFTY.vol_over_vix)
        sigma = vol[0] / np.sqrt(252 * 375)
        parts = 6
        shocks = random.normal(0, sigma / np.sqrt(parts), (MINUTES, parts))
        # The first half hour is random. After that the planted edge pushes the same way.
        push = np.sign(shocks[:30].sum()) * self._edge * sigma / parts
        shocks[30:] += push
        path = start * np.exp(np.cumsum(shocks.ravel()).reshape(MINUTES, parts))
        opens = np.concatenate([[start], path[:-1, -1]])
        spot = np.column_stack(
            [opens, np.maximum(opens, path.max(1)), np.minimum(opens, path.min(1)), path[:, -1]]
        )
        vix = vix_level + np.cumsum(random.normal(0, 0.01, MINUTES))
        expiry = self._expiries[bisect_left(self._expiries, item.date)]
        return formula_day(item.date, expiry, spot, vix, vol, item.stamp, BANKNIFTY.step)
