"""Decides what the screen says: wait, buy, hold or sell. Places no orders.

You trade in another app, and the screen follows those trades. The switch picks which app:
paper trades arrive by themselves from the paper trading window, and Zerodha trades are typed
in. Each has its own trades, capital and daily limits, so paper never affects real money.
"""

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from math import isfinite
from pathlib import Path

from collector.config import CollectorError
from collector.market import from_ms
from engine.costs import round_trip
from engine.day import EXIT_BAR, FIRST_SIGNAL, LAST_SIGNAL
from engine.pricing import CALL, PUT
from engine.risk import CAUTION_AT, STOP_AT, DayRisk, Permission
from engine.settings import Settings
from paper.account import charges
from paper.fills import BUY, Fill, TradeSource

from . import practice
from .board import Board

SIDES = {"call": CALL, "put": PUT}
PAPER, ZERODHA = "paper", "zerodha"
CLEARS_BELOW = 0.05  # BUY goes away once confidence is this far under the line
PRACTICE_FIRST_BAR = 5  # practice sessions start at any hour, so do not wait 15 minutes
TURNED_POINTS = 3  # sell early when holding is expected to lose this much
RULES = [
    ("Three wins in a row, and in profit", "52%"),
    ("Level or in profit", "55%"),
    ("Down 0 to 5%", "55 to 65%"),
    ("Down 5 to 10%", "65 to 75%"),
    ("Down 10% or more", "Stop, or 85% once"),
]
SELL = {
    "stop": "Your stop was hit. Sell now to keep the loss small.",
    "target": "Target reached. Sell and take the profit.",
    "time": "Time is up for today. Sell before the bank shares stop trading.",
    "turned": "The market has turned. Reaching the target is no longer likely enough to hold.",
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


@dataclass
class Book:
    """The day's trades in one trading app."""

    capital: float
    position: Position | None = None
    trades: list[dict] = field(default_factory=list)
    seen: int = 0  # fills already taken from the trading app


def when(milliseconds: int) -> str:
    return from_ms(milliseconds).strftime("%I:%M").lstrip("0")


class Desk:
    def __init__(
        self,
        board: Board,
        settings: Settings,
        lot_size: int,
        mock: bool,
        file: Path,
        paper: TradeSource | None = None,
        untested: bool = True,
        record: Callable[[dict], None] = lambda row: None,
    ):
        """`untested` lets the trend rule give signals for paper trades on live prices."""
        self.board, self.settings, self.lot_size, self.mock = board, settings, lot_size, mock
        self._file, self._paper, self._untested, self._record = file, paper, untested, record
        self._worst = lot_size * (settings.stop_points + 4 * settings.slippage_points)
        self.books = {name: self._load(name) for name in (PAPER, ZERODHA)}
        self.following = PAPER if paper and not self.books[ZERODHA].position else ZERODHA
        self.buy = dict.fromkeys(SIDES, False)
        self._judged = -1  # last finished bar that was used for a signal
        self._readings = None
        self._shown = dict.fromkeys(SIDES, "OFF")

    @property
    def _book(self) -> Book:
        return self.books[self.following]

    @property
    def position(self) -> Position | None:
        return self._book.position

    @property
    def trades(self) -> list[dict]:
        return self._book.trades

    @property
    def capital(self) -> float:
        return self._book.capital

    def _signals(self, name: str) -> bool:
        """The trend rule is untested, so on live prices it may only guide paper trades."""
        return self.mock or (name == PAPER and self._untested)

    # The day so far

    def risk(self) -> DayRisk:
        risk = DayRisk(self.capital, self.settings.lots, self._worst)
        for trade in self.trades:
            risk.record(trade["rupees"])
        return risk

    def break_even(self) -> float:
        """Win rate at which a trade with this target and stop earns nothing."""
        strike = self.board.strike(CALL)
        quote = self.board.quote(CALL, strike) if strike else None
        paid = quote.buy_at if quote else 800.0
        s, units = self.settings, self.lot_size
        gain = paid + s.target_points
        drop = max(paid - s.stop_points, 0.05)
        win = s.target_points - 2 * s.slippage_points - round_trip(paid, gain, units) / units
        loss = s.stop_points + 2 * s.slippage_points + round_trip(paid, drop, units) / units
        return float(loss / (win + loss)) if win > 0 else 1.0

    def permission(self) -> Permission | None:
        return self.risk().permission(self.break_even())

    def _lots(self, premium: float) -> int:
        """Lots allowed right now that today's money can also pay for."""
        allowed = self.permission()
        return self.risk().lots_that_fit(premium, self.lot_size, allowed.lots) if allowed else 0

    # Signals

    def _closed(self, side: str, now: datetime) -> str:
        """Why nothing can be bought on this side, or an empty string."""
        bar = self.board.bar(now)
        if self.position:
            return f"You are holding a {self.position.side}. Sell it before the next trade."
        if self.permission() is None:
            return "The day’s loss limit is reached."
        if not self._signals(self.following):
            return "No model has passed its tests yet, so there are no signals on real prices."
        first = PRACTICE_FIRST_BAR if self.mock else FIRST_SIGNAL + 1
        if bar < first:
            left = first - bar
            return f"Watching the first prices. Signals can start in about {left} min."
        if bar > LAST_SIGNAL + 1:
            return "It is too late in the day for a new trade."
        if not self.board.fresh(now):
            return "Prices have stopped arriving."
        quote = self.board.quote(SIDES[side], self.board.strike(SIDES[side]))
        if quote is None:
            return "No price for this option yet."
        if not self.board.suits(SIDES[side]):
            return f"No option up to ₹{self.settings.max_premium:,.0f} moves enough with the index."
        if quote.bid and quote.ask and quote.ask - quote.bid > 4 * self.settings.slippage_points:
            return "Buyers and sellers are too far apart right now."
        if not self._lots(quote.buy_at):
            cost, cash = quote.buy_at * self.lot_size, self.risk().cash
            return f"One lot costs ₹{cost:,.0f}. You have ₹{cash:,.0f} for trades today."
        return ""

    def _confidence(self, side: str, bar: int) -> float | None:
        return self._score(side, bar) if self._signals(self.following) else None

    def _score(self, side: str, bar: int) -> float | None:
        if self._readings is None or not 0 <= bar < len(self._readings["vix"]):
            return None
        trend = practice.trend(self._readings, bar)
        return None if trend is None else practice.chance(trend if side == "call" else -trend)

    def update(self, now: datetime) -> None:
        """Call this about twice a second."""
        self.follow()
        bar = self.board.bar(now)
        self._readings = self.board.readings() if self.board.spot else None
        allowed = self.permission()
        for side in SIDES:
            if self._closed(side, now):
                self.buy[side] = False
                continue
            live = self._confidence(side, bar)
            if live is None or live < allowed.line - CLEARS_BELOW:
                self.buy[side] = False
            # Like the backtest: BUY needs two finished minutes in a row at or above the line.
            if bar - 1 > self._judged:
                pair = [self._confidence(side, b) for b in (bar - 2, bar - 1)]
                if None not in pair and min(pair) >= allowed.line and live is not None:
                    self.buy[side] = live >= allowed.line - CLEARS_BELOW
        finished, self._judged = bar - 1 > self._judged, bar - 1
        for name, book in self.books.items():
            if book.position:
                self._watch(name, book.position, now)
        self._note(now, finished)

    def _watch(self, name: str, held: Position, now: datetime) -> None:
        quote = self.board.quote(SIDES[held.side], held.strike)
        if held.sell:
            return
        reason = None
        if self.board.bar(now) >= EXIT_BAR:
            reason = "time"
        if quote:
            bid, stop, target = quote.sell_at, *self._levels(held)
            if bid <= stop:
                reason = "stop"
            elif bid >= target:
                reason = "target"
            elif (chance := self._holding(name, held, bid, now)) is not None:
                worth = chance * (target - bid) - (1 - chance) * (bid - stop)
                now_ms = int(now.timestamp() * 1000)
                if worth >= -TURNED_POINTS:
                    held.bad_since_ms = None
                elif held.bad_since_ms is None:
                    held.bad_since_ms = now_ms
                elif now_ms - held.bad_since_ms >= 60_000:
                    reason = reason or "turned"
        if reason:
            held.sell = reason
            self._save(name)

    def _levels(self, held: Position) -> tuple[float, float]:
        s = self.settings
        return max(held.entry - s.stop_points, 0.05), held.entry + s.target_points

    def _holding(self, name: str, held: Position, bid: float, now: datetime) -> float | None:
        """Chance of reaching the target before the stop from here."""
        if not self._signals(name) or self._readings is None or not self.board.fresh(now):
            return None
        bar = self.board.bar(now)
        trend = practice.trend(self._readings, bar) if bar < len(self._readings["vix"]) else None
        if trend is None:
            return None
        stop, target = self._levels(held)
        base = (bid - stop) / (target - stop)
        return practice.chance(trend if held.side == "call" else -trend, base)

    # Trades

    def follow(self) -> None:
        """Take over what was bought and sold in the paper trading window."""
        if not self._paper:
            return
        book, fills = self.books[PAPER], self._paper.fills
        if len(fills) < book.seen:  # the paper account's file for today was removed
            book.position, book.trades, book.seen = None, [], 0
        changed = len(fills) > book.seen or book.capital != self._paper.opening
        book.capital = self._paper.opening
        for fill in fills[book.seen :]:
            self._apply(book, fill)
        book.seen = len(fills)
        if changed:
            self._save(PAPER)

    def _apply(self, book: Book, fill: Fill) -> None:
        """The paper account holds one option at a time, so a sale always fits the position."""
        side, held, bar = fill.contract.side, book.position, self.board.bar(from_ms(fill.time_ms))
        signal = {"signal": self._shown[side], "confidence": self._score(side, bar)}
        self._record({"type": "fill", "app": PAPER, **asdict(fill), **signal})
        if fill.action != BUY:
            self._sold(PAPER, fill.price, fill.lots, fill.time_ms, fill.charges)
        elif held:
            lots = held.lots + fill.lots
            entry = (held.entry * held.lots + fill.price * fill.lots) / lots
            fees = held.fees + fill.charges
            book.position = replace(
                held, lots=lots, entry=entry, fees=fees, sell=None, bad_since_ms=None
            )
        else:
            book.position = Position(
                side, fill.contract.strike, fill.lots, fill.price, fill.time_ms, bar,
                index=fill.contract.index, fees=fill.charges,
            )  # fmt: skip
            if self.following == PAPER:
                self.buy = dict.fromkeys(SIDES, False)

    def _sold(
        self, name: str, price: float, lots: int, sold_ms: int, fee: float | None = None
    ) -> None:
        book = self.books[name]
        held = book.position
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
            "bars": [held.bar, self.board.bar(from_ms(sold_ms))],
            "rupees": self._rupees(part, price, fee),
            "why": held.sell,
        }
        book.trades.append(trade)
        self._record({"type": "trade", "app": name, **trade})
        left = held.lots - lots
        fees = held.fees - part.fees if held.fees is not None else None
        book.position = replace(held, lots=left, fees=fees) if left else None

    def act(self, action: dict, now: datetime) -> None:
        kind = action.get("type")
        if kind == "follow":
            name = action.get("value")
            if name not in self.books or (name == PAPER and not self._paper):
                raise CollectorError("That trading app is not available.")
            self.following = name
            self.buy = dict.fromkeys(SIDES, False)
            return
        if self.following == PAPER:
            raise CollectorError("Paper trades are made in the paper trading window.")
        book = self._book
        held, now_ms, bar = book.position, int(now.timestamp() * 1000), self.board.bar(now)
        if kind == "capital":
            book.capital = self._positive(action.get("value"))
        elif kind == "buy" and not held:
            side, strike, lots = action.get("side"), action.get("strike"), action.get("lots")
            if side not in SIDES or strike not in self.board.strikes:
                raise CollectorError("That option is not in today’s list.")
            if type(lots) is not int or lots < 1:
                raise CollectorError("Lots must be a whole number, 1 or more.")
            price = self._positive(action.get("price"))
            book.position = Position(side, float(strike), lots, price, now_ms, bar)
            self.buy = dict.fromkeys(SIDES, False)
        elif kind == "amend" and held:
            price = self._positive(action.get("price"))
            book.position = replace(held, entry=price, sell=None, bad_since_ms=None)
        elif kind == "cancel" and held:
            book.position = None
        elif kind == "sell" and held:
            self._sold(ZERODHA, self._positive(action.get("price")), held.lots, now_ms)
        else:
            raise CollectorError("That button no longer applies. The screen has been refreshed.")
        self._save(ZERODHA)

    @staticmethod
    def _positive(value) -> float:
        if type(value) not in (int, float) or not 0 < value < 1e12:
            raise CollectorError("Enter a number above zero.")
        return float(value)

    def _rupees(self, held: Position, price: float, fee: float | None = None) -> float:
        units = held.lots * self.lot_size
        if held.fees is None:
            costs = round_trip(held.entry, price, units)
        else:
            costs = held.fees + (charges("sell", price, units) if fee is None else fee)
        return float((price - held.entry) * units - costs)

    # What the training engine can learn from: every minute and signal, whether traded or not

    def _note(self, now: datetime, finished: bool) -> None:
        if self.board.spot is None:
            return
        line = allowed.line if (allowed := self.permission()) else None
        shown = {side: self._side(side, line, now)["status"] for side in SIDES}
        changed = [side for side in SIDES if shown[side] != self._shown[side]]
        if not changed and not finished:
            return
        bar = self.board.bar(now)
        row = {
            "type": "minute" if finished else "signal",
            "time_ms": int(now.timestamp() * 1000),
            "bar": bar,
            "following": self.following,
            "rule": "trend, untested",
            "spot": self.board.spot,
            "vix": self.board.vix,
            "line": line,
            "changed": changed,
        }
        # A minute row holds the inputs of the minute that just ended, which are now final.
        at = bar - 1 if finished else bar
        if self._readings is not None and 0 <= at < len(self._readings["vix"]):
            row["inputs"] = {
                name: float(values[at]) if isfinite(values[at]) else None
                for name, values in self._readings.items()
            }
        for side, number in SIDES.items():
            strike = self.board.strike(number)
            quote = self.board.quote(number, strike) if strike else None
            row[side] = {
                "strike": strike,
                "shown": shown[side],
                "before": self._shown[side],
                "confidence": self._score(side, at),
                "price": quote.price if quote else None,
                "bids": quote.bids if quote else [],
                "asks": quote.asks if quote else [],
            }
        self._shown = shown
        self._record(row)

    # Kept on disk, so closing the window by mistake loses nothing

    def _path(self, name: str) -> Path:
        return self._file.with_name(f"{self._file.stem}-{name}.json")

    def _save(self, name: str) -> None:
        file = self._path(name)
        file.parent.mkdir(parents=True, exist_ok=True)
        temporary = file.with_suffix(".tmp")
        temporary.write_text(json.dumps(asdict(self.books[name]), indent=1), encoding="utf-8")
        temporary.replace(file)

    def _load(self, name: str) -> Book:
        file = self._path(name)
        if not file.exists():
            return Book(self.settings.capital)
        saved = json.loads(file.read_text(encoding="utf-8"))
        saved["position"] = Position(**saved["position"]) if saved["position"] else None
        return Book(**saved)

    # What the screen shows

    def snapshot(self, now: datetime) -> dict:
        board, allowed, risk = self.board, self.permission(), self.risk()
        line = allowed.line if allowed else None
        change = share = None
        if board.spot and board.previous_close:
            change = board.spot - board.previous_close
            share = 100 * change / board.previous_close
        notice = ""
        if not board.fresh(now) and board.session.start <= now < board.session.end:
            notice = "Prices are not arriving. Do not trade from this screen until they return."
        marks = [
            {"minute": bar, "kind": kind}
            for t in self.trades
            for bar, kind in zip(t["bars"], ("buy", "sell"), strict=True)
        ]
        if self.position:
            marks.append({"minute": self.position.bar, "kind": "buy"})
        start = board.session.start
        return {
            "source": {
                "real": not self.mock,
                "text": self._label(),
            },
            "following": self.following,
            "apps": [name for name in self.books if name == ZERODHA or self._paper],
            "notice": notice,
            "time": f"{now:%I:%M:%S %p}".lstrip("0").lower(),
            "index": {
                "price": board.spot,
                "change": change,
                "share": share,
                "start": start.hour * 60 + start.minute,
                "minutes": board.minutes(),
                "marks": marks,
            },
            "vix": board.vix,
            "day": {
                "capital": self.capital,
                "result": risk.result,
                "line": line,
                **self._rule(risk, allowed),
            },
            "sides": {side: self._side(side, line, now) for side in SIDES},
            "position": self._held(self.position, now) if self.position else None,
            "trades": [
                {**t, "from": when(t["bought_ms"]), "to": when(t["sold_ms"])}
                for t in reversed(self.trades)
            ],
        }

    def _label(self) -> str:
        if self.mock:
            return "Simulated prices and signals"
        if self._signals(self.following):
            return "Live Upstox prices, untested signals"
        return "Live Upstox prices"

    def _rule(self, risk: DayRisk, allowed: Permission | None) -> dict:
        down = round(-risk.result / risk.capital, 9)
        if down >= STOP_AT:
            title, place = "Stopped, unless 85% sure", 4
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
            text = f"A trade needs {allowed.line * 100:.0f}% confidence, {lots}."
        else:
            title, text = "Stopped for today", "The day’s loss limit is reached. No more trades."
        rules = [{"when": w, "needs": n, "on": i == place} for i, (w, n) in enumerate(RULES)]
        return {"title": title, "text": text, "rules": rules}

    def _reasons(self, side: str, now: datetime) -> list[dict]:
        bar = self.board.bar(now)
        if not self._signals(self.following) or self._readings is None:
            return []
        if not 0 <= bar < len(self._readings["vix"]):
            return []
        return practice.reasons(self._readings, bar, 1 if side == "call" else -1)

    def _side(self, side: str, line: float | None, now: datetime) -> dict:
        number, strike = SIDES[side], self.board.strike(SIDES[side])
        quote = self.board.quote(number, strike) if strike else None
        confidence = self._confidence(side, self.board.bar(now))
        held = self.position if self.position and self.position.side == side else None
        if held:
            status, why = "HOLD", self._hold_text(held, now)
            if held.sell:
                status, why = "SELL", SELL[held.sell]
        elif closed := self._closed(side, now):
            status, why = "OFF", closed
        elif self.buy[side]:
            status, why = "BUY", f"{confidence * 100:.0f}% confidence, and it has held steady."
        elif confidence is None:
            status, why = "WAIT", "Waiting for enough prices."
        elif confidence >= line:
            status, why = "WAIT", "Above the line. BUY shows if it holds for two full minutes."
        else:
            status, why = "WAIT", f"Confidence is below the {line * 100:.0f}% it needs."
        near = (
            [] if strike is None else [strike + n * self.settings.index.step for n in range(-3, 4)]
        )
        chain = [(k, self.board.quote(number, k)) for k in near]
        return {
            "status": status,
            "why": why,
            "strike": strike,
            "price": quote.price if quote else None,
            "lots": self._lots(quote.buy_at) if quote else 0,
            "confidence": confidence,
            "reasons": self._reasons(side, now),
            "chain": [{"strike": k, "ask": q.buy_at} for k, q in chain if q],
        }

    def _hold_text(self, held: Position, now: datetime) -> str:
        quote = self.board.quote(SIDES[held.side], held.strike)
        chance = self._holding(self.following, held, quote.sell_at, now) if quote else None
        if chance is None:
            return "Neither your target nor your stop has been reached."
        stop, target = self._levels(held)
        needed = min(max((quote.sell_at - stop) / (target - stop), 0), 1)
        return (
            f"{chance * 100:.0f}% chance of reaching the target before the stop. "
            f"Break-even from here is {needed * 100:.0f}%."
        )

    def _held(self, held: Position, now: datetime) -> dict:
        quote = self.board.quote(SIDES[held.side], held.strike)
        bid = quote.sell_at if quote else held.entry
        stop, target = self._levels(held)
        return {
            "side": held.side,
            "strike": held.strike,
            "lots": held.lots,
            "entry": held.entry,
            "bid": bid,
            "stop": stop,
            "target": target,
            "rupees": self._rupees(held, bid),
            "reasons": self._reasons(held.side, now),
        }
