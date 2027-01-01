"""Your saved rules that trade at the same time, each on a paper account of its own.

You let a rule run, or stop it, on the page where you make rules. That works in another window or
program too, because the list is a small file that is looked at every few seconds. A rule that you
stop buys nothing more, and what it still holds is sold by its own conditions.
"""

import json
import logging
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from engine.own_rules import OwnRule, Shelf
from paper.account import Depth, Holding
from paper.fills import Contract

from .board import Board
from .own import LOOK_SECONDS, OwnModel
from .pair import pair_trials
from .record import trial_rules
from .trial import Rule, Setup, Trial

log = logging.getLogger("display")


class OwnTrial(Trial):
    """It buys and sells just as the rule does when it is chosen in both model lists."""

    def __init__(
        self,
        rule: OwnRule,
        history: Path,
        board: Board,
        folder: Path,
        depth: Callable[[Contract], Depth | None],
        mock: bool = False,
    ):
        self._model, self.stopping = OwnModel(rule, board, history), False
        self._best: float | None = None  # the best price since it was bought
        text = f"Your own rule. Sells {rule.text()['sell']}"
        shown = Rule(rule.id, rule.name, text, self._unused, (Setup(0),))
        super().__init__(shown, board, folder, depth, mock)
        if self.account.holding and self._state.exists():
            try:
                best = json.loads(self._state.read_text(encoding="utf-8")).get("best")
                self._best = None if best is None else float(best)
            except (ValueError, TypeError, AttributeError):
                log.warning("%s could not be read", self._state)

    def _save(self) -> None:
        state = {"setup": 0, "stopped": self._stopped, "best": self._best}
        self._saver.save(self._state, state)

    @staticmethod
    def _unused(*_):
        raise NotImplementedError("The rule looks at the whole board instead.")

    @property
    def busy(self) -> bool:
        return bool(self.account.holding or self.account.waiting)

    def signals(self) -> tuple[np.ndarray, np.ndarray]:
        way = np.zeros(self._judged + 1, int)
        way[-1] = self._model.way(self._board, {}, self._judged, self._risk())
        return way, np.zeros(self._judged + 1, int)

    def _buy(self, now: datetime, bar: int, finished: int) -> None:
        if not self.stopping:
            self._best = None
            super()._buy(now, bar, finished)

    def _strike(self, number: int) -> float | None:
        choice = self._model.strike
        return self._board.strike_by(choice, number) if choice else super()._strike(number)

    def _hit(self, held: Holding, setup: Setup, bid: float) -> bool:
        stop, target = self._model.levels(SimpleNamespace(entry=held.price, best=self._best))
        best = max(bid, held.price, self._best or 0)
        if best != self._best:
            self._best = best
            if self._model.rule.trail:  # a trailing stop must not start again with the app
                self._save()
        return bid <= max(stop, 0.05) or (target is not None and bid >= target)

    def _leaves(self, number: int, setup: Setup, finished: int) -> bool:
        side = self.account.holding.contract.side
        return self._model.leaves(SimpleNamespace(side=side, bar=self._bought_bar), finished)

    def snapshot(self, now: datetime) -> dict:
        return super().snapshot(now) | {"own": True, "stopping": self.stopping}


def fixed_trials(home: Path) -> dict:
    """For `Trials`: the rules and the trained models on trial, unless they are switched off."""
    return {"more": pair_trials(home)} if trial_rules(home) else {"rules": ()}


def running_rules(home: Path) -> Callable[..., Callable[[], list[Trial]]]:
    """For `Trials`: gives the trials of the rules you let run, as they are at that moment."""

    def make(board: Board, folder: Path, depth, mock: bool = False) -> Callable[[], list[Trial]]:
        shelf, trials, looked = Shelf(home), {}, [-LOOK_SECONDS]

        def now_running() -> list[Trial]:
            if time.monotonic() - looked[0] >= LOOK_SECONDS:
                looked[0] = time.monotonic()
                wanted = shelf.running()
                if set(wanted) - set(trials):
                    for rule in shelf.rules():
                        if rule.id in wanted and rule.id not in trials:
                            history = home / "data" / "history"
                            trials[rule.id] = OwnTrial(rule, history, board, folder, depth, mock)
                for id, trial in list(trials.items()):
                    trial.stopping = id not in wanted
                    if trial.stopping and not trial.busy:
                        del trials[id]
            return list(trials.values())

        return now_running

    return make
