"""Decides what the screen says: wait, buy, hold or sell. Places no orders; `auto` does, on paper.

You trade in another app, and the screen follows those trades. The switch picks which app:
paper trades arrive by themselves from the paper trading window, and Zerodha trades from its
official API, or typed in while that is not set up. Each has its own trades, capital and daily
limits, so paper never affects real money.

Every index is followed all the time, and one is on screen. The daily limits count the trades of
all of them together, so changing the index never resets a loss.
"""

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta
from math import isfinite
from pathlib import Path

from collector.config import CollectorError
from collector.files import Saver
from collector.market import from_ms
from engine.costs import round_trip
from engine.day import OPEN_MINUTE
from engine.pricing import CALL, PUT
from engine.risk import CAUTION_AT, NORMAL, STOP_AT, DayRisk, Permission
from paper.account import charges
from paper.fills import BUY, Fill, TradeSource
from paper.fills import SELL as SOLD
from paper.window import LAST_MINUTES, SOLD_MINUTES
from zerodha.reader import Reader

from . import practice
from .board import Board
from .guide import AGAINST, AHEAD, STALLED, Choice, candle_signs, reach, trend_words, turned
from .models import (
    AGREE_MINUTES,
    AVERAGE_LINE,
    BY_HAND,
    BY_HAND_EXITS,
    FIRST_RISK,
    HALF,
    MIXED,
    POINTS,
    SAFETY,
    STRICT,
    TREND,
    TREND_NAME,
    Models,
)
from .recommended import Recommended
from .record import Exits
from .trial import SELL_BAR, SPARE

SIDES = {"call": CALL, "put": PUT}
PAPER, ZERODHA = "paper", "zerodha"
CLEARS_BELOW = 0.05  # BUY goes away once confidence is this far under the line
# Real trades keep shorter hours than paper ones: signals 9:30 to 14:30, sold by 15:10.
ZERODHA_FIRST = 9 * 60 + 30 - OPEN_MINUTE
ZERODHA_LAST = 14 * 60 + 30 - OPEN_MINUTE
ZERODHA_EXIT = 15 * 60 + 10 - OPEN_MINUTE
POINTS_LINE, PER_POINT = 0.6, 0.15  # where a needed number of points is drawn at the bars
FIRST_BAR = 5  # the trend rule needs five minutes of prices before it can say anything
QUIET = 5  # minutes without a better price before the band says so
EXIT_NOTE = "A suggestion only. In past tests, following it earned less than holding on."
TURNED_SHARE = 0.1  # sell early when holding is expected to lose this share of the stop
SAFETY_SALES = {
    "stop": "the safety stop",
    "time": "the end of the day",
    "loss": "the day’s loss limit",
}
SMALLEST_ROOM = 0.05  # option points between the best offer and a stop that is worth buying with
AT_ONCE = ("stop", "target")  # sold without asking, where `exits` says so
RULES = [
    ("Three wins in a row, and in profit", "52%"),
    ("Level or in profit", "55%"),
    ("Down 0 to 5%", "55 to 65%"),
    ("Down 5 to 10%", "65 to 75%"),
    ("Down 10% or more", "Stop for the day"),
]
AVERAGE_RULES = [  # for the average of all the models: as far apart as the ones above
    ("Three wins in a row, and in profit", "32%"),
    ("Level or in profit", "35%"),
    ("Down 0 to 5%", "35 to 45%"),
    ("Down 5 to 10%", "45 to 55%"),
    ("Down 10% or more", "Stop for the day"),
]
SELL = {
    "stop": "Your stop was hit. Sell now to keep the loss small.",
    "target": "Target reached. Sell and take the profit.",
    "time": "Time is up for today. Sell before the bank shares stop trading.",
    "turned": "The market has turned. Reaching the target is no longer likely enough to hold.",
    "protect": "After a good gain, the price fell back to what you paid. Sell now.",
    "trend": "The trend has been against you for two full minutes. Sell now.",
    "loss": "The day’s 10% loss limit is reached. Sell now.",
}


@dataclass
class Position:
    side: str
    strike: float
    lots: int
    entry: float
    bought_ms: int
    bar: int
    sell: str | None = None  # why it should be sold; stays until you sell
    bad_since_ms: int | None = None
    index: str = "BANKNIFTY"
    fees: float | None = None  # charges paid so far, when the trading app reports them
    best: float | None = None  # highest price it could have been sold at since it was bought
    best_ms: int | None = None
    advice: str | None = None  # why the after-buy guide would sell, or suggests to
    buyer: str = ""  # who bought it, when that was not you


@dataclass
class Book:
    """The day's trades in one trading app."""

    capital: float
    position: Position | None = None
    trades: list[dict] = field(default_factory=list)
    seen: int = 0  # fills already taken from the trading app
    others: list[Position] = field(default_factory=list)  # held too, but not on screen


@dataclass
class Live:
    """One index: its prices, and what its signals say now."""

    board: Board
    buy: dict[str, bool] = field(default_factory=lambda: dict.fromkeys(SIDES, False))
    said: dict[str, list[str]] = field(default_factory=lambda: {side: [] for side in SIDES})
    # For strict Mixed: the last finished bar in which each model wanted this side.
    votes: dict[str, dict[str, int]] = field(default_factory=lambda: {side: {} for side in SIDES})
    ways: dict[str, int] = field(default_factory=dict)  # what each model wanted at that minute
    scores: dict[str, float | None] = field(default_factory=dict)  # the simple trend's, then
    judged: int = -1  # last finished bar that was used for a signal
    readings: dict | None = None
    shown: dict[str, str] = field(default_factory=lambda: dict.fromkeys(SIDES, "OFF"))


def _part(trade: dict, held: Position) -> bool:
    """Whether this finished sale was a part of the trade that is still open."""
    return trade["bought_ms"] == held.bought_ms


def when(milliseconds: int) -> str:
    return from_ms(milliseconds).strftime("%I:%M").lstrip("0")


def _percent(value: float, line: float) -> str:
    """Rounded, but never so that it seems to reach a line that it is just below."""
    shown, needed = round(value * 100), round(line * 100)
    return f"{min(shown, needed - 1) if value < line - 1e-9 else shown}%"


def _points(value: float) -> str:
    return f"{value:+.2f}".replace("-", "−")


def _short(value: float, needs: float) -> str:
    """How far a promise is from the points it needs. Never nothing while it is still short."""
    return "Reached" if value >= needs else f"{max(needs - value, 0.01):.2f}"


def _bars(line: float | None, needs: str, note: str, shown: dict[str, tuple]) -> dict:
    sides = {side: shown.get(side, (None, "–")) for side in SIDES}
    return {
        "line": line,
        "needs": needs,
        "note": note,
        "sides": {side: {"level": level, "text": text} for side, (level, text) in sides.items()},
    }


class Desk:
    def __init__(
        self,
        boards: list[Board],
        mock: bool,
        file: Path,
        paper: TradeSource | None = None,
        untested: bool = True,
        record: Callable[[dict], None] = lambda row: None,
        zerodha: Reader | None = None,
        replay: bool = False,
        ride: bool = False,
        exits: dict[str, Exits] | None = None,
        models: Models | None = None,
        recommended: Recommended | None = None,
    ):
        """The first board is on screen at the start. `untested` lets the trend rule
        give signals for paper trades on live prices. `replay` is for a past day, where only
        paper trades make sense. `ride` holds paper trades without a profit target, until the
        stop or the end of the day. `exits` gives an index its own stop and target for paper trades,
        and those are sold at once when touched. `models` are the ones that can be chosen for paper
        trades. `recommended` holds what was shown earlier today, before the app was opened again.
        """
        self.live = {board.index.id: Live(board) for board in boards}
        self._chosen = boards[0].index.id
        self.mock, self._replay = mock, replay
        self._file, self._paper, self._untested, self._keep = file, paper, untested, record
        self._zerodha, self._ride, self._exits = zerodha, ride, exits or {}
        self.models = models or Models(boards=boards)
        self.hands_free = False  # whether auto mode acts on what the screen says
        self._buyer = ""  # who asked for the paper order that is on its way
        self.guide = Choice()  # for paper trades only, because its rules are not proven
        self.recommended = recommended or Recommended()
        self._saver = Saver()
        self.books = {name: self._load(self._path(name)) for name in (PAPER, ZERODHA)}
        self._finish_earlier()
        self.following = PAPER if paper and not self.books[ZERODHA].position else ZERODHA

    def _record(self, row: dict) -> None:
        self.recommended.add(row)
        self._keep(row)

    @property
    def _book(self) -> Book:
        return self.books[self.following]

    @property
    def position(self) -> Position | None:
        return self._book.position

    @property
    def index(self) -> str:
        """What is on screen. While you hold an option it is always that option's index."""
        return self.position.index if self.position else self._chosen

    @property
    def _automatic(self) -> bool:
        """Nothing is typed in for the app being followed."""
        return self.following == PAPER or bool(self._zerodha and self._zerodha.linked)

    def _clear_signals(self) -> None:
        for live in self.live.values():
            live.buy, live.said = dict.fromkeys(SIDES, False), {side: [] for side in SIDES}
            live.ways = {}

    @property
    def _strict(self) -> bool:
        """Whether two models have to agree before a paper trade is bought."""
        return self.following == PAPER and self.models.chosen["buy"] == STRICT

    @property
    def _by_hand(self) -> bool:
        """Whether you sell paper trades, apart from the stop and target set for them."""
        return not (self.hands_free or (self.guide.on and self.guide.full))

    @property
    def trades(self) -> list[dict]:
        return self._book.trades

    @property
    def capital(self) -> float:
        return self._book.capital

    def _signals(self, name: str) -> bool:
        """The trend rule is untested, so on live prices it may only guide paper trades."""
        return self.mock or (name == PAPER and self._untested)

    def _rides(self, name: str) -> bool:
        return self._ride and name == PAPER

    # The chosen models. They are for paper trades, so the simple trend stays for the rest.

    def _uses_trend(self, kind: str, name: str | None = None) -> bool:
        return (name or self.following) != PAPER or self.models.uses_trend(kind)

    def _buyers(self, live: Live) -> list:
        return self.models.active("buy", live.board.index.id) if self.following == PAPER else []

    def _asked(self, live: Live) -> int:
        """How many buy models are asked, or 0 when just one decides."""
        others = len(self._buyers(live))
        return 1 + others if others and self._uses_trend("buy") else 0

    def _averages(self, live: Live) -> bool:
        """Whether a buy follows the average of all the models."""
        return self.models.chosen["buy"] == MIXED and self._asked(live) > 0

    def _line(self, live: Live) -> float | None:
        """What the bars on screen have to reach. None when nothing may be bought today."""
        allowed = self.permission(live)
        if not allowed or not self._averages(live):
            return allowed.line if allowed else None
        # It rises after losses and drops on a winning streak, as much as the usual line does.
        rise = self.risk(live).permission(0)
        return AVERAGE_LINE + rise.line - NORMAL if rise else None

    def _average(self, live: Live, side: str) -> float | None:
        """The plain average of all the models at the end of the last minute."""
        if live.scores.get(side) is None:
            return None
        shares = self._shares(live, side)
        return sum(shares.values()) / len(shares)

    def _counted(self, live: Live, side: str) -> list[str]:
        """The models whose votes count for this side in strict Mixed. Two or more always mean
        BUY, unless another model wants the other side."""
        recent = self._recent(live, side)
        if live.buy[side] or len(recent) < 2:
            return recent
        # Two wanted it lately, but it is no BUY: only those that still want it count.
        return [name for name in recent if live.votes[side][name] == live.judged]

    def _meter(self, live: Live, now: datetime) -> dict:
        """The two bars: what the chosen model needs to buy, and how close each side is now.

        Every kind of model is shown in what it really works with: percent, votes, points, or
        just yes and no. `line` and `level` are heights, from 0 to 1.
        """
        allowed, line, asked = self.permission(live), self._line(live), self._asked(live)
        bar, models = live.board.bar(now), self._buyers(live)
        if not self._signals(self.following):
            return _bars(None, "", "", {})
        if not (self._uses_trend("buy") or models):
            return _bars(None, "", f"It does not know {self._name(live.board.index.id)}", {})
        if allowed is None or line is None:
            return _bars(1, "No trades", "", {})
        if self._strict and asked:
            count = {side: len(self._counted(live, side)) for side in SIDES}
            shown = {side: (n / asked, f"{n} of {asked}") for side, n in count.items()}
            note = f"Said buy in the last {AGREE_MINUTES} minutes"
            return _bars(2 / asked, f"Needs 2 of {asked}", note, shown)
        if self._uses_trend("buy"):
            share = {
                side: self._average(live, side) if asked else self._confidence(live, side, bar)
                for side in SIDES
            }
            shown = {k: (v, _percent(v, line)) for k, v in share.items() if v is not None}
            note = f"Average of {asked} models" if asked else f"{TREND_NAME}’s confidence"
            return _bars(line, f"Needs {line * 100:.0f}%", note, shown)
        (model,) = models
        if hasattr(model, "points"):
            least, needs = model.points(live.judged, self.risk(live))
            shown = {
                side: (min(max(POINTS_LINE + PER_POINT * (v - needs), 0.0), 1.0), _short(v, needs))
                for side, v in zip(SIDES, () if least is None else least, strict=False)
                if isfinite(v)
            }
            note = "Points short of its buying mark"
            return _bars(POINTS_LINE, f"Buys at {_points(needs)} points", note, shown)
        off = all(self._closed(live, side, now) for side in SIDES)
        says = {side: bool(live.said[side]) for side in SIDES}
        shown = {} if off else {k: (float(v), "Yes" if v else "No") for k, v in says.items()}
        return _bars(1, "Needs a yes", "This model only says yes or no", shown)

    def _sellers(self, name: str, held: Position) -> list:
        return self.models.active("sell", held.index) if name == PAPER else []

    def _leaving(self, name: str, held: Position) -> list[str]:
        """The trained models that say to sell, after the minute that just ended."""
        finished = self.live[held.index].judged
        return [m.id for m in self._sellers(name, held) if m.leaves(held, finished)]

    def choose_model(self, kind, value) -> None:
        self.models.choose(kind, value)
        if kind == "buy":
            self._clear_signals()
            for live in self.live.values():
                live.votes = {side: {} for side in SIDES}
        elif (held := self.books[PAPER].position) and (
            not self._certain(held) or kind == "stop" and held.sell in AT_ONCE
        ):
            held.sell = held.bad_since_ms = None  # the earlier model's reason no longer counts

    def model_choices(self, now: datetime) -> dict:
        """The two lists on screen, and what the chosen models say now."""
        live, held = self.live[self.index], self.books[PAPER].position
        board, risk = live.board, self.risk(live)
        buying = []
        if self.following == PAPER and live.readings is not None:
            buying = [
                {"name": m.name, "text": m.says(board, live.readings, live.judged, risk)}
                for m in self._buyers(live)
            ]
            if self.models.chosen["buy"] in (MIXED, STRICT):
                buying.insert(0, {"name": TREND_NAME, "text": self._trend_says(live, now)})
            if self._strict:
                buying.insert(0, {"name": "Agreement", "text": self._votes_say(live)})
        selling = []
        if held:
            finished = self.live[held.index].judged
            selling = [
                {"name": m.name, "text": m.holding_says(held, finished)}
                for m in self._sellers(PAPER, held)
            ]
        by_hand = BY_HAND_EXITS if self._at_once(self.index) else BY_HAND
        result = {"safety": by_hand if self._by_hand else SAFETY}
        for kind, says in (("buy", buying), ("sell", selling)):
            if not (self.models.uses_trend(kind) or self.models.active(kind, board.index.id)):
                only = "nothing is bought" if kind == "buy" else "only the safety rules sell"
                name = self._name(board.index.id)
                says = [{"name": name, "text": f"This model does not know it, so {only}."}]
            chosen, options = self.models.chosen[kind], self.models.options(kind)
            result[kind] = {"chosen": chosen, "options": options, "says": says}
        result["stop"] = {
            "chosen": self.models.chosen["stop"],
            "options": self.models.options("stop"),
            "says": [self._stop_says(live, held)],
        }
        if self._asked(live) and buying:
            result["buy"] |= self._each(live, buying[-self._asked(live) :])
        return result

    def _each(self, live: Live, says: list[dict]) -> dict:
        """What every model asked says, for the part under the bars that opens."""
        ids = [TREND, *(m.id for m in self._buyers(live))]
        shares = {side: self._shares(live, side) for side in SIDES}
        counted = {side: self._counted(live, side) if self._strict else [] for side in SIDES}
        return {
            "past": self.models.past(self.models.chosen["buy"]),
            "each": [
                line
                | {
                    "shares": {side: shares[side][name] for side in SIDES},
                    "wants": [side for side in SIDES if name in counted[side]],
                    "past": self.models.past(name),
                }
                for name, line in zip(ids, says, strict=True)
            ],
        }

    def _shares(self, live: Live, side: str) -> dict[str, float]:
        """Each model's percentage for this side at the end of the last minute, as a share. The
        simple trend has its own. The others only say yes or no, so they are 1 or 0."""
        ways, sign = live.ways, 1 if side == "call" else -1
        trend = live.scores.get(side) or 0.0
        return {TREND: trend} | {m.id: float(ways.get(m.id) == sign) for m in self._buyers(live)}

    def _votes_say(self, live: Live) -> str:
        call, put = (self.models.names(self._recent(live, side)) or "nobody" for side in SIDES)
        return f"In the last {AGREE_MINUTES} minutes, {call} for the call and {put} for the put."

    def _trend_says(self, live: Live, now: datetime) -> str:
        allowed = self.permission(live)
        bar = live.judged if self._asked(live) else live.board.bar(now)
        call, put = (self._confidence(live, side, bar) for side in SIDES)
        if allowed is None:
            return "The day’s loss limit is reached."
        if call is None or put is None:
            return "Waiting for enough prices."
        if self._averages(live):
            return f"Call {call * 100:.0f}%, put {put * 100:.0f}% when the last minute ended."
        needs = f"Buys after two minutes at {allowed.line * 100:.0f}% or more."
        return f"Call {call * 100:.0f}%, put {put * 100:.0f}%. {needs}"

    # The day so far

    def risk(self, live: Live) -> DayRisk:
        """All of today's trades count, whichever index they were in."""
        risk = DayRisk(self.capital, live.board.settings.lots)
        for trade in self.trades:
            risk.record(trade["rupees"])
        return risk

    def break_even(self, live: Live) -> float:
        """Win rate at which a trade with this target and stop earns nothing."""
        board = live.board
        strike = board.strike(CALL)
        quote = board.quote(CALL, strike) if strike else None
        s, units = board.settings, board.lot_size
        paid = quote.buy_at if quote else s.max_premium
        gain = paid + s.target_points
        drop = max(paid - s.stop_points, 0.05)
        win = s.target_points - 2 * s.slippage_points - round_trip(paid, gain, units) / units
        loss = s.stop_points + 2 * s.slippage_points + round_trip(paid, drop, units) / units
        return float(loss / (win + loss)) if win > 0 else 1.0

    def permission(self, live: Live) -> Permission | None:
        if any(trade["why"] == "loss" for trade in self.trades):
            return None  # the sale itself can bring back a few rupees
        return self.risk(live).permission(self.break_even(live))

    def _lots(self, live: Live, premium: float) -> int:
        """Lots allowed right now that today's money can also pay for."""
        allowed, size, risk = self.permission(live), live.board.lot_size, self.risk(live)
        if not allowed:
            return 0
        if self.following == PAPER:
            # All the lots today's money buys, with a little kept back for a rising price.
            money, cost = self.capital + risk.result, premium * size
            return max(int(money * (1 - SPARE) // cost), int(money >= cost))
        return risk.lots_that_fit(premium, size, allowed.lots)

    # Signals

    def _closed(self, live: Live, side: str, now: datetime) -> str:
        """Why nothing can be bought on this side, or an empty string."""
        board, settings = live.board, live.board.settings
        bar = board.bar(now)
        if self.position:
            return f"You are holding a {self.position.side}. Sell it before the next trade."
        if self.permission(live) is None:
            return "The day’s loss limit is reached."
        if not self._signals(self.following):
            return "No model has passed its tests yet, so there are no signals on real prices."
        if not (self._uses_trend("buy") or self._buyers(live)):
            return f"{self.models.name('buy')} does not know {self._name(board.index.id)}."
        if self._strict and not self._buyers(live):
            return f"Only one model knows {self._name(board.index.id)}, so two can never agree."
        first = FIRST_BAR if self.mock or self.following == PAPER else ZERODHA_FIRST
        if bar < first:
            left = first - bar
            return f"Watching the first prices. Signals can start in about {left} min."
        if self.following == PAPER:
            if board.left(now) <= LAST_MINUTES:
                return "The market is about to close."
            if now >= board.session.cash_end:
                return (
                    "The shares have stopped trading, so there are no new signals today. "
                    "You can still buy in the paper trading window."
                )
        elif bar > ZERODHA_LAST:
            return "It is too late in the day for a new trade."
        if not board.index_fresh(now):
            return "Prices have stopped arriving."
        quote = board.quote(SIDES[side], board.strike(SIDES[side]))
        if quote is None:
            return "No price for this option yet."
        if not board.suits(SIDES[side]):
            if board.wanted:
                return "The strike your rule wants has no price right now."
            return f"No option up to ₹{settings.max_premium:,.0f} moves enough with the index."
        if quote.bid and quote.ask and quote.ask - quote.bid > 4 * settings.slippage_points:
            return "Buyers and sellers are too far apart right now."
        if not self._lots(live, quote.buy_at):
            cost, cash = quote.buy_at * board.lot_size, self.risk(live).cash
            return f"One lot costs ₹{cost:,.0f}. You have ₹{cash:,.0f} for trades today."
        return ""

    def _confidence(self, live: Live, side: str, bar: int) -> float | None:
        """Only the simple trend has a confidence in percent."""
        shown = self._signals(self.following) and self._uses_trend("buy")
        return self._score(live, side, bar) if shown else None

    def _score(self, live: Live, side: str, bar: int) -> float | None:
        if live.readings is None or not 0 <= bar < len(live.readings["vix"]):
            return None
        trend = practice.trend(live.readings, bar)
        return None if trend is None else practice.chance(trend if side == "call" else -trend)

    def trend_chance(self, index: str, side: str, now: datetime) -> float | None:
        """The simple trend's confidence, whichever model is chosen."""
        live = self.live[index]
        return self._score(live, side, live.board.bar(now))

    def update(self, now: datetime, shown_only: bool = False) -> None:
        """Call this about twice a second. With `shown_only`, the signals of an index that is not
        on screen wait. A fast replay does that inside a minute, because they take most time."""
        self._saver.retry()
        self.models.retry()
        self.follow()
        judged = {n: live for n, live in self.live.items() if not shown_only or n == self.index}
        finished = {name: self._judge(live, now) for name, live in judged.items()}
        self._watch_all(now)
        for name, book in self.books.items():
            urgent = next((held for held in book.others if held.sell), None)
            if urgent and not book.position.sell:
                # The option that should be sold is the one to have on screen.
                book.others[book.others.index(urgent)] = book.position
                book.position = urgent
                self._save(name)
        for name, live in judged.items():
            self._note(live, now, finished[name])

    def watch(self, now: datetime) -> None:
        """Only look whether what is held should be sold. A replay does this every second."""
        self.follow()
        self._watch_all(now)

    def _watch_all(self, now: datetime) -> None:
        for name, book in self.books.items():
            for held in (book.position, *book.others):
                if held:
                    self._watch(name, held, now)

    def _judge(self, live: Live, now: datetime) -> bool:
        """Decide what may be bought in one index. True if a minute has just ended."""
        bar = live.board.bar(now)
        wishes = [m.strike for m in self._buyers(live) if getattr(m, "strike", None)]
        live.board.wanted = wishes[0] if wishes else None
        live.readings = live.board.readings() if live.board.spot else None
        allowed, new = self.permission(live), bar - 1 > live.judged
        closed = {side: bool(self._closed(live, side, now)) for side in SIDES}
        if new:
            live.scores = {side: self._confidence(live, side, bar - 1) for side in SIDES}
        if self._strict:
            self._judge_strict(live, bar, allowed, new, closed)
            return new
        if new:
            live.ways = self._ways(live, bar - 1) if not all(closed.values()) else {}
        ways = live.ways
        if self._averages(live):
            self._judge_average(live, allowed, closed)
            live.judged = bar - 1
            return new
        for side in SIDES:
            if closed[side]:
                live.said[side] = []
                continue
            said = [TREND] if self._trend_buys(live, side, bar, allowed, new) else []
            if new:
                said += [m for m, way in ways.items() if way == (1 if side == "call" else -1)]
            else:
                said += [m for m in live.said[side] if m != TREND]
            live.said[side] = said
        # When one model wants the call and another the put, nothing is bought.
        agreed = not all(live.said.values())
        live.buy = {side: bool(said) and agreed for side, said in live.said.items()}
        live.judged = bar - 1
        return new

    def _judge_average(
        self, live: Live, allowed: Permission | None, closed: dict[str, bool]
    ) -> None:
        """As in its test: BUY when the average reaches the line and beats the other side."""
        for side, sign in (("call", 1), ("put", -1)):
            if closed[side]:  # a yes from before does not come back when this opens again
                live.ways = {name: way for name, way in live.ways.items() if way != sign}
        line = self._line(live)
        average = {side: self._average(live, side) or 0.0 for side in SIDES}
        for side, other in (("call", "put"), ("put", "call")):
            live.buy[side] = bool(
                allowed
                and line is not None
                and not closed[side]
                and average[side] >= line - 1e-9
                and average[side] > average[other]
            )
            shares = self._shares(live, side) if live.buy[side] else {}
            live.said[side] = [
                name
                for name, share in shares.items()
                if share >= (allowed.line if name == TREND else 1)
            ]

    def _judge_strict(
        self, live: Live, bar: int, allowed: Permission | None, new: bool, closed: dict[str, bool]
    ) -> None:
        """As in its test: decided when a minute ends, and it counts while an option is held too."""
        if new:
            now = self._vote(live, bar - 1, allowed) if allowed and live.readings else {}
            wanted = [side for side in SIDES if now.get(side)]
            live.said = {side: [] for side in SIDES}
            if len(wanted) == 1 and len(names := self._recent(live, wanted[0], bar - 1)) >= 2:
                live.said[wanted[0]] = names
        for side in SIDES:
            if closed[side]:
                live.said[side] = []
        live.buy = {side: bool(said) for side, said in live.said.items()}
        live.judged = bar - 1

    def _vote(self, live: Live, finished: int, allowed: Permission) -> dict[str, list[str]]:
        """Who wants each side at the end of this minute. It is remembered in `votes`."""
        ways, now = self._ways(live, finished), {}
        live.ways = ways
        for side, sign in (("call", 1), ("put", -1)):
            now[side] = [name for name, way in ways.items() if way == sign]
            before, last = (self._confidence(live, side, b) for b in (finished - 1, finished))
            if before is not None and last is not None:
                stays = live.votes[side].get(TREND) == finished - 1
                if min(before, last) >= allowed.line or (
                    stays and last >= allowed.line - CLEARS_BELOW
                ):
                    now[side].insert(0, TREND)
            live.votes[side] |= dict.fromkeys(now[side], finished)
        return now

    @staticmethod
    def _recent(live: Live, side: str, finished: int | None = None) -> list[str]:
        """The models that wanted this side in the last few minutes."""
        since = (live.judged if finished is None else finished) - AGREE_MINUTES
        return [name for name, bar in live.votes[side].items() if bar >= since]

    def _trend_buys(self, live: Live, side: str, bar: int, allowed: Permission, new: bool) -> bool:
        chance = self._confidence(live, side, bar)
        if chance is None or chance < allowed.line - CLEARS_BELOW:
            return False
        # Like the backtest: BUY needs two finished minutes in a row at or above the line.
        if new:
            pair = [self._confidence(live, side, b) for b in (bar - 2, bar - 1)]
            if None not in pair and min(pair) >= allowed.line:
                return True
        return TREND in live.said[side]

    def _ways(self, live: Live, finished: int) -> dict[str, int]:
        """What the chosen models besides the simple trend want: 1 a call, -1 a put."""
        last = self.trades[-1] if self.trades else None
        if live.readings is None or (
            last and last["why"] == "stop" and finished <= last["bars"][1]
        ):
            return {}  # the minute of a stop is over before the next buy, as in their tests
        risk = self.risk(live)
        return {m.id: m.way(live.board, live.readings, finished, risk) for m in self._buyers(live)}

    def _watch(self, name: str, held: Position, now: datetime) -> None:
        live = self.live[held.index]
        quote = live.board.quote(SIDES[held.side], held.strike)
        if quote and (held.best is None or quote.sell_at > held.best):
            held.best, held.best_ms = quote.sell_at, int(now.timestamp() * 1000)
        self._advise(name, held, now)
        if name == PAPER and self._at_once(held.index) and quote and held.sell not in AT_ONCE:
            stop, target = self._first_levels(held, name)
            if touched := (
                "stop" if quote.sell_at <= stop
                else "target" if target is not None and quote.sell_at >= target
                else None
            ):  # fmt: skip
                held.sell = touched  # it counts for more than any reason that is only shown
                self._save(name)
        if held.sell:
            return
        reason = None
        if now >= self._time_up(name, live.board):
            reason = "time"
        elif self._sellers(name, held) and held.bar < SELL_BAR <= live.board.bar(now):
            reason = "time"  # the trained models learned to be out by 3:29 pm
        if quote and name == PAPER and self._day_lost(held, quote.sell_at):
            reason = "loss"
        if quote:
            bid, (stop, target) = quote.sell_at, self._first_levels(held, name)
            if bid <= stop:
                reason = "stop"
            elif target is None or self._at_once(held.index) and name == PAPER:
                pass  # let it run, or until it touches one of the two
            elif bid >= target:
                reason = "target"
            elif not self._uses_trend("sell", name):
                pass  # its target is fixed, and only the simple trend judges the chance of it
            elif (chance := self._holding(name, held, bid, now)) is not None:
                worth = chance * (target - bid) - (1 - chance) * (bid - stop)
                now_ms = int(now.timestamp() * 1000)
                if worth >= -TURNED_SHARE * live.board.settings.stop_points:
                    held.bad_since_ms = None
                elif held.bad_since_ms is None:
                    held.bad_since_ms = now_ms
                elif now_ms - held.bad_since_ms >= 60_000:
                    reason = reason or "turned"
        if reason:
            held.sell = reason
            self._save(name)

    def _day_lost(self, held: Position, bid: float) -> bool:
        """Whether selling now would end the day at its loss limit."""
        book = self.books[PAPER]
        result = sum(t["rupees"] for t in book.trades) + self._rupees(held, bid)
        return result <= -STOP_AT * book.capital

    @staticmethod
    def _time_up(name: str, board: Board) -> datetime:
        """When whatever is still held should be sold. Paper trades can use the whole day. The
        others keep a time that leaves room to sell by hand."""
        if name == PAPER:
            return board.close - timedelta(minutes=LAST_MINUTES)
        return board.session.start + timedelta(minutes=ZERODHA_EXIT)

    def levels(self, held: Position, name: str | None = None) -> tuple[float, float | None]:
        """Stop and target, in the app being followed unless `name` is given. The target is None
        when winners may run. The after-buy guide may have moved the stop closer."""
        name = name or self.following
        stop, target = self._first_levels(held, name)
        return (held.entry if self._protected(name, held) else stop), target

    def _first_levels(self, held: Position, name: str) -> tuple[float, float | None]:
        stop, target = self._fixed_levels(held, name)
        if name != PAPER or not self._keeps_half:
            return stop, target
        # It has no target of its own. One of your own rules, chosen for selling, keeps its target.
        own = any(hasattr(m, "levels") for m in self._sellers(name, held))
        return self._half_stop(held), target if own else None

    def _fixed_levels(self, held: Position, name: str) -> tuple[float, float | None]:
        # One of your own rules, chosen for selling, brings the stop and target it was tested with.
        own = [m for m in self._sellers(name, held) if hasattr(m, "levels")]
        if own:
            return own[0].levels(held)
        if name == PAPER and (fixed := self._exits.get(held.index)):
            target = None if fixed.target is None else held.entry + fixed.target
            return max(held.entry - fixed.stop, 0.05), target
        s = self.live[held.index].board.settings
        runs = self._rides(name) or not self._uses_trend("sell", name)
        target = None if runs else held.entry + s.target_points
        return max(held.entry - s.stop_points, 0.05), target

    # Keep Half: what a trade may lose follows from what today's trades made before it

    @property
    def _keeps_half(self) -> bool:
        return self.models.chosen["stop"] == HALF

    def _at_once(self, index: str) -> bool:
        """Whether the stop and target of a paper trade sell without asking."""
        return self._keeps_half or index in self._exits

    def _may_lose(self, held: Position | None = None) -> tuple[float, float]:
        """Rupees the trade may lose after charges, and today's result before it."""
        book = self.books[PAPER]
        before = sum(t["rupees"] for t in book.trades if not held or not _part(t, held))
        # Less than half a rupee is no profit, only the rest of a sum.
        most = before / 2 if before >= 0.5 else FIRST_RISK * max(book.capital + before, 0)
        return most, before

    def _half_stop(self, held: Position) -> float:
        """The price at which selling loses what the trade may lose. It can be above the price
        paid, when half of the profit is less than the charges."""
        most, _ = self._may_lose(held)
        # What was already sold of this same trade counts towards it.
        most += sum(t["rupees"] for t in self.books[PAPER].trades if _part(t, held))
        units = held.lots * self.live[held.index].board.lot_size
        price = held.entry
        for _ in range(4):  # the charges depend on the price a little
            costs = (price - held.entry) * units - self._rupees(held, price)
            price = max(held.entry + (costs - most) / units, 0.05)
        return price

    def paper_no_room(self, index: str, side: str, strike: float, lots: int) -> str:
        """Why Keep Half would sell this buy again at once, or an empty string. Auto mode waits
        for that. By hand you are warned first, and can still buy."""
        board = self.live[index].board
        quote = board.quote(SIDES[side], strike)
        if not self._keeps_half or not quote:
            return ""
        fee = charges("buy", quote.buy_at, lots * board.lot_size)
        held = Position(side, strike, lots, quote.buy_at, -1, -1, index=index, fees=fee)
        if self._half_stop(held) <= quote.sell_at - SMALLEST_ROOM:
            return ""
        most, before = self._may_lose()
        if before < 0.5:
            return (
                f"₹{most:,.0f} does not cover the charges and the gap between prices, so a new "
                "trade would be sold at once."
            )
        return (
            f"Half of today’s ₹{before:,.0f} profit does not cover the charges and the gap "
            "between prices, so a new trade would be sold at once."
        )

    def _stop_says(self, live: Live, held: Position | None) -> dict:
        """The line under the list of stops: what it means for this trade, or for the next."""
        name = "This trade" if held else "Next trade"
        if not self._keeps_half:
            if held:
                stop = self._fixed_levels(held, PAPER)[0]
                return {"name": name, "text": f"Stop at ₹{stop:,.2f}."}
            index = live.board.index
            fixed = self._exits.get(index.id)
            points = fixed.stop if fixed else live.board.settings.stop_points
            return {"name": name, "text": f"{points:g} points on {index.name}."}
        most, before = self._may_lose(held)
        why = f"half of the ₹{before:,.0f} made" if before >= 0.5 else "no profit to halve yet"
        text = f"May lose ₹{most:,.0f} ({why})."
        if held:
            return {"name": name, "text": f"{text} Stop at ₹{self._half_stop(held):,.2f}."}
        board = live.board
        for side, number in SIDES.items():
            strike = board.strike(number)
            quote = board.quote(number, strike) if strike else None
            lots = self._lots(live, quote.buy_at) if quote else 0
            if lots and self.paper_no_room(board.index.id, side, strike, lots):
                text += f" With {lots} lot{'s' if lots > 1 else ''} it would be sold at once."
                text += " Auto mode waits."
                break
        return {"name": name, "text": text}

    # The after-buy guide

    def _guides(self, name: str) -> bool:
        return self.guide.on and name == PAPER

    def _protected(self, name: str, held: Position) -> bool:
        """Once it has been up by the target, a trade should not end as a loss."""
        gain = self.live[held.index].board.settings.target_points
        guided = self._guides(name) and self._uses_trend("sell", name)
        return guided and held.best is not None and held.best >= held.entry + gain

    def _trend(self, held: Position, bar: int) -> float | None:
        """Above zero is good for the option that is held."""
        readings = self.live[held.index].readings
        if readings is None or not 0 <= bar < len(readings["vix"]):
            return None
        trend = practice.trend(readings, bar)
        return trend if trend is None or held.side == "call" else -trend

    def _advise(self, name: str, held: Position, now: datetime) -> None:
        """Whether the guide would sell, or suggests to. Falling back to the price paid stays a
        reason until it is sold. The others end when the trend changes or a better price comes. They
        are watched whichever model decides, because the models rarely sell early."""
        before = held.advice
        if not self._guides(name):
            held.advice = None
        elif before != "protect" or not self._uses_trend("sell", name):
            board = self.live[held.index].board
            quote = board.quote(SIDES[held.side], held.strike)
            bars = [n for n in (board.bar(now) - 2, board.bar(now) - 1) if n >= held.bar]
            if quote and self._protected(name, held) and quote.sell_at <= held.entry:
                held.advice = "protect"
            elif not board.index_fresh(now):
                pass
            elif turned([self._trend(held, n) for n in bars]):
                held.advice = "trend"
            elif self._waited(held, now) >= STALLED:
                held.advice = "slow"
            else:
                held.advice = None
        if held.advice != before:
            self._save(name)

    def _why_sell(self, name: str, held: Position) -> str | None:
        """Why the screen says SELL: the stop, the target or the close, a model, or the guide."""
        if held.sell:
            return held.sell
        if self._leaving(name, held):
            return "model"
        if not self._guides(name) or not self._uses_trend("sell", name):
            return None
        only_said = held.advice == "slow" or (held.advice == "trend" and not self.guide.early)
        return None if only_said else held.advice

    def _sell_text(self, name: str, held: Position, reason: str) -> str:
        if reason != "model":
            return SELL[reason]
        return f"{self.models.names(self._leaving(name, held))} says holding on is not worth it."

    def _seller(self, name: str, held: Position) -> str:
        """Who says SELL, in words, or an empty string when nobody does."""
        reason = self._why_sell(name, held)
        if reason == "target" and self._certain(held):
            return "the target"
        if reason is None or reason in SAFETY_SALES:
            return SAFETY_SALES.get(reason, "")
        return self.models.names(self._leaving(name, held)) if reason == "model" else TREND_NAME

    def _certain(self, held: Position) -> bool:
        """Whether the reason to sell stands whatever model is chosen."""
        return held.sell in SAFETY_SALES or (held.sell in AT_ONCE and self._at_once(held.index))

    @staticmethod
    def _waited(held: Position, now: datetime) -> int:
        """Whole minutes without a better price."""
        now_ms = int(now.timestamp() * 1000)
        return (now_ms - (held.best_ms or now_ms)) // 60_000

    def _exit_text(self, held: Position, now: datetime) -> tuple[str, str]:
        """The suggestion to leave: what happened, for how long, and what it has cost."""
        board = self.live[held.index].board
        quote, bar = board.quote(SIDES[held.side], held.strike), board.bar(now)
        bid = quote.sell_at if quote else held.entry
        lost = max((held.best or bid) - bid, 0)
        rupees = f"₹{lost * held.lots * board.lot_size:,.0f}"
        cost = f"The option has lost {rupees} ({lost:.1f} points) since its best price."
        if lost < 0.05:
            cost = "The option is still at its best price."
        minutes = self._waited(held, now)
        if held.advice == "slow":
            way = f"for {minutes} minutes"
            flat = lost <= (held.entry - self._first_levels(held, PAPER)[0]) / 2
            title = f"Exit: going sideways {way}" if flat else "Exit: the move has faded"
            return title, f"No better price {way}. {cost}"
        since = 0
        while bar - 1 - since >= held.bar and (t := self._trend(held, bar - 1 - since)) is not None:
            if t > -AGAINST:
                break
            since += 1
        return "Exit: the trend has turned", f"It has been against you for {since} minutes. {cost}"

    def exit_sign(self, now: datetime) -> dict | None:
        """The band on top of both windows while a paper trade is open."""
        held = self.books[PAPER].position
        if not held or self.following != PAPER:
            return None
        board = self.live[held.index].board
        quote = board.quote(SIDES[held.side], held.strike)
        bid = quote.sell_at if quote else held.entry
        stop, target = self.levels(held, PAPER)
        waited = self._waited(held, now)
        if why := self._why_sell(PAPER, held):
            action, title, text = "sell", "Sell now", self._sell_text(PAPER, held, why)
            if why in AT_ONCE and self._at_once(held.index):
                title = "Selling: the stop was hit" if why == "stop" else "Selling: target reached"
                text = "The app is selling it at the market price."
        elif self._guides(PAPER) and held.advice:
            action, (title, text) = "exit", self._exit_text(held, now)
        elif not self.guide.on:
            action, title = "hold", "Holding"
            text = "Exit suggestions are off. Switch on the after-buy guide to get them."
        else:
            action, title, text = "hold", "Hold", "Nothing says exit yet."
            if waited >= QUIET:
                text = f"No better price for {waited} minutes. Exit shows at {STALLED}."
        return {
            "action": action,
            "title": title,
            "text": text,
            "note": EXIT_NOTE if action == "exit" else "",
            "name": f"{held.side.title()} {held.strike:,.0f}",
            "bid": bid,
            "stop": stop,
            "target": target,
            "at_once": self._at_once(held.index),
            "rupees": self._rupees(held, bid),
            "percent": self._percent(held, bid),
        }

    def _outlook(self, held: Position, now: datetime) -> dict:
        """What the after-buy guide shows about the option on screen."""
        live = self.live[held.index]
        board, bar = live.board, live.board.bar(now)
        quote = board.quote(SIDES[held.side], held.strike)
        bid = quote.sell_at if quote else held.entry
        best, trend = max(held.best or bid, bid), self._trend(held, bar)
        protected, why = self._protected(PAPER, held), self._why_sell(PAPER, held)
        if why:
            title, text = "Sell now", self._sell_text(PAPER, held, why)
        elif held.advice:
            title, text = self._exit_text(held, now)
        else:
            title, text = "Hold", "Nothing says sell yet."
        fixed = self._uses_trend("sell", PAPER)
        left = (self._time_up(PAPER, board) - now).total_seconds() / 60
        rise = None
        if trend is not None and board.spot and board.index_fresh(now):
            volatility = float(live.readings["implied_vol"][bar])
            if not isfinite(volatility):
                volatility = (board.vix or float("nan")) / 100
            rise = reach(trend, board.spot, volatility, left)
        way, words = trend_words(trend)
        signs = candle_signs(board.minutes(bar), 1 if held.side == "call" else -1)
        waited = self._waited(held, now)
        if waited >= STALLED:
            signs.insert(0, {"way": -1, "text": f"No better price for {waited} minutes"})
        steps = [("usual", rise[0]), ("good", rise[1])] if rise else []
        return {
            "action": "sell" if why else "could" if held.advice else "hold",
            "title": title,
            "text": text,
            "trend": {"way": way, "text": words},
            "best": best,
            "best_rupees": self._rupees(held, best),
            "given_back": max(self._rupees(held, best) - self._rupees(held, bid), 0),
            "protected": protected,
            "protects_at": held.entry + board.settings.target_points if fixed else None,
            "at_once": self._at_once(held.index),
            "minutes": int(min(left, AHEAD)),
            "reach": {
                key: {"price": bid + points, "rupees": self._rupees(held, bid + points)}
                for key, points in steps
            },
            "signs": signs,
        }

    def _holding(self, name: str, held: Position, bid: float, now: datetime) -> float | None:
        """Chance of reaching the target before the stop from here."""
        live = self.live[held.index]
        if not self._signals(name) or live.readings is None or not live.board.index_fresh(now):
            return None
        bar = live.board.bar(now)
        trend = practice.trend(live.readings, bar) if bar < len(live.readings["vix"]) else None
        if trend is None:
            return None
        stop, target = self.levels(held, name)
        base = (bid - stop) / (target - stop)
        return practice.chance(trend if held.side == "call" else -trend, base)

    # Trades

    def follow(self) -> None:
        """Take over what was bought and sold in the trading apps."""
        if self._paper:
            book = self.books[PAPER]
            if book.capital != self._paper.opening:
                book.capital = self._paper.opening
                self._save(PAPER)
            self._catch_up(PAPER, self._paper.fills)
        if self._zerodha and self._zerodha.linked:
            book = self.books[ZERODHA]
            if not book.seen and (book.position or book.trades):
                # Typed in before signing in. Zerodha's own record replaces it.
                book.position, book.trades = None, []
                self._save(ZERODHA)
            self._catch_up(ZERODHA, self._zerodha.fills)

    def _catch_up(self, name: str, fills: list[Fill]) -> None:
        book = self.books[name]
        if len(fills) < book.seen:  # the trading app's file for today was removed
            book.position, book.others, book.trades, book.seen = None, [], [], 0
        if len(fills) == book.seen:
            return
        for fill in fills[book.seen :]:
            self._apply(name, fill)
        book.seen = len(fills)
        self._save(name)

    def _apply(self, name: str, fill: Fill) -> None:
        """Both apps report a sale only for something they reported as bought."""
        book, contract = self.books[name], fill.contract
        side, live = contract.side, self.live[contract.index]
        bar = live.board.bar(from_ms(fill.time_ms))
        buyer, seller, by = "", None, "auto" if fill.auto else "you"
        if fill.action == BUY:
            buyer, self._buyer = (self._buyer if fill.auto else "you"), ""
        elif not fill.auto:
            closing = live.board.left(from_ms(fill.time_ms)) <= SOLD_MINUTES
            seller = SAFETY_SALES["time"] if closing else "you"
            by = "close" if closing and name == PAPER else "you"
        signal = {"signal": live.shown[side], "confidence": self._score(live, side, bar)}
        self._record({"type": "fill", "app": name, "by": by, **asdict(fill), **signal})
        wanted = (contract.index, side, contract.strike)
        positions = [held for held in (book.position, *book.others) if held]
        place = next(
            (n for n, p in enumerate(positions) if (p.index, p.side, p.strike) == wanted), None
        )
        if fill.action != BUY:
            left = self._sold(
                name, positions[place], fill.price, fill.lots, fill.time_ms, fill.charges, seller
            )
            positions[place : place + 1] = [left] if left else []
        elif place is not None:
            held = positions[place]
            lots = held.lots + fill.lots
            entry = (held.entry * held.lots + fill.price * fill.lots) / lots
            fees = held.fees + fill.charges
            positions[place] = replace(
                held, lots=lots, entry=entry, fees=fees, sell=None, bad_since_ms=None,
                best=None, best_ms=None, advice=None,
            )  # fmt: skip
        else:
            held = Position(
                side, contract.strike, fill.lots, fill.price, fill.time_ms, bar,
                index=contract.index, fees=fill.charges, buyer=buyer,
            )  # fmt: skip
            positions.append(held)
            if self.following == name and len(positions) == 1:
                self._chosen = contract.index  # stay there after it is sold
                self._clear_signals()
        book.position, book.others = (positions[0], positions[1:]) if positions else (None, [])

    def _sold(
        self,
        name: str,
        held: Position,
        price: float,
        lots: int,
        sold_ms: int,
        fee: float | None = None,
        seller: str | None = None,
    ) -> Position | None:
        """Record the trade, and return what is still held."""
        seller = seller or self._seller(name, held)
        trade, left = self._trade(held, price, lots, sold_ms, fee, self._why_sell(name, held))
        rule = self.models.chosen["stop"] if name == PAPER else POINTS
        trade |= {"buyer": held.buyer, "seller": seller}
        trade |= {"stop_rule": rule, "stop_price": self.levels(held, name)[0]}
        self.books[name].trades.append(trade)
        self._record({"type": "trade", "app": name, **trade})
        return left

    def _finish_earlier(self) -> None:
        """Add the sale of a paper option that was still held when the app closed on an earlier
        day to that day's journal, so that the training engine sees the whole trade.
        """
        if not self._paper or not self._paper.earlier:
            return
        day, fills = self._paper.earlier
        file = self._file.with_name(f"{day}-{PAPER}.json")
        if not file.exists():
            return
        book = self._load(file)
        held, rest = book.position, fills[book.seen :]
        if held is None or [fill.action for fill in rest] != [SOLD]:
            return
        fill = rest[0]
        trade, book.position = self._trade(held, fill.price, fill.lots, fill.time_ms, fill.charges)
        book.trades.append(trade)
        book.seen = len(fills)
        self._saver.save(file, asdict(book))

    def _trade(
        self,
        held: Position,
        price: float,
        lots: int,
        sold_ms: int,
        fee: float | None,
        why: str | None = None,
    ) -> tuple[dict, Position | None]:
        """The finished trade, and what is still held."""
        bar = self.live[held.index].board.bar
        # Counted from the purchase, because the board only knows today's session.
        minutes = bar(from_ms(sold_ms)) - bar(from_ms(held.bought_ms))
        part = replace(held, lots=lots)
        if held.fees is not None:
            part.fees = held.fees * lots / held.lots
        trade = {
            "index": held.index,
            "side": held.side,
            "strike": held.strike,
            "lots": lots,
            "entry": held.entry,
            "exit": price,
            "bought_ms": held.bought_ms,
            "sold_ms": sold_ms,
            "bars": [held.bar, held.bar + minutes],
            "rupees": self._rupees(part, price, fee),
            "why": why or held.sell,
            "best": max(held.best, price) if held.best is not None else None,
        }
        left = held.lots - lots
        fees = held.fees - part.fees if held.fees is not None else None
        return trade, replace(held, lots=left, fees=fees) if left else None

    def follow_app(self, name: str) -> None:
        if name not in self.books or (name == PAPER and not self._paper):
            raise CollectorError("That trading app is not available.")
        self.following = name
        self._clear_signals()

    # What auto mode asks

    @property
    def paper_seller(self) -> str:
        """Who says SELL for the paper trade: a model, or a safety rule. Empty for HOLD."""
        held = self.books[PAPER].position
        return self._seller(PAPER, held) if held else ""

    @property
    def paper_must_sell(self) -> str:
        """The level that sells a paper trade at once, whoever bought it. Empty if none did."""
        held = self.books[PAPER].position
        touched = held and self._at_once(held.index) and held.sell in AT_ONCE
        return held.sell if touched else ""

    def paper_sells_at_once(self) -> bool:
        return self._at_once(self.index)

    def paper_buyer(self, side: str) -> str:
        """Who says BUY. It is remembered until the order fills."""
        self._buyer = self.models.names(self.live[self.index].said[side])
        return self._buyer

    def paper_buy(self) -> tuple[str, str, float, int] | None:
        """The index, side, strike and lots behind the BUY on screen, if there is one."""
        if self.following != PAPER or self.position:
            return None
        live = self.live[self.index]
        for side, number in SIDES.items():
            strike = live.board.strike(number)
            quote = live.board.quote(number, strike) if live.buy[side] else None
            if quote and (lots := self._lots(live, quote.buy_at)):
                return self.index, side, strike, lots
        return None

    @property
    def signals(self) -> set[tuple[str, str]]:
        """What the screen tells you to do with paper trades in the index on screen."""
        held = self.books[PAPER].position
        if self.following != PAPER:
            return set()
        if held:
            return {("sell", held.side)} if self._why_sell(PAPER, held) else set()
        return {("buy", side) for side, on in self.live[self.index].buy.items() if on}

    def paper_signal(self) -> dict | None:
        """What the screen says to buy, for the paper window. None while it cannot say."""
        if self.following != PAPER or self.position:
            return None
        found = self.paper_buy()
        return {
            "buy": dict(zip(("index", "side", "strike"), found, strict=False)) if found else None
        }

    def paper_outlook(self, now: datetime) -> tuple[str, str]:
        """The index on screen, and why neither side can be bought, if so."""
        live = self.live[self.index]
        reasons = [self._closed(live, side, now) for side in SIDES]
        return self._name(self.index), reasons[0] if all(reasons) else ""

    def act(self, action: dict, now: datetime) -> None:
        kind = action.get("type")
        if kind == "follow":
            self.follow_app(action.get("value"))
            return
        if kind == "index":
            name = action.get("value")
            if name not in self.live:
                raise CollectorError("That index is not available.")
            if self.position and name != self.position.index:
                raise CollectorError("Sell the option you hold before changing the index.")
            self._chosen = name
            return
        if self.following == PAPER:
            raise CollectorError("Paper trades are made in the paper trading window.")
        book, board = self._book, self.live[self.index].board
        held, now_ms, bar = book.position, int(now.timestamp() * 1000), board.bar(now)
        if kind == "capital":
            book.capital = self._positive(action.get("value"))
        elif self._automatic:
            raise CollectorError("Trades come from Zerodha by themselves now.")
        elif kind == "buy" and not held:
            side, strike, lots = action.get("side"), action.get("strike"), action.get("lots")
            if side not in SIDES or strike not in board.strikes:
                raise CollectorError("That option is not in today’s list.")
            if type(lots) is not int or lots < 1:
                raise CollectorError("Lots must be a whole number, 1 or more.")
            price = self._positive(action.get("price"))
            book.position = Position(
                side, float(strike), lots, price, now_ms, bar, index=self.index
            )
            self._clear_signals()
        elif kind == "amend" and held:
            price = self._positive(action.get("price"))
            book.position = replace(held, entry=price, sell=None, bad_since_ms=None)
        elif kind == "cancel" and held:
            book.position = None
        elif kind == "sell" and held:
            price = self._positive(action.get("price"))
            book.position = self._sold(ZERODHA, held, price, held.lots, now_ms)
        else:
            raise CollectorError("That button no longer applies. The screen has been refreshed.")
        if book.others and not book.position:
            book.position = book.others.pop(0)
        self._save(ZERODHA)

    @staticmethod
    def _positive(value) -> float:
        if type(value) not in (int, float) or not 0 < value < 1e12:
            raise CollectorError("Enter a number above zero.")
        return float(value)

    def _rupees(self, held: Position, price: float, fee: float | None = None) -> float:
        units = held.lots * self.live[held.index].board.lot_size
        if held.fees is None:
            costs = round_trip(held.entry, price, units)
        else:
            costs = held.fees + (charges("sell", price, units) if fee is None else fee)
        return float((price - held.entry) * units - costs)

    def _percent(self, held: Position, price: float) -> float:
        """The result after charges, as a percentage of the money paid for the option."""
        units = held.lots * self.live[held.index].board.lot_size
        return self._rupees(held, price) / (held.entry * units) * 100

    # What the training engine can learn from: every minute and signal, whether traded or not

    def _note(self, live: Live, now: datetime, finished: bool) -> None:
        board = live.board
        if board.spot is None:
            return
        line = self._line(live)
        sides = {side: self._side(live, side, line, now) for side in SIDES}
        shown = {side: sides[side]["status"] for side in SIDES}
        changed = [side for side in SIDES if shown[side] != live.shown[side]]
        if not changed and not finished:
            return
        bar = board.bar(now)
        row = {
            "type": "minute" if finished else "signal",
            "time_ms": int(now.timestamp() * 1000),
            "bar": bar,
            "index": board.index.id,
            "following": self.following,
            "rule": "trend, untested",
            "models": dict(self.models.chosen),
            "spot": board.spot,
            "vix": board.vix,
            "line": line,
            "changed": changed,
        }
        # A minute row holds the inputs of the minute that just ended, which are now final.
        at = bar - 1 if finished else bar
        if live.readings is not None and 0 <= at < len(live.readings["vix"]):
            row["inputs"] = {
                name: float(values[at]) if isfinite(values[at]) else None
                for name, values in live.readings.items()
            }
        for side, number in SIDES.items():
            strike = board.strike(number)
            quote = board.quote(number, strike) if strike else None
            leave = shown[side] in ("SELL", "EXIT")
            says = {"why": sides[side]["why"]} if leave or shown[side] == "BUY" else {}
            if leave:  # about the option you hold, which may be another strike
                bid = board.quote(number, self.position.strike)
                says["held"] = [self.position.strike, bid.sell_at if bid else None]
            row[side] = {
                "strike": strike,
                "shown": shown[side],
                "before": live.shown[side],
                "confidence": self._score(live, side, at),
                "average": self._average(live, side) if self._asked(live) else None,
                "price": quote.price if quote else None,
                "bids": quote.bids if quote else [],
                "asks": quote.asks if quote else [],
                **says,
            }
        live.shown = shown
        self._record(row)
        if finished:
            self._note_held(live, now, bar)

    def _note_held(self, live: Live, now: datetime, bar: int) -> None:
        """Each minute of an open paper trade, whether the guide is on or not: what holding on
        led to is what a model for selling has to learn from."""
        book, board = self.books[PAPER], live.board
        for held in (book.position, *book.others):
            if not held or held.index != board.index.id:
                continue
            quote = board.quote(SIDES[held.side], held.strike)
            row = {
                "type": "held",
                "time_ms": int(now.timestamp() * 1000),
                "bar": bar,
                **{k: getattr(held, k) for k in ("index", "side", "strike", "lots", "entry")},
                **{k: getattr(held, k) for k in ("bought_ms", "best", "sell", "advice")},
                "bid": quote.sell_at if quote else None,
                "stop": self.levels(held, PAPER)[0],
                "trend": self._trend(held, bar - 1),
                "guide": asdict(self.guide),
                "model": self.models.chosen["sell"],
            }
            self._record(row)

    # Kept on disk, so closing the window by mistake loses nothing

    def _path(self, name: str) -> Path:
        return self._file.with_name(f"{self._file.stem}-{name}.json")

    def _save(self, name: str) -> None:
        self._saver.save(self._path(name), asdict(self.books[name]))

    def _load(self, file: Path) -> Book:
        if not file.exists():
            return Book(next(iter(self.live.values())).board.settings.capital)
        saved = json.loads(file.read_text(encoding="utf-8"))
        saved["position"] = Position(**saved["position"]) if saved["position"] else None
        saved["others"] = [Position(**row) for row in saved.get("others", [])]
        return Book(**saved)

    # What the screen shows

    def snapshot(self, now: datetime) -> dict:
        live = self.live[self.index]
        board, allowed, risk = live.board, self.permission(live), self.risk(live)
        line = self._line(live)
        book = self._book
        change = share = None
        if board.spot and board.previous_close:
            change = board.spot - board.previous_close
            share = 100 * change / board.previous_close
        notice = ""
        if not board.fresh(now) and board.session.start <= now < board.session.end:
            notice = "Prices are not arriving. Do not trade from this screen until they return."
        return {
            "source": {
                "real": not (self.mock or self._replay),
                "text": self._label(),
            },
            "following": self.following,
            "apps": [
                name for name in self.books if (self._paper if name == PAPER else not self._replay)
            ],
            "automatic": self._automatic,
            "zerodha": self._zerodha_text(),
            "others": [f"{self._name(p.index)} {p.side} {p.strike:,.0f}" for p in book.others],
            "notice": notice,
            "time": f"{now:%I:%M:%S %p}".lstrip("0").lower(),
            "indexes": [
                {"id": name, "name": live.board.index.name} for name, live in self.live.items()
            ],
            "index": {
                "id": board.index.id,
                "name": board.index.name,
                "price": board.spot,
                "change": change,
                "share": share,
            },
            "vix": board.vix,
            "day": {
                "capital": self.capital,
                "result": risk.result,
                "line": line,
                "asked": self._asked(live),
                "follows": self._averages(live),  # whether a buy follows the average
                **self._rule(live, risk, allowed),
            },
            "sides": {side: self._side(live, side, line, now) for side in SIDES},
            "meter": self._meter(live, now),
            "position": self._held(self.position, now) if self.position else None,
            "recommended": self.recommended.listed(self.index, self.following),
            "trades": [
                {
                    **t,
                    "name": self._name(t["index"]),
                    "from": when(t["bought_ms"]),
                    "to": when(t["sold_ms"]),
                }
                for t in reversed(self.trades)
            ],
        }

    def _zerodha_text(self) -> dict | None:
        """The line under the header while the screen follows Zerodha."""
        reader = self._zerodha
        if self.following != ZERODHA or not reader:
            return None
        if not reader.signed_in:
            text = "Sign in to Zerodha to show your trades here. This is needed once a day."
        elif reader.trouble or not reader.linked:
            text = reader.trouble or "Reading today’s trades from Zerodha."
        else:
            text = "Showing your trades from Zerodha."
            if reader.left_out:
                many = reader.left_out > 1
                text += (
                    f" {reader.left_out} other {'orders are' if many else 'order is'} not shown,"
                    " such as shares, other expiries or options you sold first."
                )
        return {"sign_in": not reader.signed_in, "text": text}

    def _name(self, index: str) -> str:
        return self.live[index].board.index.name

    def _label(self) -> str:
        if self._replay:
            return "Replay, untested signals"
        if self.mock:
            return "Simulated prices and signals"
        if self._signals(self.following):
            return "Live Upstox prices, untested signals"
        return "Live Upstox prices"

    def _rule(self, live: Live, risk: DayRisk, allowed: Permission | None) -> dict:
        down = round(-risk.result / risk.capital, 9)
        if down >= STOP_AT:
            title, place = "Stopped for today", 4
        elif down >= CAUTION_AT:
            title, place = "Caution", 3
        elif down > 0:
            title, place = "Down a little", 2
        elif risk.wins_in_a_row >= 3:
            title, place = "Winning streak", 0
        else:
            title, place = "Normal", 1
        if allowed:
            lots = f"{allowed.lots} lot{'s' if allowed.lots > 1 else ''}"
            if self.following == PAPER:
                lots = "with as many lots as the money buys"
            text = f"A trade needs {allowed.line * 100:.0f}% confidence, {lots}."
            if not self._uses_trend("buy"):
                text = f"{self.models.name('buy')} decides when to buy, {lots}."
            elif asked := self._asked(live):
                text = (
                    f"Two of {asked} models must say buy, {lots}. "
                    f"{TREND_NAME} says it at {allowed.line * 100:.0f}% confidence."
                )
                if self._averages(live):
                    line = self._line(live) or 1
                    text = f"The average of {asked} models must reach {line * 100:.0f}%, {lots}."
        else:
            title, text = "Stopped for today", "The day’s loss limit is reached. No more trades."
        table = AVERAGE_RULES if self._averages(live) else RULES
        rules = [{"when": w, "needs": n, "on": i == place} for i, (w, n) in enumerate(table)]
        return {"title": title, "text": text, "rules": rules}

    def _reasons(self, live: Live, side: str, now: datetime, kind: str = "buy") -> list[dict]:
        bar = live.board.bar(now)
        if not self._uses_trend(kind):
            return []
        if not self._signals(self.following) or live.readings is None:
            return []
        if not 0 <= bar < len(live.readings["vix"]):
            return []
        return practice.reasons(live.readings, bar, 1 if side == "call" else -1)

    def _side(self, live: Live, side: str, line: float | None, now: datetime) -> dict:
        board = live.board
        number, strike = SIDES[side], board.strike(SIDES[side])
        quote = board.quote(number, strike) if strike else None
        confidence = self._confidence(live, side, board.bar(now))
        asked, early = self._asked(live), ""
        combined = self._average(live, side) if asked else None
        if not self.mock and board.bar(now) < ZERODHA_FIRST:
            early = " In tests on past days, buying before 9:30 am lost money."
        held = self.position
        if held and (held.side, held.index) != (side, board.index.id):
            held = None
        if held:
            status, why = "HOLD", self._hold_text(held, now)
            if reason := self._why_sell(self.following, held):
                status, why = "SELL", self._sell_text(self.following, held, reason)
                if reason == "time" and self.following == PAPER:
                    why = "The market is about to close. Sell now, or it is sold by itself."
            elif self._guides(self.following) and held.advice:
                status, why = "EXIT", ". ".join(self._exit_text(held, now)).removeprefix("Exit: ")
                why = why[0].upper() + why[1:]
        elif closed := self._closed(live, side, now):
            status, why = "OFF", closed
        elif all(live.said.values()):
            status, why = "WAIT", "One model wants the call and another the put, so it waits."
        elif live.buy[side] and asked:
            many, names = len(live.said[side]), self.models.names(live.said[side])
            status, why = "BUY", f"{names} {'say' if many > 1 else 'says'} buy this {side}."
            if self._strict:
                why += f" That is {many} of {asked} models, and two are enough."
            else:
                why += (
                    f" The average is {_percent(combined, line)}, and it needs {line * 100:.0f}%."
                )
        elif live.buy[side] and live.said[side] != [TREND]:
            status, why = "BUY", f"{self.models.names(live.said[side])} says buy this {side}."
        elif live.buy[side]:
            status, why = "BUY", f"{confidence * 100:.0f}% confidence, and it has held steady."
            why += early
        elif self._strict:
            recent = self._recent(live, side)
            status, why = "WAIT", f"None of the {asked} models wants this {side}. It takes two."
            if len(recent) > 1:
                why = "Two models wanted it lately, but not now, or another wants the other side."
            elif recent:
                why = f"Only {self.models.names(recent)} wants this {side}. It takes two."
        elif not self._uses_trend("buy"):
            status, why = "WAIT", f"{self.models.name('buy')} does not say buy now."
            (model,) = self._buyers(live)
            least, needs = (
                model.points(live.judged, self.risk(live))
                if hasattr(model, "points")
                else (None, 0)
            )
            value = None if least is None else float(least[SIDES[side]])
            if value is not None and isfinite(value) and value < needs:
                why = (
                    f"It is {_short(value, needs)} points short of where this model buys. "
                    "That is not a chance of winning."
                )
        elif asked and combined is None:
            status, why = "WAIT", "Waiting for enough prices."
        elif asked and combined >= line:
            status, why = "WAIT", "The other side’s average is as high, or higher."
        elif asked:
            why = f"The average of the {asked} models is {_percent(combined, line)}. "
            status, why = "WAIT", why + f"It needs {line * 100:.0f}%."
        elif confidence is None:
            status, why = "WAIT", "Waiting for enough prices."
        elif confidence >= line:
            status, why = "WAIT", "Above the line. BUY shows if it holds for two full minutes."
        else:
            status, why = "WAIT", f"Confidence is below the {line * 100:.0f}% it needs."
        near = (
            [] if strike is None else [strike + n * board.settings.index.step for n in range(-3, 4)]
        )
        chain = [(k, board.quote(number, k)) for k in near]
        return {
            "status": status,
            "why": why,
            "strike": strike,
            "price": quote.price if quote else None,
            "lots": self._lots(live, quote.buy_at) if quote else 0,
            "confidence": combined if asked else confidence,
            "reasons": self._reasons(live, side, now),
            "chain": [{"strike": k, "ask": q.buy_at} for k, q in chain if q],
        }

    def _hold_text(self, held: Position, now: datetime) -> str:
        if self.following == PAPER and self._at_once(held.index):
            stop, target = self.levels(held)
            ends = f"₹{stop:,.2f}" + (f" or ₹{target:,.2f}" if target is not None else "")
            return f"The app sells it at once at {ends}. EXIT shows if the trend turns or stalls."
        if not self._uses_trend("sell"):
            name = self.models.name("sell")
            if self._by_hand:
                return f"SELL shows when {name} or the safety stop says so. You press sell."
            return f"{name} decides when to sell. The safety stop and the close also sell."
        if self._rides(self.following):
            end = self._time_up(self.following, self.live[held.index].board)
            shown = f"{end:%I:%M %p}".lstrip("0").lower()
            stop = "the price you paid" if self._protected(self.following, held) else "the stop"
            return f"Letting it run. SELL shows at {stop}, or at {shown}. No profit target."
        quote = self.live[held.index].board.quote(SIDES[held.side], held.strike)
        chance = self._holding(self.following, held, quote.sell_at, now) if quote else None
        if chance is None:
            return "Neither your target nor your stop has been reached."
        stop, target = self.levels(held)
        needed = min(max((quote.sell_at - stop) / (target - stop), 0), 1)
        return (
            f"{chance * 100:.0f}% chance of reaching the target before the stop. "
            f"Break-even from here is {needed * 100:.0f}%."
        )

    def _held(self, held: Position, now: datetime) -> dict:
        quote = self.live[held.index].board.quote(SIDES[held.side], held.strike)
        bid = quote.sell_at if quote else held.entry
        stop, target = self.levels(held)
        return {
            "side": held.side,
            "strike": held.strike,
            "lots": held.lots,
            "entry": held.entry,
            "bid": bid,
            "stop": stop,
            "target": target,
            "top": target or held.entry + self.live[held.index].board.settings.target_points,
            "guide": self._outlook(held, now) if self._guides(self.following) else None,
            "rupees": self._rupees(held, bid),
            "percent": self._percent(held, bid),
            "stop_percent": self._percent(held, stop),
            "target_percent": None if target is None else self._percent(held, target),
            "reasons": self._reasons(self.live[held.index], held.side, now, "sell"),
            "buyer": held.buyer,
        }
