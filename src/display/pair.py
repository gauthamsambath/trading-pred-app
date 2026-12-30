"""The trained pair on trial: a buy model and an exit model that trade a paper account.

They are trained on past option prices with `engine.pair` and read from a file on this computer.
Until they have earned money on days after their training, they are unproven.
"""

import logging
from collections.abc import Callable
from pathlib import Path

import numpy as np

from collector.market import from_ms
from engine.day import FIRST_SIGNAL, LAST_SIGNAL, Past
from engine.features import NAMES
from engine.pair import Pair, past_days
from engine.risk import NORMAL, DayRisk
from paper.account import Depth
from paper.fills import BUY, Contract
from paper.window import Window

from .board import Board
from .trial import Rule, Setup, Trial

log = logging.getLogger("display")

FILE = "pair.json"  # in data/engine/<index>
POINTS_FOR_CONFIDENCE = 20  # a daily rule that asks for 5% more confidence asks for 1 point more


class PairTrial(Trial):
    def __init__(
        self,
        pair: Pair,
        past: Past,
        board: Board,
        folder: Path,
        depth: Callable[[Contract], Depth | None],
        mock: bool = False,
        window: Window | None = None,
    ):
        text = (
            f"Two models trained on real option prices up to {pair.trained}. One buys a call or a "
            f"put at its most hopeful moments, the other decides when to sell. Stop {pair.stop:g} "
            "points. Not proven: in tests on past days it lost money in some years."
        )
        rule = Rule(pair.name, "Trained models", text, self._unused, (Setup(pair.stop),))
        self._pair, self._past = pair, past
        self._inputs: tuple[int, np.ndarray] | None = None
        super().__init__(rule, board, folder, depth, mock, window)

    @staticmethod
    def _unused(*_):
        raise NotImplementedError("The pair looks at the whole board instead.")

    def _seen(self, finished: int) -> np.ndarray:
        """The models' inputs up to the minute that just ended, worked out once a minute."""
        if self._inputs is None or self._inputs[0] != finished:
            self._inputs = finished, self._board.inputs(self._past)[:, : finished + 1]
        return self._inputs[1]

    def _asks(self) -> float:
        """Points a trade must promise now. More after losses, like the backtest."""
        risk, paid = DayRisk(self.account.opening, 1), 0.0
        for fill in self.account.fills:
            cash = fill.price * fill.lots * fill.contract.lot_size
            if fill.action == BUY:
                paid = cash + fill.charges
            else:
                risk.record(cash - fill.charges - paid)
        allowed = risk.permission(0)
        extra = (allowed.line - NORMAL) * POINTS_FOR_CONFIDENCE if allowed else np.inf
        return self._pair.margin + extra

    def signals(self) -> tuple[np.ndarray, np.ndarray]:
        finished = self._judged
        x = self._seen(finished)
        promise = self._pair.promise(x, self._board.closes[: finished + 1])
        way = np.zeros(finished + 1, int)
        if FIRST_SIGNAL < finished <= LAST_SIGNAL:
            # The weaker of two readings in a row, for each side.
            least = np.nan_to_num(promise[:, -2:].min(1), nan=-np.inf)
            if least.max() >= self._asks():
                way[finished] = 1 if least[0] >= least[1] else -1
        return way, np.zeros(finished + 1, int)

    def _trade(self, finished: int) -> tuple[np.ndarray, np.ndarray, float, int]:
        """What the exit model looks at. In a shared account the trade can be someone else's."""
        held = self.account.holding
        first = max(self._bought_bar, self._board.bar(from_ms(self.account.fills[-1].time_ms)))
        number = 0 if held.contract.side == "call" else 1
        x = self._seen(finished)[number, first:, : len(NAMES)]
        prices = self._board.path(number, held.contract.strike)[first : finished + 1]
        return x, prices, held.price, first

    def _leaves(self, number: int, setup: Setup, finished: int) -> bool:
        return self._pair.leaves(*self._trade(finished))

    def thinking(self) -> str:
        """The models' latest opinion in words."""
        finished = self._judged
        if self._stopped:
            return "The day's loss limit is reached, so they buy nothing more."
        if finished <= FIRST_SIGNAL:
            return "They start after a few minutes of prices."
        if self.account.holding:
            worth = self._pair.holding(*self._trade(finished))
            if not len(worth):
                return "They just bought. The exit model looks at it when the minute ends."
            return (
                f"Exit model: holding on is worth {worth[-1]:+.2f} points. It sells after two "
                f"minutes at {self._pair.sells_at:+.2f} or less."
            )
        if finished > LAST_SIGNAL:
            return "It is too late in the day for them to buy."
        promise = self._pair.promise(self._seen(finished), self._board.closes[: finished + 1])
        call, put = (f"{v:+.2f}" if np.isfinite(v) else "none" for v in promise[:, -1])
        asks = self._asks()
        need = f"after two minutes at {asks:+.2f} or more" if np.isfinite(asks) else "nothing more"
        return f"Buy model: call {call} points, put {put} points. It buys {need}."


def pair_trials(home: Path) -> Callable[..., list[Trial]]:
    """For `Trials`: the pair saved on this computer, or nothing when there is none."""

    def make(board: Board, folder: Path, depth, mock: bool = False, window=None) -> list[Trial]:
        data = home / "data"
        file = data / "engine" / board.index.id / FILE
        if not file.exists():
            return []
        try:
            pair = Pair.load(file)
        except (ValueError, KeyError, TypeError) as error:
            log.warning("The trained models could not be used: %s", error)
            return []
        past = past_days(data / "history", board.index, board.session.day)
        return [PairTrial(pair, past, board, folder, depth, mock, window)]

    return make
