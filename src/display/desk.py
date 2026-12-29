"""Decides what the screen says: wait, buy, hold or sell. Places no orders."""

import json
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path

from collector.config import CollectorError
from collector.market import from_ms
from engine.costs import round_trip
from engine.day import EXIT_BAR, LAST_SIGNAL
from engine.pricing import CALL, PUT
from engine.risk import CAUTION_AT, STOP_AT, DayRisk, Permission
from engine.settings import Settings

from . import practice
from .board import Board

SIDES = {"call": CALL, "put": PUT}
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


def when(milliseconds: int) -> str:
    return from_ms(milliseconds).strftime("%I:%M").lstrip("0")


class Desk:
    def __init__(self, board: Board, settings: Settings, lot_size: int, mock: bool, file: Path):
        self.board, self.settings, self.lot_size, self.mock = board, settings, lot_size, mock
        self._file = file
        self._worst = lot_size * (settings.stop_points + 4 * settings.slippage_points)
        self.position: Position | None = None
        self.trades: list[dict] = []
        self.capital = settings.capital
        self.buy = dict.fromkeys(SIDES, False)
        self._judged = -1  # last finished bar that was used for a signal
        self._readings = None
        self._load()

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
        if not self.mock:
            return "No model has passed its tests yet, so there are no signals on real prices."
        if bar < PRACTICE_FIRST_BAR:
            left = PRACTICE_FIRST_BAR - bar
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
        if not self.mock or self._readings is None or not 0 <= bar < len(self._readings["vix"]):
            return None
        trend = practice.trend(self._readings, bar)
        return None if trend is None else practice.chance(trend if side == "call" else -trend)

    def update(self, now: datetime) -> None:
        """Call this about once a second."""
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
        self._judged = bar - 1
        if self.position:
            self._watch(self.position, now)

    def _watch(self, held: Position, now: datetime) -> None:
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
            elif (chance := self._holding(held, bid, now)) is not None:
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
            self._save()

    def _levels(self, held: Position) -> tuple[float, float]:
        s = self.settings
        return max(held.entry - s.stop_points, 0.05), held.entry + s.target_points

    def _holding(self, held: Position, bid: float, now: datetime) -> float | None:
        """Chance of reaching the target before the stop from here."""
        if not self.mock or self._readings is None or not self.board.fresh(now):
            return None
        bar = self.board.bar(now)
        trend = practice.trend(self._readings, bar) if bar < len(self._readings["vix"]) else None
        if trend is None:
            return None
        stop, target = self._levels(held)
        base = (bid - stop) / (target - stop)
        return practice.chance(trend if held.side == "call" else -trend, base)

    # What the person does

    def act(self, action: dict, now: datetime) -> None:
        kind, held = action.get("type"), self.position
        now_ms, bar = int(now.timestamp() * 1000), self.board.bar(now)
        if kind == "capital":
            self.capital = self._positive(action.get("value"))
        elif kind == "buy" and not held:
            side, strike, lots = action.get("side"), action.get("strike"), action.get("lots")
            if side not in SIDES or strike not in self.board.strikes:
                raise CollectorError("That option is not in today’s list.")
            if type(lots) is not int or lots < 1:
                raise CollectorError("Lots must be a whole number, 1 or more.")
            price = self._positive(action.get("price"))
            self.position = Position(side, float(strike), lots, price, now_ms, bar)
            self.buy = dict.fromkeys(SIDES, False)
        elif kind == "amend" and held:
            price = self._positive(action.get("price"))
            self.position = replace(held, entry=price, sell=None, bad_since_ms=None)
        elif kind == "cancel" and held:
            self.position = None
        elif kind == "sell" and held:
            price = self._positive(action.get("price"))
            trade = {
                "side": held.side,
                "strike": held.strike,
                "lots": held.lots,
                "entry": held.entry,
                "exit": price,
                "bought_ms": held.bought_ms,
                "sold_ms": now_ms,
                "bars": [held.bar, bar],
                "rupees": self._rupees(held, price),
                "why": held.sell,
            }
            self.trades.append(trade)
            self.position = None
        else:
            raise CollectorError("That button no longer applies. The screen has been refreshed.")
        self._save()

    @staticmethod
    def _positive(value) -> float:
        if type(value) not in (int, float) or not 0 < value < 1e12:
            raise CollectorError("Enter a number above zero.")
        return float(value)

    def _rupees(self, held: Position, price: float) -> float:
        units = held.lots * self.lot_size
        return float((price - held.entry) * units - round_trip(held.entry, price, units))

    # Kept on disk, so closing the window by mistake loses nothing

    def _save(self) -> None:
        self._file.parent.mkdir(parents=True, exist_ok=True)
        held = asdict(self.position) if self.position else None
        values = {"capital": self.capital, "position": held, "trades": self.trades}
        temporary = self._file.with_suffix(".tmp")
        temporary.write_text(json.dumps(values, indent=1), encoding="utf-8")
        temporary.replace(self._file)

    def _load(self) -> None:
        if self._file.exists():
            saved = json.loads(self._file.read_text(encoding="utf-8"))
            self.capital, self.trades = saved["capital"], saved["trades"]
            self.position = Position(**saved["position"]) if saved["position"] else None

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
                "text": "Simulated prices and signals" if self.mock else "Live Upstox prices",
            },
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
        if not self.mock or self._readings is None or not 0 <= bar < len(self._readings["vix"]):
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
        chance = self._holding(held, quote.sell_at, now) if quote else None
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
