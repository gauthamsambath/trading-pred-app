"""The newest prices, and the index minute by minute, built from live feed rows."""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from math import ceil

import numpy as np

from collector.indexes import VIX_KEY
from collector.market import Session, option_close, trading_expiry
from collector.upstox.instruments import Instrument
from engine import strikes as chosen
from engine.day import MINUTES, Day, Past, empty_options, fill_forward, strike_grid
from engine.features import NAMES, STALE, choose_strikes, features
from engine.pricing import CALL, PUT
from engine.settings import Settings

from .candles import Candles

STALE_SECONDS = 15
LONGEST = 435  # minutes from 9:15 to 16:30. A practice session can last longer, but ends here


@dataclass
class Quote:
    price: float
    bid: float | None
    ask: float | None
    seen: datetime
    bids: list[tuple[float, int]] = field(default_factory=list)  # best first, as (price, units)
    asks: list[tuple[float, int]] = field(default_factory=list)
    traded: float | None = None  # units since the open
    interest: float | None = None  # open interest, in units

    @property
    def sell_at(self) -> float:
        return self.bid or self.price

    @property
    def buy_at(self) -> float:
        return self.ask or self.price


def _levels(row: dict, way: str) -> list[tuple[float, int]]:
    """The five best prices on offer. A level without a price or a size is left out."""
    found = [(row.get(f"{way}_price_{n}"), row.get(f"{way}_quantity_{n}")) for n in range(1, 6)]
    return [(price, int(size)) for price, size in found if price and size]


class Board:
    """Minutes are counted from the start of the session, so evening practice works too."""

    def __init__(self, session: Session, options: list[Instrument], settings: Settings):
        self.session = session
        self.settings, self.index = settings, settings.index
        expiries = sorted({o.expiry for o in options})
        self.expiry: date = trading_expiry(self.index, session.day, expiries)
        chain = [o for o in options if o.expiry == self.expiry]
        self._places = {o.key: (o.kind == "PE", o.strike) for o in chain}
        self._keys = {place: key for key, place in self._places.items()}
        self.close = min(
            option_close(session, self.expiry), session.start + timedelta(minutes=LONGEST)
        )  # these options stop trading
        self.candles = Candles(session)
        self.lot_size: int = chain[0].lot_size
        self.strikes = sorted({o.strike for o in chain})
        self._quotes: dict[tuple[bool, float], Quote] = {}
        self.earlier_interest: dict[str, float | None] = {}  # by key, when yesterday ended
        self.spot: float | None = None
        self.spot_seen: datetime | None = None
        self.previous_close: float | None = None
        self.vix: float | None = None
        self._option_seen: datetime | None = None
        # The engine's days end at 15:14. Here signals go on until the options stop.
        self._minutes = max(MINUTES, ceil((self.close - session.start).total_seconds() / 60))
        self._spot = np.full((self._minutes, 4), np.nan)
        self._vix = np.full(self._minutes, np.nan)
        self._grid = strike_grid(self.strikes[0], self.strikes[-1], self.index.step)
        self._options = empty_options(len(self._grid), self._minutes)
        self._traded: dict[str, tuple[int, float, float]] = {}  # bar, total before it, total now
        self._choice: dict[int, tuple[float, bool]] | None = None
        # How one of your own rules wants its strike, while it is the chosen buy model. It changes
        # `strike`, which the screen shows and buys. The models and rules on trial ask for `usual`.
        self.wanted: dict | None = None

    def bar(self, now: datetime) -> int:
        return int((now - self.session.start).total_seconds() // 60)

    def left(self, now: datetime) -> float:
        """Minutes until these options stop trading."""
        return (self.close - now).total_seconds() / 60

    def update(self, rows: list[dict], now: datetime) -> None:
        self._choice = None
        step = self.index.step
        for row in rows:
            price, key = row["price"], row["key"]
            if not price:
                continue
            if key in (self.index.key, VIX_KEY) or key in self._places:
                self.candles.add(key, now, price, row.get("volume"))
            if key == self.index.key:
                self.spot, self.spot_seen = price, now
                self.previous_close = row["previous_close"] or self.previous_close
                self.add_index(self.bar(now), price, price, price, price)
            elif key == VIX_KEY:
                self.vix = price
                if 0 <= self.bar(now) < self._minutes:
                    self._vix[self.bar(now)] = price
            elif key in self._places:
                before = self._quotes.get(self._places[key])
                traded, interest = row.get("volume"), row.get("open_interest")
                quote = Quote(
                    price,
                    row.get("bid_price_1"),
                    row.get("ask_price_1"),
                    now,
                    _levels(row, "bid"),
                    _levels(row, "ask"),
                    before.traded if traded is None and before else traded,
                    before.interest if interest is None and before else interest,
                )
                self._quotes[self._places[key]] = quote
                self._option_seen = now
                is_put, strike = self._places[key]
                if 0 <= self.bar(now) < self._minutes and strike % step == 0:
                    place = round((strike - self._grid[0]) / step)
                    side = PUT if is_put else CALL
                    spot = side, self.bar(now), place
                    self._options["close"][spot] = price
                    if row.get("open_interest"):
                        self._options["oi"][spot] = row["open_interest"]
                    if row.get("volume") is not None:
                        self._options["volume"][spot] = self._volume(key, now, row["volume"])

    def _volume(self, key: str, now: datetime, total: float) -> float:
        """What was traded in this minute. The feed only gives the total since the open."""
        bar = self.bar(now)
        last, before, newest = self._traded.get(key, (bar, total if bar else 0, total))
        if bar > last:
            before = newest
        self._traded[key] = bar, before, total
        return total - before

    def add_index(self, bar: int, first: float, high: float, low: float, last: float) -> None:
        if not 0 <= bar < self._minutes:
            return
        row = self._spot[bar]
        if np.isnan(row[0]):
            row[0] = first
        row[1], row[2], row[3] = np.fmax(row[1], high), np.fmin(row[2], low), last

    def quote(self, side: int, strike: float) -> Quote | None:
        return self._quotes.get((side != CALL, strike))

    def key(self, side: int, strike: float) -> str | None:
        """Upstox's name for an option."""
        return self._keys.get((side != CALL, strike))

    def quoted(self) -> list[float]:
        """The strikes that have live prices."""
        return sorted({strike for _, strike in self._quotes})

    def strike(self, side: int) -> float | None:
        """The strike to buy right now, by the same rule as the backtest."""
        if self.wanted:
            return self.strike_by(self.wanted, side) or self.usual(side)[0]
        return self.usual(side)[0]

    def suits(self, side: int) -> bool:
        """Whether that strike may be bought: within the premium limit and moving enough with the
        index, or simply there when a rule of yours chose it."""
        return bool(self.strike_by(self.wanted, side)) if self.wanted else self.usual(side)[1]

    def usual(self, side: int) -> tuple[float | None, bool]:
        """The app's own choice, and whether it suits."""
        choice = self._choose()
        return choice[side] if choice else (None, False)

    def strike_by(self, choice: dict, side: int) -> float | None:
        """The strike that one of your own rules asks for, or None while it has no price."""
        known = np.flatnonzero(np.isfinite(self._spot[:, 3]))
        if not len(known):
            return None
        end = known[-1] + 1
        close = fill_forward(self._options["close"][side, max(end - STALE - 1, 0) : end], STALE)
        spot = self._spot[end - 1 : end, 3]
        found = chosen.wanted(choice, side, spot, self._grid, close[-1:], self.index.step)
        return float(found[0]) if np.isfinite(found[0]) else None

    def _choose(self) -> dict[int, tuple[float, bool]] | None:
        known = np.flatnonzero(np.isfinite(self._spot[:, 3]))
        if self._choice is None and len(known):
            strikes, allowed = choose_strikes(self._day(), self.settings)
            bar = known[-1]
            self._choice = {s: (float(strikes[s, bar]), bool(allowed[s, bar])) for s in (CALL, PUT)}
        return self._choice

    def _day(self) -> Day:
        day, expiry = self.session.day, self.expiry
        step = self.index.step
        return Day(day, expiry, self._spot, self._vix, self._grid, self._options, step=step)

    def index_fresh(self, now: datetime) -> bool:
        return self._recent(self.spot_seen, now)

    def fresh(self, now: datetime) -> bool:
        """Whether prices are arriving. Options trade on after the shares behind the index stop."""
        after = now >= self.session.cash_end and self._recent(self._option_seen, now)
        return after or self.index_fresh(now)

    @staticmethod
    def _recent(seen: datetime | None, now: datetime) -> bool:
        return seen is not None and (now - seen).total_seconds() <= STALE_SECONDS

    def minutes(self, before: int) -> np.ndarray:
        """The index's finished minutes, as rows of open, high, low and close."""
        return self._spot[: max(before, 0)]

    @property
    def closes(self) -> np.ndarray:
        """The index at the end of every minute."""
        return self._spot[:, 3].copy()

    def inputs(self, past: Past) -> np.ndarray:
        """Everything the engine's models look at, for the strikes the screen would buy."""
        day = self._day()
        return features(day, past, choose_strikes(day, self.settings)[0])

    def path(self, side: int, strike: float) -> np.ndarray:
        """An option's last price in every minute."""
        return self._options["close"][side, :, round((strike - self._grid[0]) / self.index.step)]

    def readings(self) -> dict[str, np.ndarray]:
        """The engine's index inputs for calls, as one value a minute."""
        table = features(self._day(), Past())[CALL]
        return {name: table[:, place] for place, name in enumerate(NAMES)}
