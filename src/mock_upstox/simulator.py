"""Invented Nifty 50 and Bank Nifty prices that move and fit together the way real ones do.

The indexes follow random walks whose size comes from India VIX, and mostly move
together. Futures, options and shares are then priced from their index, so a call gains when the
index rises, options lose value as time passes, and quotes widen away from the money. None of it
predicts anything about real prices.
"""

import math
import random
from array import array
from dataclasses import dataclass, field
from datetime import datetime, time

from collector import market
from collector.indexes import BANKNIFTY, INDEXES, NIFTY, VIX_KEY, Index

from .contracts import SHARES, Contract, contracts_for

START_PRICES = {"NIFTY": 25_400.0, "BANKNIFTY": 63_400.0}
NORMAL_VIX = 14.0
TOGETHER = 0.85  # how closely the two indexes follow each other, from 0 to 1
# How busy each later expiry is, compared with the one before it.
LATER_EXPIRY = {"NIFTY": 0.4, "BANKNIFTY": 0.15}
TRADING_MINUTES = 252 * 375  # in a year
CARRY = 0.065  # yearly interest built into futures prices
DEPTH = 5

# How wild the market is, and how hard it is pushed each minute, in typical one-minute moves.
MOODS = {
    "normal": (1.0, 0.0),
    "calm": (0.4, 0.0),
    "wild": (2.5, 0.0),
    "rising": (0.8, 0.3),
    "falling": (0.8, -0.3),
}


def _cdf(x: float) -> float:
    return 0.5 * math.erfc(-x / math.sqrt(2))


@dataclass(frozen=True)
class Greeks:
    price: float
    delta: float
    gamma: float
    theta: float  # points lost in one day
    vega: float  # points for one percentage point of volatility
    rho: float  # points for one percentage point of interest


def value_option(call: bool, forward: float, strike: float, years: float, vol: float) -> Greeks:
    """Black-76, without discounting, as in the training engine."""
    spread = vol * math.sqrt(years)
    d1 = math.log(forward / strike) / spread + spread / 2
    d2 = d1 - spread
    density = math.exp(-d1 * d1 / 2) / math.sqrt(2 * math.pi)
    sign = 1 if call else -1
    return Greeks(
        price=max(0.0, sign * (forward * _cdf(sign * d1) - strike * _cdf(sign * d2))),
        delta=sign * _cdf(sign * d1),
        gamma=density / (forward * spread),
        theta=-forward * density * vol / (2 * math.sqrt(years)) / 365,
        vega=forward * density * math.sqrt(years) / 100,
        rho=sign * strike * years * _cdf(sign * d2) / 100,
    )


@dataclass
class Bar:
    start_ms: int
    open: float
    high: float
    low: float
    close: float
    volume: int = 0

    def add(self, price: float, quantity: int) -> None:
        self.high, self.low = max(self.high, price), min(self.low, price)
        self.close = price
        self.volume += quantity


@dataclass
class Quote:
    """Everything Upstox would currently say about one instrument."""

    contract: Contract
    previous_close: float
    price: float
    traded_ms: int
    quantity: int = 0
    volume: int = 0
    turnover: float = 0.0
    open_interest: int = 0
    earlier_interest: int = 0  # when yesterday ended
    iv: float = 0.0
    greeks: Greeks | None = None
    bids: list[tuple[float, int]] = field(default_factory=list)
    asks: list[tuple[float, int]] = field(default_factory=list)
    buy_quantity: int = 0
    sell_quantity: int = 0
    day: Bar | None = None
    minute: Bar | None = None
    # Finished minutes, six numbers each: start, open, high, low, close, volume.
    finished: array = field(default_factory=lambda: array("d"))

    def trade(self, price: float, quantity: int, now_ms: int) -> None:
        self.price, self.quantity, self.traded_ms = price, quantity, now_ms
        self.volume += quantity
        self.turnover += price * quantity
        if self.day is None:
            midnight = market.at(market.from_ms(now_ms).date(), 0, 0)
            self.day = Bar(int(midnight.timestamp() * 1000), price, price, price, price)
        self.day.add(price, quantity)
        start = now_ms - now_ms % 60_000
        if self.minute is None or self.minute.start_ms != start:
            self._finish_minute()
            self.minute = Bar(start, price, price, price, price)
        self.minute.add(price, quantity)

    def _finish_minute(self) -> None:
        if self.minute:
            bar = self.minute
            self.finished.extend((bar.start_ms, bar.open, bar.high, bar.low, bar.close, bar.volume))

    def bars(self) -> list[Bar]:
        values = self.finished
        done = [
            Bar(int(values[n]), *values[n + 1 : n + 5], int(values[n + 5]))
            for n in range(0, len(values), 6)
        ]
        return done + ([self.minute] if self.minute else [])

    @property
    def average_price(self) -> float:
        return self.turnover / self.volume if self.volume else 0.0


class Simulator:
    def __init__(
        self,
        now: datetime,
        prices: dict[str, float] | None = None,
        seed: int | None = None,
        expiry_time: time = time(15, 30),
    ):
        self.random = random.Random(seed)
        self.mood = "normal"
        self._expiry_time = expiry_time
        prices = START_PRICES | (prices or {})
        self._spots = dict(prices)  # keep moving after the shares close, unlike the printed index
        self._vix = NORMAL_VIX
        self._swing = 0.0  # slow changes in how busy the market is
        self._basis = 0.0
        self._vol_noise = 0.0
        self._own_moves = dict.fromkeys(SHARES, 0.0)
        self._anchors = dict(prices)
        self.quotes: dict[str, Quote] = {}
        self.day = now.date()
        self._list_contracts(now)

    # Days

    def start_day(self, now: datetime) -> None:
        """Yesterday's last price becomes the previous close, and the indexes open with a gap."""
        self.day = now.date()
        gap = self.random.gauss(0, 0.003)
        for name in self._spots:
            self._spots[name] *= math.exp(gap + self.random.gauss(0, 0.001))
        self._list_contracts(now)

    def _list_contracts(self, now: datetime) -> None:
        old = self.quotes
        now_ms = int(now.timestamp() * 1000)
        self.quotes = {}
        contracts = contracts_for(self.day, self._spots)
        self._expiries = {
            name: sorted({c.expiry for c in contracts if c.underlying == name}) for name in INDEXES
        }
        for contract in contracts:
            price = self._fair(contract, now)[0]
            if contract.key in old:
                previous = old[contract.key].price
            else:
                previous = price * math.exp(self.random.gauss(0, 0.002))
            quote = Quote(
                contract, _round(previous, contract.tick), _round(price, contract.tick), now_ms
            )
            if contract.kind in ("CE", "PE"):
                away = self._steps_away(contract)
                lots = 4000 * math.exp(-away / 25) * self._nearness(contract)
                if contract.strike % (5 * INDEXES[contract.underlying].step) == 0:
                    lots *= 3  # round strikes are popular
                quote.open_interest = contract.lot * int(lots * self.random.uniform(0.5, 1.5) + 1)
            elif contract.kind == "FUT":
                lots = 50_000 * self._nearness(contract)
                quote.open_interest = contract.lot * int(lots)
            quote.earlier_interest = quote.open_interest
            self.quotes[contract.key] = quote
            self._requote(quote, now)

    # Prices

    def step(self, now: datetime, seconds: float, shares_open: bool = True) -> set[str]:
        """Move the market on by `seconds`. Returns the instruments that changed."""
        gauss = self.random.gauss
        minutes = seconds / 60
        wildness, push = MOODS[self.mood]
        self._swing += -0.02 * self._swing * minutes + gauss(0, 0.05) * math.sqrt(minutes)
        typical = self._vix / 100 / math.sqrt(TRADING_MINUTES)
        size = wildness * math.exp(self._swing) * math.sqrt(minutes)
        shared, own = gauss(0, 1), gauss(0, 1)
        noise = {
            NIFTY.id: shared,
            BANKNIFTY.id: TOGETHER * shared + math.sqrt(1 - TOGETHER**2) * own,
        }
        moves = {
            name: typical * INDEXES[name].vol_over_vix * (noise[name] * size + push * minutes)
            for name in noise
        }
        for name, move in moves.items():
            self._spots[name] *= math.exp(move)
        # Fear rises when the market falls.
        home = NORMAL_VIX * (1 + 0.25 * (wildness - 1))
        self._vix += 0.01 * (home - self._vix) * minutes - 48 * moves[NIFTY.id]
        self._vix += gauss(0, 0.02) * math.sqrt(minutes)
        self._vix = min(60.0, max(8.0, self._vix))
        self._basis += -0.5 * self._basis * minutes + gauss(0, 0.00005) * math.sqrt(minutes)
        self._vol_noise += -0.3 * self._vol_noise * minutes + gauss(0, 0.01) * math.sqrt(minutes)
        for symbol in self._own_moves:
            own = self._own_moves[symbol]
            self._own_moves[symbol] = (
                own - 0.01 * own * minutes + gauss(0, 0.0004) * math.sqrt(minutes)
            )
        return self._update(now, seconds, shares_open)

    def jump(self, percent: float) -> None:
        """A sudden move, as after surprise news. It shows at the next step."""
        for name in self._spots:
            self._spots[name] *= 1 + percent / 100
        self._vix = min(60.0, self._vix + 1.5 * abs(percent))

    def _update(self, now: datetime, seconds: float, shares_open: bool) -> set[str]:
        now_ms = int(now.timestamp() * 1000)
        changed = set()
        for key, quote in self.quotes.items():
            kind = quote.contract.kind
            if kind == "INDEX":
                price = _round(self._fair(quote.contract, now)[0], quote.contract.tick)
                if shares_open and (price != quote.price or quote.day is None):
                    quote.trade(price, 0, now_ms)
                    changed.add(key)
                continue
            if kind == "EQ" and not shares_open:
                continue
            moved = self._requote(quote, now)
            traded = self.random.random() < 1 - math.exp(-self._trade_rate(quote) * seconds)
            if traded:
                buyer = self.random.random() < 0.5
                side = quote.asks if buyer else quote.bids
                if side:
                    lots = 1 + int(self.random.expovariate(0.3))
                    size = quote.contract.lot * lots * (20 if kind == "EQ" else 1)
                    quote.trade(side[0][0], size, now_ms)
                    if kind != "EQ":
                        opened = self.random.randint(-lots, lots) * quote.contract.lot
                        quote.open_interest = max(0, quote.open_interest + opened)
            if moved or traded:
                changed.add(key)
        return changed

    def _years_left(self, contract: Contract, now: datetime) -> float:
        end = datetime.combine(contract.expiry, self._expiry_time, market.IST)
        return max(60.0, (end - now).total_seconds()) / (365 * 86_400)

    def _forward(self, contract: Contract, now: datetime) -> float:
        years = self._years_left(contract, now)
        # The gap between future and index closes as expiry comes near.
        spot = self._spots[contract.underlying]
        return spot * (math.exp(CARRY * years) + self._basis * min(1.0, years * 365))

    def _fair(self, contract: Contract, now: datetime) -> tuple[float, float, Greeks | None]:
        """Price before the buy and sell spread, implied volatility and Greeks."""
        if contract.key == VIX_KEY:
            return self._vix, 0.0, None
        if contract.kind == "INDEX":
            return self._spots[contract.symbol], 0.0, None
        if contract.kind == "EQ":
            _, _, base, follows = SHARES[contract.symbol]
            index = BANKNIFTY if contract.symbol in BANKNIFTY.stocks else NIFTY
            move = follows * math.log(self._spots[index.id] / self._anchors[index.id])
            move += self._own_moves[contract.symbol]
            return base * math.exp(move), 0.0, None
        forward = self._forward(contract, now)
        if contract.kind == "FUT":
            return forward, 0.0, None
        # Low strikes cost more in volatility terms, and both far ends curve up.
        years = self._years_left(contract, now)
        away = math.log(contract.strike / forward) / math.sqrt(max(years, 5 / 365))
        shape = 1 - 0.25 * away + 0.6 * away * away
        usual = self._vix / 100 * INDEXES[contract.underlying].vol_over_vix
        vol = usual * math.exp(self._vol_noise) * min(3.0, shape)
        greeks = value_option(contract.kind == "CE", forward, contract.strike, years, vol)
        return greeks.price, vol, greeks

    def _nearness(self, contract: Contract) -> float:
        """How busy this expiry is, from 1 for the nearest down."""
        name = contract.underlying
        return LATER_EXPIRY[name] ** self._expiries[name].index(contract.expiry)

    def _steps_away(self, contract: Contract) -> float:
        """Distance from the money, in strikes."""
        index = INDEXES[contract.underlying]
        return abs(contract.strike - self._spots[index.id]) / index.step

    def _trade_rate(self, quote: Quote) -> float:
        """Trades each second."""
        contract = quote.contract
        if contract.kind == "EQ":
            return 3.0
        if contract.kind == "FUT":
            return 5.0 * self._nearness(contract)
        away = self._steps_away(contract)
        return 4.0 * math.exp(-away / 6) * self._nearness(contract)

    def _requote(self, quote: Quote, now: datetime) -> bool:
        """Refresh the five levels of buyers and sellers. True if anything visible changed."""
        contract = quote.contract
        if contract.kind == "INDEX":
            return False
        fair, quote.iv, quote.greeks = self._fair(contract, now)
        tick = contract.tick
        if contract.kind in ("CE", "PE"):
            away = self._steps_away(contract)
            half = 0.25 + 0.0015 * fair * (1 + away / 10) / math.sqrt(self._nearness(contract))
        else:
            half = 0.00004 * fair
        best_bid = math.floor((fair - half) / tick)
        best_ask = max(best_bid + 1, math.ceil((fair + half) / tick))
        old_bid = round(quote.bids[0][0] / tick) if quote.bids else 0
        same = quote.asks and old_bid == max(best_bid, 0)
        same = same and round(quote.asks[0][0] / tick) == best_ask
        if same and self.random.random() > 0.2:
            return False
        gap = max(1, round(half / tick / 2))
        size = contract.lot * (40 if contract.kind == "EQ" else 1)
        quote.bids, quote.asks = [], []
        for level in range(DEPTH):
            lots = 1 + int(self.random.random() * (10 + 10 * level))
            if best_bid - level * gap > 0:
                quote.bids.append((round((best_bid - level * gap) * tick, 2), size * lots))
            lots = 1 + int(self.random.random() * (10 + 10 * level))
            quote.asks.append((round((best_ask + level * gap) * tick, 2), size * lots))
        quote.buy_quantity = 12 * sum(q for _, q in quote.bids)
        quote.sell_quantity = 12 * sum(q for _, q in quote.asks)
        return True

    # Reading

    def in_the_money(self, index: Index, side: str) -> Quote:
        """The first in-the-money option of the nearest expiry."""
        spot = self.quotes[index.key].price
        nearest = self._expiries[index.id][0]
        chain = [
            q
            for q in self.quotes.values()
            if q.contract.kind == side
            and q.contract.underlying == index.id
            and q.contract.expiry == nearest
            and (q.contract.strike < spot if side == "CE" else q.contract.strike > spot)
        ]
        return min(chain, key=lambda q: abs(q.contract.strike - spot))


def _round(price: float, tick: float) -> float:
    return round(max(1, round(price / tick)) * tick, 2)
