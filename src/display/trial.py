"""Trial rules: fixed sets of rules that trade by themselves, each in a paper account of its own.

They were picked by searching past days, so past days cannot prove them. Only days after
30 December 2026 can, and only while the numbers in `RULES` stay as they are. To try other
numbers, add a rule under a new name instead of changing one.

Each rule starts every day with the same money, as in the search, and never sees or touches the
other accounts, the signal screen or a real broker.
"""

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np

from collector.config import CollectorError
from collector.files import Saver
from collector.market import from_ms
from engine.features import MINUTES_A_YEAR, lag, rolling_sum
from paper.account import Account, Depth
from paper.fills import BUY, SELL, Contract
from paper.window import Window

from .board import Board

log = logging.getLogger("display")

LAST_BAR = 370  # the last minute that can lead to a purchase ends at 3:26 pm
SELL_BAR = 374  # whatever is still held is sold at 3:29 pm


@dataclass(frozen=True)
class Setup:
    """What a purchase was based on, and how it is sold."""

    stop: float  # premium points
    until_opposite: bool = False  # sell when the rule points the other way


@dataclass(frozen=True)
class Rule:
    id: str
    name: str
    text: str
    signal: Callable[[np.ndarray, np.ndarray], tuple[np.ndarray, np.ndarray]]
    setups: tuple[Setup, ...]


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


# Fixed on 30 December 2026. See the note at the top before changing a number.
RULES = (
    Rule(
        "steady-1",
        "Steady rule",
        "Follows strong 15-minute moves while Nifty runs straight, and otherwise buys small dips "
        "in an hour-long move. Stop 20 points.",
        steady,
        (Setup(20), Setup(20, until_opposite=True)),
    ),
    Rule(
        "midday-1",
        "Midday rule",
        "Follows very strong 15-minute moves between 11:30 and 2:00. Stop 12 points, then holds "
        "until 3:29.",
        midday,
        (Setup(12),),
    ),
)


class Trial:
    """One rule on one index, with its own account."""

    def __init__(
        self,
        rule: Rule,
        board: Board,
        folder: Path,
        depth: Callable[[Contract], Depth | None],
        mock: bool = False,
    ):
        self.rule, self._board = rule, board
        folder, day, capital = folder / rule.id, board.session.day, board.settings.capital
        self._state = folder / "holding" / f"{day}.json"
        self.account = Account(folder, day, capital, depth)
        self._window = Window([board], self.account, mock)
        if not self.account.orders and self.account.opening != capital:
            self.account.reset(capital, board.session.start)  # the same money every day
        self.before = self._results(folder, str(day))
        self._saver = Saver()
        self._judged = -1  # the last finished minute that was looked at
        self._from = 0  # the first minute that may lead to the next purchase
        self._selling = False
        self._setup = 0
        self._bought_bar = 0
        self._problem = ""
        if self._state.exists():
            try:
                self._setup = int(json.loads(self._state.read_text(encoding="utf-8"))["setup"])
            except (ValueError, KeyError, TypeError):
                log.warning("%s could not be read", self._state)
        if self.account.fills:
            self._bought_bar = board.bar(from_ms(self.account.fills[-1].time_ms))

    @staticmethod
    def _results(folder: Path, today: str) -> list[float]:
        """What each earlier day made, after charges."""
        results = []
        for file in sorted(folder.glob("????-??-??.json")):
            if file.stem < today:
                try:
                    day = json.loads(file.read_text(encoding="utf-8"))
                    results.append(float(day["cash"] - day["opening"]))
                except (ValueError, KeyError, TypeError):
                    log.warning("%s could not be read, so it is left out of the total", file)
        return results

    def signals(self) -> tuple[np.ndarray, np.ndarray]:
        board = self._board
        vol = fill(board.readings()["implied_vol"].astype(float))
        return self.rule.signal(fill(board.closes), vol)

    def update(self, now: datetime) -> None:
        """Call this about twice a second, after the prices."""
        self._saver.retry()
        self._window.update(now)
        board = self._board
        bar = board.bar(now)
        finished = min(bar, SELL_BAR) - 1
        new = finished > self._judged
        self._judged = max(finished, self._judged)
        try:
            if self.account.waiting:
                return
            if self.account.holding:
                self._hold(now, bar, finished if new else None)
            else:
                self._selling = False
                if new and self._from <= finished <= LAST_BAR and board.spot is not None:
                    self._buy(now, bar, finished)
        except CollectorError as error:
            self._problem = str(error)

    def _buy(self, now: datetime, bar: int, finished: int) -> None:
        way, setups = self.signals()
        self._problem = ""
        if not way[finished] or not self._board.index_fresh(now):
            return
        number, side = (0, "call") if way[finished] > 0 else (1, "put")
        strike = self._board.strike(number)
        if strike is None or not self._board.suits(number):
            return
        self._setup, self._bought_bar = int(setups[finished]), bar
        self._saver.save(self._state, {"setup": self._setup})
        self._window.trade(BUY, self._board.index.id, side, strike, 1, None, now, True)

    def _hold(self, now: datetime, bar: int, finished: int | None) -> None:
        held, setup = self.account.holding, self.rule.setups[self._setup]
        number = 0 if held.contract.side == "call" else 1
        quote = self._board.quote(number, held.contract.strike)
        after = bar
        if quote and quote.sell_at <= max(held.price - setup.stop, 0.05):
            self._selling, after = True, bar + 1  # the minute of a stop is over before the next buy
        elif bar >= SELL_BAR:
            self._selling = True
        elif setup.until_opposite and finished is not None and finished >= self._bought_bar:
            way = self.signals()[0][finished]
            self._selling = self._selling or way == (-1 if number == 0 else 1)
        if self._selling:
            self._window.sell_held(now, auto=True)
            self._from = max(self._from, after)
            self._problem = ""

    def snapshot(self, now: datetime) -> dict:
        state = self._window.snapshot(now)
        today, held = state["account"]["result"], state["holding"]
        return {
            "name": self.rule.name,
            "text": self.rule.text,
            "today": today,
            "trades": sum(f.action == SELL for f in self.account.fills),
            "days": len(self.before) + 1,
            "total": sum(self.before) + today,
            "holding": held and {k: held[k] for k in ("side", "strike", "rupees")},
            "problem": self._problem,
        }


class Trials:
    """All trial rules, on Nifty 50, which is the index they were searched on."""

    def __init__(
        self,
        boards: list[Board],
        folder: Path,
        depth: Callable[[Contract], Depth | None],
        mock: bool = False,
    ):
        nifty = [board for board in boards if board.index.id == "NIFTY"]
        self.all = [Trial(rule, board, folder, depth, mock) for board in nifty for rule in RULES]

    @property
    def holding(self) -> bool:
        return any(trial.account.holding or trial.account.waiting for trial in self.all)

    def update(self, now: datetime) -> None:
        for trial in self.all:
            trial.update(now)

    def snapshot(self, now: datetime) -> list[dict]:
        return [trial.snapshot(now) for trial in self.all]
