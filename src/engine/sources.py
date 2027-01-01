"""Turn stored market data into `Day` objects.

real       Option prices downloaded from Dhan or Upstox, or recorded live. Only these results count.
estimated  Real index prices, with option prices worked out by formula.
"""

import hashlib
import logging
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import duckdb
import numpy as np

from collector.config import CollectorError
from collector.indexes import Index
from collector.market import expiries, trading_expiry

from .day import (
    FIELDS,
    FIRST_SIGNAL,
    MINUTES,
    OPEN_MINUTE,
    Day,
    empty_options,
    fill_forward,
    strike_grid,
)
from .features import column, itm_strike, pick
from .gaps import fill_gaps
from .pricing import price

log = logging.getLogger("engine")

VIX = "INDIAVIX"
FORMULA = 2  # goes up when estimated prices change
VOL_MINUTES = (15, 60, 120, 180, 240, 300, 345)  # after 9:15
# For each index, the most days to expiry and the curve for them. Nifty 50 was measured on 165 days
# from May to December 2026 (Dhan), Bank Nifty on 23 from November 2026 (Upstox), so its curves
# are less certain.
USUAL_VOL = {
    "NIFTY": (
        (2, (1.189, 1.160, 1.155, 1.158, 1.145, 1.119, 1.115)),
        (999, (0.926, 0.912, 0.905, 0.899, 0.894, 0.887, 0.878)),
    ),
    "BANKNIFTY": (
        (7, (1.189, 1.171, 1.163, 1.167, 1.134, 1.108, 1.086)),
        (999, (1.119, 1.111, 1.107, 1.108, 1.101, 1.098, 1.095)),
    ),
}
MIN_SPOT_MINUTES = 330  # fewer than this is a holiday session or a broken recording
MIN_OPTION_SHARE = 0.8  # share of minutes with a price near the money
IST_SECONDS = 19_800
HOLIDAY_SHIFT = 4  # days


@dataclass(frozen=True)
class Item:
    """A day that can be loaded, and what it depends on."""

    date: date
    stamp: str
    kind: str


def connect() -> duckdb.DuckDBPyConnection:
    db = duckdb.connect()
    db.execute("SET TimeZone = 'Asia/Kolkata'")
    return db


def stamp(*paths: Path) -> str:
    parts = [f"{p.name}:{p.stat().st_size}:{p.stat().st_mtime_ns}" for p in paths if p.exists()]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


class IndexBars:
    """One-minute index and India VIX prices. Dhan's file wins where both brokers have a month."""

    def __init__(self, history: Path):
        self._folders = [history / "index", history / "upstox_index"]
        self._bars: dict[str, dict[date, np.ndarray]] = {}

    def files(self, name: str) -> list[Path]:
        return [p for folder in self._folders for p in sorted((folder / name).glob("*.parquet"))]

    def days(self, name: str) -> dict[date, np.ndarray]:
        if name not in self._bars:
            found: dict[date, np.ndarray] = {}
            for path in self.files(name):
                for day, bars in index_days(path).items():
                    if day not in found or _count(bars) > _count(found[day]):
                        found[day] = bars
            self._bars[name] = found
        return self._bars[name]

    def stamp(self, name: str, day: date) -> str:
        file = f"{day:%Y-%m}.parquet"
        return stamp(*(folder / n / file for folder in self._folders for n in (name, VIX)))


def recent_index_days(
    history: Path, name: str, today: date, back: int = 30
) -> dict[date, np.ndarray]:
    """The days of about a month before `today`, or of `back` days, without reading all years."""
    months = {f"{today - timedelta(days=n):%Y-%m}" for n in (*range(0, back, 15), back)}
    bars, found = IndexBars(history), {}
    for path in bars.files(name):
        if path.stem in months:
            for day, table in index_days(path).items():
                if day not in found or _count(table) > _count(found[day]):
                    found[day] = table
    return found


def _days_in(path: Path) -> set[date]:
    with connect() as db:
        rows = db.execute("SELECT DISTINCT time::DATE FROM read_parquet(?)", [str(path)])
        return {day for (day,) in rows.fetchall()}


def _count(bars: np.ndarray) -> int:
    return int(np.isfinite(bars[:, 3]).sum())


def index_days(path: Path) -> dict[date, np.ndarray]:
    with connect() as db:
        rows = db.execute(
            f"""SELECT time::DATE AS day, epoch(time)::BIGINT AS seconds, open, high, low, close
                FROM read_parquet(?) WHERE close > 0 AND {_BAR} BETWEEN 0 AND {MINUTES - 1}
                ORDER BY time""",
            [str(path)],
        ).fetchnumpy()
    result = {}
    bars = _bar_of(rows["seconds"])
    days = rows["day"].astype("datetime64[D]")
    for day in np.unique(days):
        mask = days == day
        table = np.full((MINUTES, 4), np.nan)
        for place, name in enumerate(("open", "high", "low", "close")):
            table[bars[mask], place] = np.ma.filled(rows[name][mask].astype(float), np.nan)
        result[day.item()] = table
    return result


_BAR = f"((epoch(time)::BIGINT + {IST_SECONDS}) % 86400) // 60 - {OPEN_MINUTE}"


def _bar_of(seconds: np.ndarray) -> np.ndarray:
    return ((np.asarray(seconds, np.int64) + IST_SECONDS) % 86_400) // 60 - OPEN_MINUTE


class RealSource:
    name = "real"
    can_go_live = True

    def __init__(self, data: Path, index: Index):
        self.index = index
        # Dhan first: its prices are used where both brokers have a day.
        names = ("contracts", "upstox_contracts")
        self._folders = [data / "history" / name / index.id for name in names]
        self._live = data / "live"
        self._bars = IndexBars(data / "history")
        self._stored: dict[date, list[tuple[Path, set[date]]]] | None = None
        self._calendar: list[date] = []
        self._loaded: tuple[date | None, dict[Path, dict]] = (None, {})

    def items(self) -> list[Item]:
        found = {}
        self._stored = None  # look at the files again, because they grow
        for day in sorted(self._bars.days(self.index.id)) if self._files() else []:
            if paths := self._holding(day)[1]:
                mark = f"{stamp(*paths)}{self._bars.stamp(self.index.id, day)}"
                found[day] = Item(day, mark, "history")
        for path in sorted((self._live / "ticks").glob("????-??-??.parquet")):
            day = date.fromisoformat(path.stem)
            older = found.get(day)
            mark = stamp(path, self._live / "contracts" / path.name)
            # Recorded days have real quotes, so they come first. The history fills in if one
            # is broken.
            found[day] = Item(day, mark + (older.stamp if older else ""), "live")
        return [found[day] for day in sorted(found)]

    def _files(self) -> dict[date, list[tuple[Path, set[date]]]]:
        """For each expiry, its files and the days each one has prices for."""
        if self._stored is None:
            self._stored = {}
            for folder in self._folders:
                for path in sorted(folder.glob("????-??-??.parquet")):
                    expiry = date.fromisoformat(path.stem)
                    self._stored.setdefault(expiry, []).append((path, _days_in(path)))
            self._calendar = expiries(self.index, self._bars.days(self.index.id))
        return self._stored

    def _holding(self, day: date) -> tuple[date | None, list[Path]]:
        """The contract to trade on `day`, and the files with its prices. Best file first."""
        files = self._files()
        try:
            expiry = trading_expiry(self.index, day, sorted(files))
            due = trading_expiry(self.index, day, self._calendar)
        except IndexError:  # its contract is not stored yet
            return None, []
        # When the right contract was never stored, the next one in the folder is a later week or
        # month, and must not stand in for it. Holidays move an expiry by a few days at most.
        if abs((expiry - due).days) > HOLIDAY_SHIFT:
            return None, []
        return expiry, [path for path, days in files[expiry] if day in days]

    def load(self, item: Item) -> Day | None:
        day = self._load_live(item) if item.kind == "live" else None
        return day or self._load_history(item)

    def _load_history(self, item: Item) -> Day | None:
        spot = self._bars.days(self.index.id).get(item.date)
        if spot is None or _count(spot) < MIN_SPOT_MINUTES:
            return None
        expiry, paths = self._holding(item.date)
        if self._loaded[0] != expiry:
            self._loaded = (expiry, {})
        for path in paths:
            if path not in self._loaded[1]:
                self._loaded[1][path] = self._read_expiry(path)
            rows = self._loaded[1][path].get(item.date)
            day = self._from_rows(item, expiry, spot, rows) if rows else None
            if day:
                return day
        return None

    def stored(self, day: date) -> tuple[date, dict[str, np.ndarray]] | None:
        """The expiry traded on a past day and its real option prices, without filling any gaps.
        None when they are not stored, or too few of them."""
        spot = self._bars.days(self.index.id).get(day)
        if spot is None or _count(spot) < MIN_SPOT_MINUTES:
            return None
        expiry, paths = self._holding(day)
        for path in paths:
            rows = self._read_expiry(path, day).get(day)
            if rows and self._from_rows(Item(day, "", "history"), expiry, spot, rows):
                return expiry, rows
        return None

    def _from_rows(self, item: Item, expiry: date, spot: np.ndarray, rows: dict) -> Day | None:
        strikes = strike_grid(rows["strike"].min(), rows["strike"].max(), self.index.step)
        options = empty_options(len(strikes))
        place = np.round((rows["strike"] - strikes[0]) / self.index.step).astype(int)
        for name in FIELDS:
            options[name][rows["side"], rows["bar"], place] = rows[name]
        vix = self._bars.days(VIX).get(item.date, np.full((MINUTES, 4), np.nan))[:, 3]
        step = self.index.step
        day = Day(item.date, expiry, spot, vix, strikes, options, None, item.stamp, step=step)
        return fill_gaps(day) if _usable(day) else None

    def _read_expiry(
        self, path: Path, only: date | None = None
    ) -> dict[date, dict[str, np.ndarray]]:
        """Its prices by day, from both the time it was the nearest contract and the one after."""
        with connect() as db:
            rows = db.execute(
                f"""SELECT time::DATE AS day, epoch(time)::BIGINT AS seconds,
                           (side = 'PE')::INT AS side, strike, {", ".join(FIELDS)}
                    FROM read_parquet(?)
                    WHERE strike % {self.index.step} = 0
                      AND {_BAR} BETWEEN 0 AND {MINUTES - 1}
                      AND (?::DATE IS NULL OR time::DATE = ?::DATE)
                    ORDER BY time""",
                [str(path), only, only],
            ).fetchnumpy()
        rows["bar"] = _bar_of(rows.pop("seconds"))
        rows["side"] = np.asarray(rows["side"], int)
        for name in FIELDS:
            rows[name] = np.ma.filled(rows[name].astype(float), np.nan)
        # Upstox repeats the last price in minutes when nobody traded. That is not a price
        # anyone could have had. A price of zero means the broker had none.
        for name in ("open", "high", "low", "close"):
            real = (rows[name] > 0) & (rows["volume"] != 0)
            rows[name] = np.where(real, rows[name], np.nan)
        days = rows.pop("day").astype("datetime64[D]")
        edges = np.flatnonzero(np.diff(days.astype(int))) + 1
        starts = [0, *edges.tolist()] if len(days) else []
        ends = [*edges.tolist(), len(days)]
        return {
            days[a].item(): {name: np.asarray(v[a:b]) for name, v in rows.items()}
            for a, b in zip(starts, ends, strict=False)
        }

    def _load_live(self, item: Item) -> Day | None:
        ticks = self._live / "ticks" / f"{item.date}.parquet"
        contracts = self._live / "contracts" / f"{item.date}.parquet"
        if not contracts.exists():
            return None
        with connect() as db:
            db.execute(
                f"""CREATE TABLE bars AS
                WITH ticks AS (
                    SELECT *, coalesce(nullif(feed_ms, 0), received_ms) AS ms FROM read_parquet(?)
                    WHERE NOT snapshot AND price > 0
                )
                SELECT key, kind, symbol, bar,
                       arg_min(price, ms) AS open, max(price) AS high, min(price) AS low,
                       arg_max(price, ms) AS close, arg_max(volume, ms) AS total_volume,
                       arg_max(open_interest, ms) AS oi,
                       median((ask_price_1 - bid_price_1) / 2)
                           FILTER (ask_price_1 >= bid_price_1) AS half_spread
                FROM (SELECT *, ((ms // 1000 + {IST_SECONDS}) % 86400) // 60 - {OPEN_MINUTE} AS bar
                      FROM ticks)
                WHERE bar BETWEEN 0 AND {MINUTES - 1}
                GROUP BY ALL""",
                [str(ticks)],
            )
            index = db.execute("SELECT * FROM bars WHERE kind = 'INDEX'").fetchnumpy()
            rows = db.execute(
                """WITH chain AS (SELECT * FROM read_parquet(?)
                               WHERE kind IN ('CE', 'PE') AND underlying = ?)
                SELECT bar, (chain.kind = 'PE')::INT AS side, strike, expiry,
                       open, high, low, close, oi, half_spread,
                       total_volume - lag(total_volume, 1, 0)
                           OVER (PARTITION BY bars.key ORDER BY bar) AS volume
                FROM bars JOIN chain USING (key)
                WHERE expiry = (SELECT min(expiry) FROM chain WHERE expiry > ? OR NOT ?)
                  AND strike % ? = 0""",
                [
                    str(contracts),
                    self.index.id,
                    item.date,
                    self.index.skip_expiry_day,
                    self.index.step,
                ],
            ).fetchnumpy()
        spot, vix = np.full((MINUTES, 4), np.nan), np.full(MINUTES, np.nan)
        symbols = np.asarray(index["symbol"]).astype(str)
        for place, name in enumerate(("open", "high", "low", "close")):
            mask = symbols == self.index.key.split("|")[1]
            spot[index["bar"][mask], place] = index[name][mask]
        mask = symbols == "India VIX"
        vix[index["bar"][mask]] = index["close"][mask]
        if _count(spot) < MIN_SPOT_MINUTES or not len(rows["bar"]):
            return None
        strikes = strike_grid(rows["strike"].min(), rows["strike"].max(), self.index.step)
        options = empty_options(len(strikes))
        half_spread = np.full((2, MINUTES, len(strikes)), np.nan, np.float32)
        place = np.round((rows["strike"] - strikes[0]) / self.index.step).astype(int)
        where = (rows["side"], rows["bar"], place)
        for name in FIELDS:
            options[name][where] = np.ma.filled(rows[name].astype(float), np.nan)
        half_spread[where] = np.ma.filled(rows["half_spread"].astype(float), np.nan)
        expiry = np.asarray(rows["expiry"]).astype("datetime64[D]")[0].item()
        day = Day(
            item.date,
            expiry,
            spot,
            vix,
            strikes,
            options,
            half_spread,
            item.stamp,
            step=self.index.step,
        )
        return day if _usable(day) else None


def usual_vol(index: Index, days_left: int) -> np.ndarray:
    """How much an option moves each minute, compared with what India VIX says.

    Measured on real prices. Options close to expiry move more, and all of them lose value faster
    during the day than a level volatility would give. Without that, holding looks too good.
    """
    curve = next(c for most_days, c in USUAL_VOL[index.id] if days_left <= most_days)
    return np.interp(np.arange(MINUTES), VOL_MINUTES, curve)


def _usable(day: Day) -> bool:
    """At least most minutes need a call and a put price near the money."""
    spot = day.spot[:, 3]
    known = np.isfinite(spot)
    for side in (0, 1):
        prices = pick(
            day.options["close"][side],
            column(day.strikes, itm_strike(side, spot, day.step), day.step),
        )
        share = np.isfinite(prices[known][FIRST_SIGNAL:]).mean()
        if share < MIN_OPTION_SHARE:
            log.warning("%s skipped: option prices cover only %.0f%%", day.date, 100 * share)
            return False
    return True


def formula_day(
    day: date,
    expiry: date,
    spot: np.ndarray,
    vix: np.ndarray,
    vol: np.ndarray,
    mark: str,
    step: int,
) -> Day:
    """Build a day whose option prices follow the index exactly, by the Black-76 formula."""
    low, high = np.nanmin(spot[:, 2]), np.nanmax(spot[:, 1])
    strikes = strike_grid(low - 12 * step, high + 12 * step, step)
    result = Day(
        day, expiry, spot, vix, strikes, empty_options(len(strikes)), None, mark, step=step
    )
    years = result.years_left()[:, None]
    grid, vol = strikes[None, :], vol[:, None]
    for side in (0, 1):
        # A put is worth most when the index is lowest.
        columns = {"open": 0, "close": 3, "high": 1 + side, "low": 2 - side}
        for name, place in columns.items():
            premium = price(side, spot[:, place][:, None], grid, years, vol)
            result.options[name][side] = np.maximum(np.round(premium / 0.05) * 0.05, 0.05)
    for name in ("open", "high", "low", "close"):
        result.options[name][:, ~np.isfinite(spot[:, 3])] = np.nan
    return result


class EstimatedSource:
    name = "estimated"
    can_go_live = False

    def __init__(self, data: Path, index: Index):
        self.index = index
        self._bars = IndexBars(data / "history")
        self._expiries: list[date] | None = None

    def items(self) -> list[Item]:
        days = sorted(self._bars.days(self.index.id))
        self._expiries = expiries(self.index, days)
        mark = f"formula {FORMULA} "
        return [Item(day, mark + self._bars.stamp(self.index.id, day), "index") for day in days]

    def load(self, item: Item) -> Day | None:
        spot = self._bars.days(self.index.id)[item.date]
        if _count(spot) < MIN_SPOT_MINUTES or item.date.weekday() > 4:
            return None
        vix = self._bars.days(VIX).get(item.date)
        if vix is None or _count(vix) < MIN_SPOT_MINUTES / 2:
            return None
        vix = vix[:, 3]
        level = fill_forward(vix, MINUTES)
        level = np.where(np.isfinite(level), level, vix[np.isfinite(vix)][0])
        if self._expiries is None:
            self.items()
        expiry = trading_expiry(self.index, item.date, self._expiries)
        vol = level / 100 * usual_vol(self.index, (expiry - item.date).days)
        return formula_day(item.date, expiry, spot, vix, vol, item.stamp, self.index.step)


def open_source(name: str, data: Path, index: Index):
    if name == "real":
        return RealSource(data, index)
    if name == "estimated":
        return EstimatedSource(data, index)
    raise CollectorError(f"There is no data source called {name}.")
