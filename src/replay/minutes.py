"""A past day rebuilt from one-minute prices.

The index and India VIX are real. Option prices are real for contracts that had not expired when
the day was saved, and worked out by formula otherwise. One-minute prices do not say what happened
inside a minute, so the path between its open, high, low and close is filled in at random. The
same day always gets the same path.
"""

import json
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from collector import market
from collector.indexes import INDEXES, VIX_KEY, Index
from collector.storage import write_parquet
from collector.upstox.instruments import Instrument
from engine.day import fill_forward
from engine.pricing import CALL, PUT, price

GRID = 5  # seconds between the points where a price must be exact
LAST = 55  # the second at which a minute reaches its close
TICK = 0.05
KINDS = {CALL: "CE", PUT: "PE"}
VIX = "INDIAVIX"
# A candle: minute of the session, open, high, low, close.
Candles = list[tuple[int, float, float, float, float]]


@dataclass
class SavedIndex:
    """What is stored for one index. Without `options`, their prices are estimated."""

    spot: Candles
    previous_close: float
    expiry: date
    lot_size: int
    options: dict[tuple[str, float], Candles]  # by kind and strike


def save(path: Path, day: date, vix: Candles, indexes: dict[str, SavedIndex]) -> None:
    rows = [(VIX, "", 0.0, *candle) for candle in vix]
    about = {"day": str(day), "indexes": {}}
    for name, saved in indexes.items():
        rows += [(name, "", 0.0, *candle) for candle in saved.spot]
        for (kind, strike), candles in saved.options.items():
            rows += [(name, kind, strike, *candle) for candle in candles]
        about["indexes"][name] = {
            "previous_close": saved.previous_close,
            "expiry": str(saved.expiry),
            "lot_size": saved.lot_size,
        }
    names = ("name", "kind", "strike", "minute", "open", "high", "low", "close")
    table = pa.table(dict(zip(names, map(list, zip(*rows, strict=True)), strict=True)))
    write_parquet(table.replace_schema_metadata({"replay": json.dumps(about)}), path)


def load(path: Path) -> "MinuteDay":
    table = pq.read_table(path)
    about = json.loads(table.schema.metadata[b"replay"])
    found: dict[tuple, Candles] = {}
    columns = [column.to_pylist() for column in table.columns]
    for name, kind, strike, *candle in zip(*columns, strict=True):
        found.setdefault((name, kind, strike), []).append(tuple(candle))
    indexes = {
        name: SavedIndex(
            found[name, "", 0.0],
            values["previous_close"],
            date.fromisoformat(values["expiry"]),
            values["lot_size"],
            {(k, s): c for (n, k, s), c in found.items() if n == name and k},
        )
        for name, values in about["indexes"].items()
    }
    return MinuteDay(date.fromisoformat(about["day"]), found[VIX, "", 0.0], indexes)


def _table(candles: Candles, minutes: int) -> np.ndarray:
    result = np.full((minutes, 4), np.nan)
    for minute, *values in candles:
        if 0 <= minute < minutes:
            result[minute] = values
    return result


def _without_holes(table: np.ndarray) -> np.ndarray:
    """A missing minute repeats the last price. Before the first one, it is the first open."""
    last = fill_forward(table[:, 3], len(table))
    first = table[np.flatnonzero(np.isfinite(table[:, 3]))[0], 0]
    last = np.where(np.isfinite(last), last, first)
    return np.where(np.isfinite(table), table, last[:, None])


def second_by_second(table: np.ndarray, random: np.random.Generator) -> np.ndarray:
    """One price a second that touches every open, high, low and close.

    Whether the high or the low comes first is a coin toss, and so is when. Otherwise the first
    seconds of a minute would give away how it ends.
    """
    result = np.empty(60 * len(table))
    for minute, (first, high, low, last) in enumerate(table):
        turns = GRID * np.sort(random.choice(np.arange(1, LAST // GRID), 2, replace=False))
        extremes = (high, low) if random.random() < 0.5 else (low, high)
        seconds = np.arange(60)
        values = np.interp(seconds, [0, *turns, LAST], [first, *extremes, last])
        noise = random.normal(0, 0.08 * (high - low), 60)
        noise[[0, *turns]], noise[LAST:] = 0, 0
        result[60 * minute : 60 * minute + 60] = np.clip(values + noise, low, high)
    return result


class _Chain:
    """The options of one index, priced from its path."""

    def __init__(self, day: date, session: market.Session, index: Index, saved: SavedIndex,
                 spot: np.ndarray, vix: np.ndarray):  # fmt: skip
        self.index, self.saved = index, saved
        self.real = bool(saved.options)
        minutes = len(spot)
        if self.real:
            self.strikes = np.array(sorted({strike for _, strike in saved.options}))
        else:
            step = index.step
            low = np.floor(spot[:, 2].min() / step) - 12
            high = np.ceil(spot[:, 1].max() / step) + 12
            self.strikes = np.arange(low, high + 1) * step
        self._seconds_left = (market.at(saved.expiry, 15, 30) - session.start).total_seconds()
        self.path = second_by_second(
            spot, np.random.default_rng([day.toordinal(), int(index.dhan_id)])
        )
        self.instruments = [
            Instrument(
                f"{index.id}|{KINDS[side]}|{strike:g}",
                f"{index.id} {strike:g} {KINDS[side]}",
                KINDS[side],
                saved.expiry,
                float(strike),
                saved.lot_size,
                index.id,
            )
            for side in KINDS
            for strike in self.strikes
        ]
        if not self.real:
            return
        self._low = np.full((minutes, 2, len(self.strikes)), np.nan)
        self._high = self._low.copy()
        # How far real prices are from the formula at the start and end of each minute.
        self._gaps = np.full((2, minutes, 2, len(self.strikes)), np.nan)
        for (kind, strike), candles in saved.options.items():
            side = CALL if kind == "CE" else PUT
            place = int(np.searchsorted(self.strikes, strike))
            table = _table(candles, minutes)
            self._high[:, side, place], self._low[:, side, place] = table[:, 1], table[:, 2]
            self._gaps[0, :, side, place] = table[:, 0]
            self._gaps[1, :, side, place] = table[:, 3]
        for minute in range(minutes):
            at_open = self._formula(60 * minute, spot[minute, 0], vix[minute, 0])
            at_close = self._formula(60 * minute + LAST, spot[minute, 3], vix[minute, 3])
            self._gaps[0, minute] -= at_open
            self._gaps[1, minute] -= at_close
        # In a minute without a trade, the gap stays what it was.
        self._gaps[1] = np.nan_to_num(fill_forward(self._gaps[1], minutes))
        before = np.concatenate([np.zeros((1, *self._gaps.shape[2:])), self._gaps[1, :-1]])
        self._gaps[0] = np.where(np.isfinite(self._gaps[0]), self._gaps[0], before)

    def _formula(self, second: float, spot: float, vix: float) -> np.ndarray:
        years = max(self._seconds_left - second, 60) / (365 * 86_400)
        vol = vix / 100 * self.index.vol_over_vix
        return price(np.array([[CALL], [PUT]]), spot, self.strikes[None, :], years, vol)

    def prices(self, second: int, vix: float) -> np.ndarray:
        """By side and strike."""
        values = self._formula(second, self.path[second], vix)
        if self.real:
            minute, inside = divmod(second, 60)
            share = min(inside / LAST, 1)
            first, last = self._gaps[:, minute]
            values = values + (1 - share) * first + share * last
            values = np.fmin(np.fmax(values, self._low[minute]), self._high[minute])
        return np.maximum(np.round(values / TICK), 1) * TICK

    def _half_gap(self, values: np.ndarray, spot: float) -> np.ndarray:
        """Nobody stores old quotes for free, so the gap between buyers and sellers is assumed."""
        away = np.abs(self.strikes - spot) / self.index.step
        return 0.25 + 0.0015 * values * (1 + away / 10)

    def bid(self, side: int, strike: float, second: int, vix: float) -> float | None:
        """What a seller would get. The same number as in `rows`."""
        values = self.prices(second, vix)
        bids = np.floor((values - self._half_gap(values, self.path[second])) / TICK)
        found = bids[side, int(np.searchsorted(self.strikes, strike))]
        return round(float(found) * TICK, 2) if found > 0 else None

    def rows(self, second: int, vix: float) -> Iterator[dict]:
        spot = self.path[second]
        yield {
            "key": self.index.key,
            "price": round(float(spot), 2),
            "previous_close": self.saved.previous_close,
        }
        values = self.prices(second, vix)
        half = self._half_gap(values, spot)
        bids = np.floor((values - half) / TICK).ravel().astype(int).tolist()
        asks = np.ceil((values + half) / TICK).ravel().astype(int).tolist()
        gaps = np.maximum(np.round(half / TICK / 2), 1).ravel().astype(int).tolist()
        lot = self.saved.lot_size
        for option, value, bid, ask, gap in zip(
            self.instruments, values.ravel().tolist(), bids, asks, gaps, strict=True
        ):
            row = {"key": option.key, "price": round(value, 2), "previous_close": None}
            for level in range(5):
                units = lot * 10 * (level + 1)
                if bid - level * gap > 0:
                    row[f"bid_price_{level + 1}"] = round((bid - level * gap) * TICK, 2)
                    row[f"bid_quantity_{level + 1}"] = units
                row[f"ask_price_{level + 1}"] = round((ask + level * gap) * TICK, 2)
                row[f"ask_quantity_{level + 1}"] = units
            yield row


class MinuteDay:
    def __init__(self, day: date, vix: Candles, indexes: dict[str, SavedIndex]):
        self.day, self.session = day, market.session_for(day)
        minutes = int((self.session.end - self.session.start).total_seconds() // 60)
        table = _without_holes(_table(vix, minutes))
        self._vix = second_by_second(table, np.random.default_rng([day.toordinal(), 0]))
        self._chains = {}
        for name, saved in indexes.items():
            spot = _without_holes(_table(saved.spot, minutes))
            chain = _Chain(day, self.session, INDEXES[name], saved, spot, table)
            self._chains[name] = chain

    @property
    def options(self) -> dict[str, list[Instrument]]:
        return {name: chain.instruments for name, chain in self._chains.items()}

    def kind(self, index: str) -> str:
        return "minute" if self._chains[index].real else "estimated"

    def about(self, index: str) -> str:
        """Which prices are real, for the person practising."""
        if self._chains[index].real:
            return (
                "Real index and option prices for each minute. Moves inside a minute and the "
                "gap between buyers and sellers are filled in."
            )
        return (
            "Real index and India VIX prices for each minute. Option prices are estimated from "
            "them by formula, because real ones for this day are not stored."
        )

    def bids(self, index: str, side: int, strike: float, seconds: Sequence[int]) -> list:
        """What a seller of this option would get at each of these seconds after 9:15."""
        chain = self._chains[index]
        return [chain.bid(side, strike, s, float(self._vix[s])) for s in seconds]

    def rows(self, _: datetime | None, now: datetime) -> list[dict]:
        """Prices at `now`, like rows from the live feed."""
        second = int((now - self.session.start).total_seconds())
        second = min(max(second, 0), len(self._vix) - 1)
        vix = float(self._vix[second])
        rows = [{"key": VIX_KEY, "price": round(vix, 2), "previous_close": None}]
        for chain in self._chains.values():
            rows += chain.rows(second, vix)
        return rows
