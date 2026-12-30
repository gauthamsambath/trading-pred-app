"""The trained pair: a buy model and an exit model, as the app uses them.

They are trained on past option prices with `engine.pair` and read from a file on this computer.
Until they have earned money on days after their training, they are unproven. They trade a paper
account of their own here, and can be chosen for the account on screen in `models`.
"""

import logging
from collections.abc import Callable
from datetime import date
from functools import lru_cache
from pathlib import Path

import numpy as np

from collector.indexes import Index
from collector.market import from_ms
from engine import kronos
from engine.day import FIRST_SIGNAL, LAST_SIGNAL, Past
from engine.features import NAMES
from engine.pair import Pair, past_days
from engine.risk import NORMAL, DayRisk
from paper.account import Depth
from paper.fills import BUY, Contract

from .board import Board
from .trial import Rule, Setup, Trial

log = logging.getLogger("display")

FILE = "pair.json"  # in data/engine/<index>. More pairs are called pair-b.json, pair-c.json...
POINTS_FOR_CONFIDENCE = 20  # a daily rule that asks for 5% more confidence asks for 1 point more


class Brain:
    """What the pair thinks about one index. `finished` is always the minute that just ended."""

    def __init__(self, pair: Pair, past: Past, board: Board):
        self.pair, self._past, self.board = pair, past, board
        self._inputs: tuple[int, np.ndarray, np.ndarray] | None = None
        self._worth: tuple[tuple, np.ndarray] | None = None
        self._left: tuple[tuple, bool] | None = None

    def _seen(self, finished: int) -> tuple[np.ndarray, np.ndarray]:
        """The models' inputs up to now and the buy model's promises, once a minute."""
        if self._inputs is None or self._inputs[0] != finished:
            x = self._table()[:, : finished + 1]
            promise = self.pair.promise(x, self.board.closes[: finished + 1])
            self._inputs = finished, x, promise
        return self._inputs[1:]

    def _table(self) -> np.ndarray:
        return self.board.inputs(self._past)

    def asks(self, risk: DayRisk) -> float:
        """Points a trade must promise now. More after losses, like the backtest."""
        allowed = risk.permission(0)
        extra = (allowed.line - NORMAL) * POINTS_FOR_CONFIDENCE if allowed else np.inf
        return self.pair.margin + extra

    def way(self, finished: int, risk: DayRisk) -> int:
        """1 to buy a call, -1 for a put, 0 for nothing."""
        if not FIRST_SIGNAL < finished <= LAST_SIGNAL:
            return 0
        # The weaker of two readings in a row, for each side.
        least = np.nan_to_num(self._seen(finished)[1][:, -2:].min(1), nan=-np.inf)
        if least.max() < self.asks(risk):
            return 0
        return 1 if least[0] >= least[1] else -1

    def _trade(
        self, side: int, strike: float, paid: float, first: int, finished: int
    ) -> tuple[np.ndarray, np.ndarray, float, int]:
        """What the exit model looks at, for an option bought in minute `first`."""
        x = self._seen(finished)[0][side, first:]
        return x, self.board.path(side, strike)[first : finished + 1], paid, first

    def leaves(self, side: int, strike: float, paid: float, first: int, finished: int) -> bool:
        """The screen asks many times a minute, so the answer is kept until the next one."""
        key = side, strike, paid, first, finished
        if self._left is None or self._left[0] != key:
            self._left = key, finished >= first and self.pair.leaves(*self._trade(*key))
        return self._left[1]

    def buying_says(self, finished: int, risk: DayRisk) -> str:
        if finished <= FIRST_SIGNAL:
            return "Starts after a few minutes of prices."
        if finished > LAST_SIGNAL:
            return "It is too late in the day for it to buy."
        asks = self.asks(risk)
        if not np.isfinite(asks):
            return "The day’s loss limit is reached."
        call, put = (
            f"{v:+.2f}" if np.isfinite(v) else "none" for v in self._seen(finished)[1][:, -1]
        )
        return f"Call {call} points, put {put}. Buys after two minutes at {asks:+.2f} or more."

    def holding_says(self, side: int, strike: float, paid: float, first: int, finished: int) -> str:
        if self.pair.exit is None:
            return "Holds until the stop or 3:29 pm."
        if finished < first:
            return "Just bought. It looks when the minute ends."
        key = side, strike, paid, first, finished
        if self._worth is None or self._worth[0] != key:
            self._worth = key, self.pair.holding(*self._trade(*key))
        return (
            f"Holding on is worth {self._worth[1][-1]:+.2f} points. Sells after two minutes at "
            f"{self.pair.sells_at:+.2f} or less."
        )


class KronosBrain(Brain):
    """A pair that also sees forecasts made beforehand by Kronos."""

    def __init__(self, files: kronos.KronosFiles, past: Past, board: Board):
        super().__init__(files.pair, past, board)
        self._forecasts, self.version = files.forecasts, files.version

    def _table(self) -> np.ndarray:
        x = super()._table()
        vol = x[0, :, NAMES.index("implied_vol")]
        return np.concatenate([x, kronos.inputs(self._forecasts, vol)], axis=2)


class PairTrial(Trial):
    def __init__(
        self,
        pair: Pair,
        past: Past,
        board: Board,
        folder: Path,
        depth: Callable[[Contract], Depth | None],
        mock: bool = False,
    ):
        text = (
            f"Two models trained on real option prices up to {pair.trained}. One buys a call or a "
            f"put at its most hopeful moments, the other decides when to sell. Stop {pair.stop:g} "
            "points. Not proven: in tests on past days it lost money in some years."
        )
        rule = Rule(pair.name, "Trained models", text, self._unused, (Setup(pair.stop),))
        self._brain = Brain(pair, past, board)
        super().__init__(rule, board, folder, depth, mock)

    @staticmethod
    def _unused(*_):
        raise NotImplementedError("The pair looks at the whole board instead.")

    def _risk(self) -> DayRisk:
        risk, paid = DayRisk(self.account.opening, 1), 0.0
        for fill in self.account.fills:
            cash = fill.price * fill.lots * fill.contract.lot_size
            if fill.action == BUY:
                paid = cash + fill.charges
            else:
                risk.record(cash - fill.charges - paid)
        return risk

    def signals(self) -> tuple[np.ndarray, np.ndarray]:
        way = np.zeros(self._judged + 1, int)
        way[-1] = self._brain.way(self._judged, self._risk())
        return way, np.zeros(self._judged + 1, int)

    def _leaves(self, number: int, setup: Setup, finished: int) -> bool:
        held = self.account.holding
        first = max(self._bought_bar, self._board.bar(from_ms(self.account.fills[-1].time_ms)))
        return self._brain.leaves(number, held.contract.strike, held.price, first, finished)


@lru_cache(maxsize=1)
def _past(home: Path, index: Index, day: date) -> Past:
    """It takes seconds to read, and the trial account and the lists both need it."""
    return past_days(home / "data" / "history", index, day)


def _load(file: Path) -> Pair | None:
    try:
        return Pair.load(file)
    except (OSError, ValueError, KeyError, TypeError) as error:
        log.warning("The trained models in %s could not be used: %s", file.name, error)
        return None


def saved_pairs(home: Path, index: str) -> dict[str, Path]:
    """The files of every pair on this computer, by letter. `pair.json` is a."""
    folder = home / "data" / "engine" / index
    files = {"a": folder / FILE} if (folder / FILE).exists() else {}
    return files | {file.stem[5:]: file for file in sorted(folder.glob("pair-?.json"))}


def load_brains(home: Path, board: Board) -> dict[str, Brain]:
    files = saved_pairs(home, board.index.id)
    pairs = {letter: pair for letter, file in files.items() if (pair := _load(file))}
    if not pairs:
        return {}
    past = _past(home, board.index, board.session.day)
    return {letter: Brain(pair, past, board) for letter, pair in pairs.items()}


def load_kronos(home: Path, board: Board) -> KronosBrain | None:
    folder = home / "data" / "engine" / board.index.id
    try:
        files = kronos.load(folder, board.session.day)
    except (OSError, ValueError, KeyError, TypeError) as error:
        log.warning("The Kronos forecasts could not be used: %s", error)
        return None
    return files and KronosBrain(files, _past(home, board.index, board.session.day), board)


def pair_trials(home: Path) -> Callable[..., list[Trial]]:
    """For `Trials`: the pair saved on this computer, or nothing when there is none."""

    def make(board: Board, folder: Path, depth, mock: bool = False) -> list[Trial]:
        file = home / "data" / "engine" / board.index.id / FILE
        if not file.exists() or not (pair := _load(file)):
            return []
        past = _past(home, board.index, board.session.day)
        return [PairTrial(pair, past, board, folder, depth, mock)]

    return make
