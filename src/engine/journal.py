"""The trades you made yourself, on paper or at Zerodha, and what the models learn from them.

The signal screen saves them in one file a day for each app. Trades made on simulated prices are
kept in another folder and never read here.

A trade is one more example of what buying at that minute led to, at a price that was really on
offer. Your trades only ever add to what a model learns. The unseen days that judge a model stay
as the market made them, so a lucky streak of yours can never make a model pass.
"""

import json
import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import numpy as np

from collector.market import from_ms

from .day import EXIT_BAR, FIRST_SIGNAL, OPEN_MINUTE
from .pricing import CALL, PUT
from .samples import DaySamples
from .settings import Settings

log = logging.getLogger("engine")

APPS = {"paper": "Paper", "zerodha": "Zerodha"}
SIDES = {"call": CALL, "put": PUT}
# How much one trade counts for, next to one minute of market history. An assumption: high enough
# to matter as trades add up, low enough that a few of them cannot outweigh years of prices.
TRADE_WEIGHT = 20
LESSON = 3  # goes up when what a trade teaches changes


@dataclass(frozen=True)
class OwnTrade:
    date: date
    app: str
    index: str
    side: int
    strike: float
    bar: int  # the minute it was bought in, counted from 9:15
    lots: int
    entry: float
    exit: float  # average, when it was sold in parts
    rupees: float  # after charges
    late: bool = False  # part of it was held past 15:10, when the backtest sells everything


def read_trades(folder: Path, index: str) -> list[OwnTrade]:
    """Every finished trade in one index, oldest first."""
    found = []
    for app in APPS:
        for path in sorted(folder.glob(f"????-??-??-{app}.json")):
            try:
                rows = json.loads(path.read_text(encoding="utf-8"))["trades"]
                found += _join(date.fromisoformat(path.name[:10]), app, rows)
            except (OSError, ValueError, KeyError, TypeError) as error:
                log.warning("Trades in %s could not be read (%s)", path.name, error)
    return sorted((t for t in found if t.index == index), key=lambda t: (t.date, t.bar))


def _bar(milliseconds: int) -> int:
    moment = from_ms(milliseconds)
    return moment.hour * 60 + moment.minute - OPEN_MINUTE


def _join(day: date, app: str, rows: list[dict]) -> list[OwnTrade]:
    """Selling in parts gives a row for each part, but it was one decision to buy."""
    parts = defaultdict(list)
    for row in rows:
        parts[row["index"], row["side"], row["strike"], row["bought_ms"]].append(row)
    result = []
    for (index, side, strike, bought_ms), sold in parts.items():
        lots = sum(row["lots"] for row in sold)

        def average(name, sold=sold, lots=lots):
            return sum(row[name] * row["lots"] for row in sold) / lots

        result.append(
            OwnTrade(
                day,
                app,
                index,
                SIDES[side],
                float(strike),
                _bar(bought_ms),
                lots,
                average("entry"),
                average("exit"),
                float(sum(row["rupees"] for row in sold)),
                max(_bar(row["sold_ms"]) for row in sold) > EXIT_BAR,
            )
        )
    return result


class Lived:
    """Turns your trades into rows a model can learn from."""

    def __init__(self, trades: list[OwnTrade], settings: Settings):
        self._settings = settings
        self._by_day = defaultdict(list)
        for trade in trades:
            self._by_day[trade.date].append(trade)

    def rows(self, days: list[DaySamples]) -> tuple[np.ndarray, np.ndarray]:
        """Features and wins, only for trades made on one of `days`."""
        found = [
            (day.x[trade.side, at], won)
            for day in days
            for trade in self._by_day.get(day.date, ())
            for at, won in [self.lesson(day, trade)]
            if won is not None
        ]
        width = days[0].x.shape[2]
        x = np.array([row for row, _ in found], np.float32).reshape(-1, width)
        return x, np.array([won for _, won in found], bool)

    def lesson(self, day: DaySamples, trade: OwnTrade) -> tuple[int, bool | None]:
        """The signal minute, and whether the target came before the stop. None if unknown."""
        s = self._settings
        # What was known when you decided to buy, by the same timing as the backtest.
        at = trade.bar - 1 - s.delay_minutes - FIRST_SIGNAL
        if not (0 <= at < day.net.shape[1] and day.usable[trade.side, at]):
            return at, None
        points = trade.exit - trade.entry
        if points >= s.target_points - s.slippage_points and not trade.late:
            return at, True
        # Any other sale does not say which came first. Paper trades run on past the target, so
        # even one that ended at its stop may have reached the target before. Ask the market.
        return at, bool(day.won[trade.side, at])

    def mark(self, days: list[DaySamples]) -> list[str]:
        """Changes when a trade on one of `days` changes, so that the model is trained again."""
        return [f"{LESSON} {t!r}" for day in days for t in self._by_day.get(day.date, ())]
