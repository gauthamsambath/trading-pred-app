"""Find a past day: our own recording, a saved day, the stored history, or Upstox.

The stored history has the real option prices downloaded from Dhan, back to January 2022.

Upstox gives one-minute prices to everyone, without a token. It still has them for option
contracts that have not expired, so a recent day comes with real option prices. Each day is saved
when it is first opened, which keeps those prices after the contracts are gone.
"""

import gzip
import json
import logging
import time as clock_time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
from pathlib import Path
from urllib.parse import quote

import httpx
import numpy as np

from collector import market
from collector.config import CollectorError
from collector.indexes import INDEXES, VIX_KEY, Index
from collector.upstox.api import API_URL, INSTRUMENTS_URL
from engine.sources import MIN_SPOT_MINUTES, VIX, IndexBars, RealSource

from . import minutes, recorded
from .minutes import Candles, MinuteDay, SavedIndex
from .recorded import RecordedDay

log = logging.getLogger("replay")

FIRST_DAY = date(2022, 1, 3)  # Upstox has no one-minute prices before January 2022
QUIET_FROM, QUIET_TO = time(9, 0), time(15, 45)
STRIKES_BEYOND = 12  # strikes past the day's lowest and highest index price
ATTEMPTS = 4


class NoTrading(CollectorError):
    """The market was closed, or open for only part of that day."""


def _candles(table: np.ndarray) -> Candles:
    return [
        (minute, *map(float, row)) for minute, row in enumerate(table) if np.isfinite(row).all()
    ]


def _options(rows: dict[str, np.ndarray]) -> dict[tuple[str, float], Candles]:
    """The rows of a stored contract, by kind and strike."""
    found: dict[tuple[str, float], Candles] = {}
    names = ("side", "strike", "bar", "open", "high", "low", "close")
    for side, strike, bar, *prices in zip(*(rows[n].tolist() for n in names), strict=True):
        if np.isfinite(prices).all():
            found.setdefault((minutes.KINDS[side], strike), []).append((bar, *prices))
    return found


class Shelf:
    def __init__(
        self,
        folder: Path,
        live: Path,
        clock: Callable[[], datetime] = market.now,
        transport: httpx.BaseTransport | None = None,
        data: Path | None = None,
    ):
        """With the `data` folder, days with stored option prices need no download."""
        self._folder, self._live, self._clock = folder, live, clock
        self._transport = transport
        self._bars = IndexBars(data / "history") if data else None
        self._sources = {n: RealSource(data, i) for n, i in INDEXES.items()} if data else {}
        self._listed: tuple[date, list[dict]] | None = None

    def _file(self, day: date) -> Path:
        return self._folder / f"{day}.parquet"

    @property
    def last_day(self) -> date:
        """Today once trading has ended, or else yesterday."""
        now = self._clock()
        return now.date() if now.time() >= QUIET_TO else now.date() - timedelta(days=1)

    def seen_live(self, day: date) -> bool:
        """Whether the app was used that day while the market was open."""
        return any((self._live / "journal").glob(f"{day}-*.json"))

    def load(self, day: date) -> MinuteDay | RecordedDay:
        """This can take some seconds, so do not call it on the event loop."""
        if not FIRST_DAY <= day <= self.last_day:
            raise CollectorError(
                f"Choose a day from {FIRST_DAY:%d %b %Y} to {self.last_day:%d %b %Y}."
            )
        if found := recorded.load(self._live, day):
            return found
        file = self._file(day)
        if file.exists():
            past = minutes.load(file)
            # A day saved with estimated prices is made again once the real ones are stored.
            if past.kind("NIFTY") == "minute" or not self._from_history(day):
                return past
        elif not self._from_history(day):
            self._download(day)
        return minutes.load(file)

    def latest(self) -> MinuteDay | RecordedDay:
        """The most recent trading day, or the newest saved one while the market is open."""
        day = self.last_day
        for back in range(10):
            try:
                return self.load(day - timedelta(days=back))
            except NoTrading:
                continue
            except CollectorError:
                saved = sorted(self._folder.glob("????-??-??.parquet"))
                if not saved:
                    raise
                return minutes.load(saved[-1])
        raise CollectorError("No trading day was found in the last ten days.")

    # Stored prices

    def _from_history(self, day: date) -> bool:
        """Save the day with the real prices on this computer. False if Nifty 50 has none."""
        if not (stored := {n: s.stored(day) for n, s in self._sources.items()}).get("NIFTY"):
            return False
        saved = {}
        for name, index in INDEXES.items():
            days = self._bars.days(name)
            before = [d for d in days if d < day]
            if day not in days or not before:
                return False
            expiry, rows = stored[name] or (
                market.trading_expiry(index, day, market.expiries(index, sorted(days))),
                None,
            )
            closes = days[max(before)][:, 3]
            saved[name] = SavedIndex(
                _candles(days[day]),
                float(closes[np.isfinite(closes)][-1]),
                expiry,
                index.lot_size,
                _options(rows) if rows else {},
            )
        vix = self._bars.days(VIX).get(day)
        if vix is None or not (fear := _candles(vix)):
            return False
        minutes.save(self._file(day), day, fear, saved)
        return True

    # Upstox

    def _download(self, day: date) -> None:
        now = self._clock()
        if day.weekday() > 4:
            raise NoTrading(f"The market was closed on {day:%A %d %b %Y}. Choose another day.")
        if now.weekday() < 5 and QUIET_FROM <= now.time() < QUIET_TO:
            raise CollectorError(
                "New days are fetched after 3:45 pm, so that live prices are never disturbed. "
                "Until then you can replay days you have opened before."
            )
        log.info("Fetching %s from Upstox", day)
        with httpx.Client(timeout=30, transport=self._transport) as client:
            try:
                self._fetch(client, day)
            except (ValueError, KeyError, IndexError):
                log.exception("Unexpected answer from Upstox")
                raise CollectorError("Upstox sent prices that could not be read.") from None

    def _get(self, client: httpx.Client, address: str) -> bytes:
        for attempt in range(ATTEMPTS):
            if attempt:
                clock_time.sleep(2**attempt)
            try:
                response = client.get(address)
            except httpx.TransportError:
                continue
            if response.status_code == 429 or response.status_code >= 500:
                continue
            if response.status_code != 200:
                raise CollectorError(
                    f"Upstox refused to send that day’s prices (HTTP {response.status_code})."
                )
            return response.content
        raise CollectorError("Upstox did not answer. Check the internet connection and try again.")

    def _candles(self, client: httpx.Client, key: str, path: str) -> list[list]:
        address = f"{API_URL}/v3/historical-candle/{path.format(key=quote(key, safe=''))}"
        return (json.loads(self._get(client, address)).get("data") or {}).get("candles") or []

    def _minutes(self, client: httpx.Client, key: str, day: date) -> Candles:
        # Upstox adds a day to its history overnight. Until then it is under "intraday".
        today = day == self._clock().date()
        path = "intraday/{key}/minutes/1" if today else f"{{key}}/minutes/1/{day}/{day}"
        start = market.at(day, 9, 15)
        result = {}
        for moment, *values in self._candles(client, key, path):
            minute = int((datetime.fromisoformat(moment) - start).total_seconds() // 60)
            if 0 <= minute < 24 * 60 and all(v > 0 for v in values[:4]):
                result[minute] = (minute, *(float(v) for v in values[:4]))
        return [result[minute] for minute in sorted(result)]

    def _fetch(self, client: httpx.Client, day: date) -> None:
        spots = {name: self._minutes(client, i.key, day) for name, i in INDEXES.items()}
        vix = self._minutes(client, VIX_KEY, day)
        if min(map(len, (*spots.values(), vix))) < MIN_SPOT_MINUTES:
            raise NoTrading(
                f"The market was closed for all or part of {day:%A %d %b %Y}. Choose another day."
            )
        saved = {}
        for name, index in INDEXES.items():
            daily = self._daily(client, index, day)
            expiry, contracts = self._contracts(client, index, day, sorted({*daily, day}))
            low, high = min(c[3] for c in spots[name]), max(c[2] for c in spots[name])
            edge = STRIKES_BEYOND * index.step
            wanted = [
                c
                for c in contracts
                if low - edge <= c["strike_price"] <= high + edge
                and c["strike_price"] % index.step == 0
            ]
            with ThreadPoolExecutor(6) as pool:
                keys = [c["instrument_key"] for c in wanted]
                prices = list(pool.map(lambda key: self._minutes(client, key, day), keys))
            saved[name] = SavedIndex(
                spots[name],
                daily[max(d for d in daily if d < day)],
                expiry,
                int(contracts[0]["lot_size"]) if any(prices) else index.lot_size,
                {
                    (c["instrument_type"], float(c["strike_price"])): candles
                    for c, candles in zip(wanted, prices, strict=True)
                    if candles
                },
            )
        minutes.save(self._file(day), day, vix, saved)

    def _daily(self, client: httpx.Client, index: Index, day: date) -> dict[date, float]:
        """Closing prices of the trading days around `day`. They also show the holidays."""
        to = min(day + timedelta(days=45), self._clock().date())
        path = f"{{key}}/days/1/{to}/{day - timedelta(days=15)}"
        candles = self._candles(client, index.key, path)
        return {datetime.fromisoformat(c[0]).date(): float(c[4]) for c in candles}

    def _contracts(
        self, client: httpx.Client, index: Index, day: date, trading_days: list[date]
    ) -> tuple[date, list[dict]]:
        """The expiry traded on `day`, and its contracts if they have not expired yet."""
        today = self._clock().date()
        if self._listed is None or self._listed[0] != today:
            rows = json.loads(gzip.decompress(self._get(client, INSTRUMENTS_URL)))
            names = set(INDEXES)
            options = [
                r
                for r in rows
                if r.get("segment") == "NSE_FO"
                and r.get("underlying_symbol") in names
                and r.get("instrument_type") in ("CE", "PE")
            ]
            self._listed = today, options
        listed: dict[date, list[dict]] = {}
        for row in self._listed[1]:
            if row["underlying_symbol"] == index.id:
                listed.setdefault(market.from_ms(row["expiry"]).date(), []).append(row)
        # The rules give the expired ones, and the contract file has the rest.
        past = [e for e in market.expiries(index, trading_days) if e < min(listed)]
        expiry = market.trading_expiry(index, day, sorted([*past, *listed]))
        return expiry, listed.get(expiry, [])
