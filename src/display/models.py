"""Which model says BUY and which one says SELL after a buy, chosen from two lists on the screen.

"Mixed" asks all of them, and one is enough. Every choice keeps the same safety net, which is in
`desk`: the stop, the 10% day loss and the sale before the close.

A trained pair is called by the date and time it was trained, so a new one that takes the place of
`pair.json` is easy to tell from the old one. To keep one beside it, save it as `pair-b.json`,
`pair-c.json` and so on. It then appears in both lists, but stays out of both kinds of Mixed: a
retrained copy mostly says what `pair.json` says, so asking both would count one opinion twice. Any
other model needs `id`, `name`, `text`, `index`, and `way` and `says` for buying, or `leaves` and
`holding_says` for selling, like the classes below.
"""

import json
import logging
from collections.abc import Sequence
from datetime import date
from pathlib import Path

import numpy as np

from collector.config import CollectorError
from collector.files import Saver
from engine.pricing import CALL, PUT
from engine.risk import DayRisk
from engine.rules import fill

from .board import Board
from .own import OwnModels
from .pair import Brain, load_brains
from .trial import LAST_BAR, RULES, Rule

log = logging.getLogger("display")

TREND, MIXED, STRICT = "trend", "mixed", "strict"
AVERAGE_LINE = 0.35  # what the average has to reach in Mixed. Chosen by Gautham from seven tested
AGREE_MINUTES = 5  # in strict Mixed, how far apart two models may say buy
TREND_NAME = "Simple trend"
BUY_TEXT = {
    TREND: "Buys when its confidence is at or above the line for two full minutes. Not proven.",
    MIXED: "Asks every buy model except your own rules, and takes the average: the simple trend’s "
    "own percentage, and 100% for yes or 0% for no from the others. Buys when it reaches "
    f"{AVERAGE_LINE * 100:.0f}% and beats the other side. Not proven.",
    STRICT: f"Buys when two or more buy models want the same side within {AGREE_MINUTES} minutes "
    "and none wants the other. Your own rules are not asked. In past tests this was not proven to "
    "beat one model alone.",
}
SELL_TEXT = {
    TREND: "Fixed rules: the target if there is one, and the after-buy guide when that is on.",
    MIXED: "Asks every after-buy model except your own rules. One is enough to sell.",
}
POINTS, HALF = "points", "keep-half"
FIRST_RISK = 0.02  # of the money in the account: what a trade may lose while there is no profit
STOP_TEXT = {
    POINTS: "Sells once the option has fallen a fixed number of points, or at the stop of your own "
    "rule when that sells.",
    HALF: "The next trade may lose half of today’s profit, or "
    f"{FIRST_RISK * 100:.0f}% of your money while there is none, charges included. It has no "
    "target. It starts again each day. In past tests it earned less than a 12-point stop.",
}
STOP_NAMES = {POINTS: "Fixed points", HALF: "Keep Half"}
# How many past buys ended in profit after charges, and how many there were, with each model alone:
# Nifty 50 on real option prices, 3 March 2023 to 28 December 2026, each held to a 12-point stop or
# 3:29 pm. The rules were found on these same days. The trained model never saw the day it traded.
PAST = {
    TREND: (192, 1099),
    "steady-1": (222, 1227),
    "midday-1": (47, 179),
    "midday-trend-1": (52, 204),
    MIXED: (92, 363),
    STRICT: (184, 880),
}
APART = " It is not asked in Mixed, because it is a retrained copy of the main one."
PAST_TRAINED = {  # by the last day a pair learned from
    date(2026, 12, 28): (60, 307),
    date(2026, 12, 31): (60, 307),
    date(2027, 1, 1): (60, 307),
}
SAFETY = "The safety stop, the 10% day loss and the sale before the close always work."
BY_HAND = (
    "You do the selling. At the safety stop and the 10% day loss the screen only says SELL. "
    "Whatever you still hold is sold just before the close."
)
BY_HAND_EXITS = (
    "The stop, and a target if there is one, sell at once by themselves. For the rest you do "
    "the selling: at the 10% day loss the screen only says SELL. Whatever you still hold is sold "
    "just before the close."
)


class RuleModel:
    """One of the fixed rules as a buy model. Its own exits are not used here."""

    def __init__(self, rule: Rule):
        self.id, self.name, self._rule = rule.id, rule.name, rule
        self.index = "NIFTY"  # the index it was searched on
        self.text = f"{rule.text.split(' Stop ')[0]} The stop here is the screen’s. Not proven."
        self._last: tuple[tuple, int] | None = None

    def way(self, board: Board, readings: dict, finished: int, risk: DayRisk) -> int:
        """1 for a call, -1 for a put, 0 for nothing, after the minute that just ended."""
        if not 0 <= finished <= LAST_BAR:
            return 0
        key = board.session.day, finished
        if self._last is None or self._last[0] != key:
            vol = fill(readings["implied_vol"].astype(float))
            way, _ = self._rule.signal(readings | {"close": fill(board.closes), "vol": vol})
            self._last = key, int(way[finished])
        return self._last[1]

    def says(self, board: Board, readings: dict, finished: int, risk: DayRisk) -> str:
        way = self.way(board, readings, finished, risk)
        return {1: "Buy the call.", -1: "Buy the put.", 0: "Nothing to buy now."}[way]


def _called(letter: str, brain: Brain) -> str:
    return f" {brain.pair.stamp}" if brain.pair.stamp else f"-{letter}"


class TrainedBuy:
    def __init__(self, letter: str, brain: Brain):
        self.id, self._brain, self.index = f"buy-{letter}", brain, brain.board.index.id
        self.name = f"model-recommend{_called(letter, brain)}"
        self.mixes = letter == "a"
        self.trained = date.fromisoformat(str(brain.pair.trained))
        self.text = (
            f"Trained on real option prices up to {brain.pair.trained}. Buys only at its most "
            "hopeful moments, about once a day. Not proven." + ("" if self.mixes else APART)
        )

    def way(self, board: Board, readings: dict, finished: int, risk: DayRisk) -> int:
        return self._brain.way(finished, risk)

    def says(self, board: Board, readings: dict, finished: int, risk: DayRisk) -> str:
        return self._brain.buying_says(finished, risk)

    def points(self, finished: int, risk: DayRisk) -> tuple[np.ndarray | None, float]:
        """The points it expects from a call and a put, and how many it needs to buy."""
        return self._brain.least(finished), self._brain.asks(risk)


class TrainedSell:
    def __init__(self, letter: str, brain: Brain):
        self.id, self._brain, self.index = f"sell-{letter}", brain, brain.board.index.id
        self.name = f"model-after-buy{_called(letter, brain)}"
        self.mixes = letter == "a"
        self.text = (
            f"Trained on real option prices up to {brain.pair.trained}. Sells when holding on "
            "looks worse than selling, which is rare: most trades run to the stop or to 3:29 pm. "
            "It is not made to take profits early. Not proven." + ("" if self.mixes else APART)
        )

    def leaves(self, held, finished: int) -> bool:
        return self._brain.leaves(*self._trade(held), finished)

    def holding_says(self, held, finished: int) -> str:
        return self._brain.holding_says(*self._trade(held), finished)

    @staticmethod
    def _trade(held) -> tuple[int, float, float, int]:
        return (CALL if held.side == "call" else PUT), held.strike, held.entry, held.bar


class SellRules:
    """A few fixed rules after a buy. Fixed on 30 December 2026: a change needs a new id."""

    AHEAD, SHARE = 20, 1 / 3  # option points, and the share of the best gain that may be lost

    def __init__(self, board: Board):
        self.id, self.name = "sell-rules-1", "Simple sell rules"
        self._board, self.index = board, board.index.id
        self.text = (
            f"Once a trade has been {self.AHEAD} points up, sells when a third of its best gain is "
            "lost. Otherwise it holds to the stop or 3:29 pm. It limits what a winner gives back. "
            "In past tests it did not earn more than holding on."
        )

    def _gains(self, held, finished: int) -> tuple[float, float] | None:
        """The best gain and the gain now, by the prices at the end of each minute."""
        side = CALL if held.side == "call" else PUT
        prices = self._board.path(side, held.strike)[held.bar : finished + 1]
        prices = prices[np.isfinite(prices)]
        return (
            (float(prices.max() - held.entry), float(prices[-1] - held.entry))
            if len(prices)
            else None
        )

    def leaves(self, held, finished: int) -> bool:
        gains = self._gains(held, finished)
        return bool(gains and gains[0] >= self.AHEAD and gains[1] <= gains[0] * (1 - self.SHARE))

    def holding_says(self, held, finished: int) -> str:
        gains = self._gains(held, finished)
        if gains is None:
            return "Just bought. It looks when the minute ends."
        best, now = gains
        if best < self.AHEAD:
            return (
                f"Best gain {max(best, 0):.1f} points. It starts to protect a gain at {self.AHEAD}."
            )
        mark = best * (1 - self.SHARE)
        return f"Best gain {best:.1f} points, now {now:.1f}. Sells at {mark:.1f} or less."


class Models:
    """The three lists, and what is chosen in them. For paper trades only."""

    def __init__(
        self,
        brains: dict[str, Brain] | None = None,
        file: Path | None = None,
        boards: Sequence[Board] = (),
        home: Path | None = None,
    ):
        """With a `file`, the choice is remembered when the app is closed. With a `home`, the
        rules you made yourself are in both lists."""
        brains = brains or {}
        self._buyers = [*map(RuleModel, RULES), *(TrainedBuy(k, b) for k, b in brains.items())]
        # The sell rules were only tested on Nifty 50.
        self._sellers = [SellRules(board) for board in boards if board.index.id == "NIFTY"]
        self._sellers += [TrainedSell(k, b) for k, b in brains.items()]
        nifty = [board for board in boards if board.index.id == "NIFTY"]
        self._own = OwnModels(home, nifty[0]) if home and nifty else None
        if self._own:
            self._own.refresh()
        self.chosen = {"buy": TREND, "sell": TREND, "stop": POINTS}
        self._file, self._saver = file, Saver()
        if file and file.exists():
            try:
                saved = json.loads(file.read_text(encoding="utf-8"))
                for kind in self.chosen:
                    # Files from before there was a choice of stop do not name one.
                    value = saved.get(kind, POINTS) if kind == "stop" else saved[kind]
                    self.choose(kind, value, save=False)
            except (ValueError, KeyError, TypeError, CollectorError):
                log.warning("The models in %s are not all here, so check the choice", file.name)

    def _all(self, kind: str) -> list:
        own = self._own.all if self._own else []
        return [*(self._buyers if kind == "buy" else self._sellers), *own]

    def choose(self, kind, value, save: bool = True) -> None:
        if kind not in self.chosen or value not in {o["id"] for o in self.options(kind)}:
            raise CollectorError("That model is not on this computer.")
        self.chosen[kind] = value
        if self._file and save:
            self._saver.save(self._file, self.chosen)

    def past(self, id: str) -> tuple[int, int] | None:
        """Past buys that ended in profit, and all of them. None if this was not tested."""
        model = next((m for m in self._buyers if m.id == id), None)
        return PAST_TRAINED.get(model.trained) if hasattr(model, "trained") else PAST.get(id)

    def options(self, kind: str) -> list[dict]:
        if kind == "stop":
            return [{"id": i, "name": n, "text": STOP_TEXT[i]} for i, n in STOP_NAMES.items()]
        texts = BUY_TEXT if kind == "buy" else SELL_TEXT
        rows = [(TREND, TREND_NAME, texts[TREND])]
        for m in self._all(kind):
            rows.append(
                (m.id, m.name, getattr(m, "sell_text", m.text) if kind == "sell" else m.text)
            )
        mixed = "Mixed: average of all models" if kind == "buy" else "Mixed: any one model"
        rows += [(MIXED, mixed, texts[MIXED])]
        if kind == "buy":
            rows += [(STRICT, "Strict Mixed: two must agree", texts[STRICT])]
        return [{"id": i, "name": n, "text": t} for i, n, t in rows]

    def uses_trend(self, kind: str) -> bool:
        return self.chosen[kind] in (TREND, MIXED, STRICT)

    def active(self, kind: str, index: str) -> list:
        """The chosen models besides the simple trend that know this index."""
        chosen, known = self.chosen[kind], [m for m in self._all(kind) if m.index == index]
        if chosen in (MIXED, STRICT):
            return [m for m in known if getattr(m, "mixes", True)]
        return [m for m in known if m.id == chosen]

    def names(self, ids: list[str]) -> str:
        known = {TREND: TREND_NAME} | {m.id: m.name for m in (*self._buyers, *self._all("sell"))}
        *most, last = [known[i] for i in ids] or [""]
        return f"{', '.join(most)} and {last}" if most else last

    def name(self, kind: str) -> str:
        """As it reads in the middle of a sentence."""
        if self.chosen[kind] == MIXED:
            return "the average of all models" if kind == "buy" else "any one model"
        if self.chosen[kind] == STRICT:
            return "two models together"
        return next(o["name"] for o in self.options(kind) if o["id"] == self.chosen[kind])

    def retry(self) -> None:
        self._saver.retry()
        self.look_again()

    def look_again(self, at_once: bool = False) -> None:
        """Take in the rules saved or removed on the rules page."""
        if self._own and self._own.refresh(at_once):
            for kind, value in self.chosen.items():
                if value not in {o["id"] for o in self.options(kind)}:
                    log.warning("Your chosen rule was removed, so %s is used", TREND_NAME)
                    self.choose(kind, TREND)


def on_this_computer(home: Path, boards: list[Board]) -> dict[str, Brain]:
    nifty = [board for board in boards if board.index.id == "NIFTY"]
    return load_brains(home, nifty[0]) if nifty else {}
