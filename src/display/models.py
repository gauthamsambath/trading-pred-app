"""Which model says BUY and which one says SELL after a buy, chosen from two lists on the screen.

"Mixed" asks all of them, and one is enough. Every choice keeps the same safety net, which is in
`desk`: the stop, the 10% day loss and the sale before the close.

To add a trained pair, save it as `pair-b.json`, `pair-c.json` and so on beside `pair.json`. It
then appears in both lists. Any other model needs `id`, `name`, `text`, `index`, and `way` and
`says` for buying, or `leaves` and `holding_says` for selling, like the classes below.
"""

import json
import logging
from collections.abc import Sequence
from pathlib import Path

import numpy as np

from collector.config import CollectorError
from collector.files import Saver
from engine.pricing import CALL, PUT
from engine.risk import DayRisk
from engine.rules import fill

from .board import Board
from .pair import Brain, KronosBrain, load_brains, load_kronos
from .trial import LAST_BAR, RULES, Rule

log = logging.getLogger("display")

TREND, MIXED, KRONOS = "trend", "mixed", "kronos"
TREND_NAME = "Simple trend"
BUY_TEXT = {
    TREND: "Buys when its confidence is at or above the line for two full minutes. Not proven.",
    MIXED: "Asks every buy model. One is enough to buy. If one wants the call and another the put, "
    "it waits.",
}
SELL_TEXT = {
    TREND: "Fixed rules: the target if there is one, and the after-buy guide when that is on.",
    MIXED: "Asks every after-buy model. One is enough to sell.",
}
SAFETY = "The safety stop, the 10% day loss and the sale before the close always work."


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


class TrainedBuy:
    def __init__(self, letter: str, brain: Brain):
        self.id, self._brain, self.index = f"buy-{letter}", brain, brain.board.index.id
        self.name = f"model-recommend-{letter}"
        self.text = (
            f"Trained on real option prices up to {brain.pair.trained}. Buys only at its most "
            "hopeful moments, about once a day. Not proven."
        )

    def way(self, board: Board, readings: dict, finished: int, risk: DayRisk) -> int:
        return self._brain.way(finished, risk)

    def says(self, board: Board, readings: dict, finished: int, risk: DayRisk) -> str:
        return self._brain.buying_says(finished, risk)


class TrainedSell:
    def __init__(self, letter: str, brain: Brain):
        self.id, self._brain, self.index = f"sell-{letter}", brain, brain.board.index.id
        self.name = f"model-after-buy-{letter}"
        self.text = (
            f"Trained on real option prices up to {brain.pair.trained}. Sells when holding on "
            "looks worse than selling, which is rare: most trades run to the stop or to 3:29 pm. "
            "It is not made to take profits early. Not proven."
        )

    def leaves(self, held, finished: int) -> bool:
        return self._brain.leaves(*self._trade(held), finished)

    def holding_says(self, held, finished: int) -> str:
        return self._brain.holding_says(*self._trade(held), finished)

    @staticmethod
    def _trade(held) -> tuple[int, float, float, int]:
        return (CALL if held.side == "call" else PUT), held.strike, held.entry, held.bar


class KronosBuy(TrainedBuy):
    mixes = False

    def __init__(self, brain: KronosBrain):
        super().__init__(KRONOS, brain)
        self.name = "Kronos + trained buy"
        self.text = (
            f"The trained buy model with Kronos forecasts as extra inputs ({brain.version}). The "
            "forecasts were worked out beforehand. Not proven: on days Kronos had never seen, it "
            "was no reliable improvement."
        )


class KronosSell(TrainedSell):
    mixes = False

    def __init__(self, brain: KronosBrain):
        super().__init__(KRONOS, brain)
        self.name = "Kronos + trained after-buy"
        self.text = (
            f"The trained after-buy model with Kronos forecasts as extra inputs ({brain.version}). "
            "Sells when holding on looks worse than selling, which is rare. Not proven."
        )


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
    """The two lists, and what is chosen in them. For paper trades only."""

    def __init__(
        self,
        brains: dict[str, Brain] | None = None,
        file: Path | None = None,
        boards: Sequence[Board] = (),
        kronos: KronosBrain | None = None,
    ):
        """With a `file`, the choice is remembered when the app is closed."""
        brains = brains or {}
        self._buyers = [*map(RuleModel, RULES), *(TrainedBuy(k, b) for k, b in brains.items())]
        # The sell rules were only tested on Nifty 50.
        self._sellers = [SellRules(board) for board in boards if board.index.id == "NIFTY"]
        self._sellers += [TrainedSell(k, b) for k, b in brains.items()]
        if kronos:
            self._buyers.append(KronosBuy(kronos))
            self._sellers.append(KronosSell(kronos))
        self.chosen = {"buy": TREND, "sell": TREND}
        self._file, self._saver = file, Saver()
        if file and file.exists():
            try:
                saved = json.loads(file.read_text(encoding="utf-8"))
                for kind in self.chosen:
                    self.choose(kind, saved[kind], save=False)
            except (ValueError, KeyError, TypeError, CollectorError):
                log.warning("The models in %s are not all here, so check the choice", file.name)

    def _all(self, kind: str) -> list:
        return self._buyers if kind == "buy" else self._sellers

    def choose(self, kind, value, save: bool = True) -> None:
        if kind not in ("buy", "sell") or value not in {o["id"] for o in self.options(kind)}:
            raise CollectorError("That model is not on this computer.")
        self.chosen[kind] = value
        if self._file and save:
            self._saver.save(self._file, self.chosen)

    def options(self, kind: str) -> list[dict]:
        texts = BUY_TEXT if kind == "buy" else SELL_TEXT
        rows = [(TREND, TREND_NAME, texts[TREND])]
        rows += [(m.id, m.name, m.text) for m in self._all(kind)]
        rows += [(MIXED, "Mixed: any one model", texts[MIXED])]
        return [{"id": i, "name": n, "text": t} for i, n, t in rows]

    def uses_trend(self, kind: str) -> bool:
        return self.chosen[kind] in (TREND, MIXED)

    def active(self, kind: str, index: str) -> list:
        """The chosen models besides the simple trend that know this index."""
        chosen = self.chosen[kind]
        mixed = chosen == MIXED
        return [
            m
            for m in self._all(kind)
            if m.index == index and (chosen == m.id or mixed and getattr(m, "mixes", True))
        ]

    def names(self, ids: list[str]) -> str:
        known = {TREND: TREND_NAME} | {m.id: m.name for m in (*self._buyers, *self._sellers)}
        return " and ".join(known[i] for i in ids)

    def name(self, kind: str) -> str:
        """As it reads in the middle of a sentence."""
        if self.chosen[kind] == MIXED:
            return "any one model"
        return next(o["name"] for o in self.options(kind) if o["id"] == self.chosen[kind])

    def retry(self) -> None:
        self._saver.retry()


def on_this_computer(home: Path, boards: list[Board]) -> dict[str, Brain]:
    nifty = [board for board in boards if board.index.id == "NIFTY"]
    return load_brains(home, nifty[0]) if nifty else {}


def kronos_for(home: Path, boards: list[Board]) -> KronosBrain | None:
    """Only on a day that has forecasts on this computer."""
    nifty = [board for board in boards if board.index.id == "NIFTY"]
    return load_kronos(home, nifty[0]) if nifty else None
