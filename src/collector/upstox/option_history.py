"""Save real one-minute option prices from Upstox before the contracts expire.

Upstox gives these without a token for every contract in its daily contract file, back to the day
the strike was listed. An expired contract leaves that file, so this has to run regularly: at
least once in the last days of each contract, and best every evening.

The files have the columns of `data/history/contracts`, which come from Dhan. Upstox sends no
implied volatility, and `expiry_code` has no meaning here, so both are empty.
"""

import logging
import time
from collections import deque
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import duckdb
import httpx
import pyarrow as pa
import pyarrow.parquet as pq

from ..config import CollectorError
from ..indexes import INDEXES, Index
from ..market import IST, at, from_ms
from ..storage import write_parquet
from .api import API_URL

log = logging.getLogger("collector")

EXPIRIES_AHEAD = 2  # the two nearest expiries are always kept up to date
DAYS_AHEAD = 16  # and any other that expires this soon, in case the job is not run every day
DAYS_BACK = 40  # before its expiry; covers the whole month in which a monthly option is nearest
ROOM = 0.03  # strikes this far outside the index's range
DAY_IS_COMPLETE = (15, 50)
ATTEMPTS = 6
# Upstox allows 50 requests a second, 500 a minute and 2,000 in half an hour. Stay below, because
# the live screen and the training use the same allowance.
LIMITS = ((60, 400), (1800, 1700))

SCHEMA = pa.schema(
    [
        ("time", pa.timestamp("s", tz="Asia/Kolkata")),
        ("expiry", pa.date32()),
        ("side", pa.string()),
        ("strike", pa.float64()),
        ("open", pa.float64()),
        ("high", pa.float64()),
        ("low", pa.float64()),
        ("close", pa.float64()),
        ("volume", pa.float64()),
        ("oi", pa.float64()),
        ("iv", pa.float64()),
        ("spot", pa.float64()),
        ("expiry_code", pa.int32()),
    ]
)


class Pace:
    """Waits when a request would go over one of the limits."""

    def __init__(self, limits=LIMITS):
        self._limits = limits
        self._sent: deque[float] = deque()

    def wait(self) -> None:
        now = time.monotonic()
        for seconds, most in self._limits:
            if len(self._sent) >= most and (pause := self._sent[-most] + seconds - now) > 0:
                if pause > 5:
                    log.info("Waiting %.0f seconds, because Upstox limits requests", pause)
                time.sleep(pause)
                now = time.monotonic()
        self._sent.append(now)
        while self._sent[0] < now - self._limits[-1][0]:
            self._sent.popleft()


class OptionHistory:
    def __init__(
        self,
        history: Path,
        now: datetime,
        api_url: str = API_URL,
        pace: Pace | None = None,
        retry_seconds: float = 2,
    ):
        self._root, self._pace = history / "upstox_contracts", pace or Pace()
        self._retry_seconds = retry_seconds
        self._today = now.date()
        self._today_is_complete = now >= at(self._today, *DAY_IS_COMPLETE)
        self._client = httpx.Client(
            base_url=api_url, timeout=30, headers={"Accept": "application/json"}
        )

    def file(self, index: Index, expiry: date) -> Path:
        return self._root / index.id / f"{expiry}.parquet"

    def save(self, instruments: list[dict]) -> str:
        """`instruments` is Upstox's contract file for today."""
        lines = ["Real option prices from Upstox:"]
        with self._client:
            for index in INDEXES.values():
                lines.append(self._save_index(index, instruments))
        return "\n".join(lines)

    def _save_index(self, index: Index, instruments: list[dict]) -> str:
        first = self._today - timedelta(days=DAYS_BACK)
        spot = {row[0]: row for row in self._candles(index.key, first)}
        if not spot:
            raise CollectorError(f"Upstox sent no {index.name} prices, so nothing was saved.")
        contracts: dict[date, list[dict]] = {}
        for row in instruments:
            if row.get("segment") == "NSE_FO" and row.get("underlying_symbol") == index.id:
                if row["instrument_type"] in ("CE", "PE"):
                    contracts.setdefault(from_ms(row["expiry"]).date(), []).append(row)
        soon = self._today + timedelta(days=DAYS_AHEAD)
        added, files = 0, 0
        for place, expiry in enumerate(sorted(e for e in contracts if e >= self._today)):
            if place < EXPIRIES_AHEAD or expiry <= soon:
                added += self._save_expiry(index, expiry, contracts[expiry], spot)
                files += 1
        return f"  {index.name}: {added:,} new prices, {files} expiries up to date."

    def _save_expiry(
        self, index: Index, expiry: date, contracts: list[dict], spot: dict[datetime, list]
    ) -> int:
        path = self.file(index, expiry)
        first = expiry - timedelta(days=DAYS_BACK)
        days = sorted({moment.date() for moment in spot if moment.date() >= first})
        if not days:
            return 0
        in_reach = [row for moment, row in spot.items() if moment.date() >= first]
        low = min(row[3] for row in in_reach) * (1 - ROOM)
        high = max(row[2] for row in in_reach) * (1 + ROOM)
        saved = self._saved_to(path)
        rows, failed = [], 0
        for contract in contracts:
            strike, side = float(contract["strike_price"]), contract["instrument_type"]
            if not low <= strike <= high or strike % index.step:
                continue
            missing = [d for d in days if d > saved.get((side, strike), date.min)]
            if not missing:
                continue
            try:
                candles = self._candles(contract["instrument_key"], missing[0])
            except CollectorError as error:
                failed += 1
                if failed == 5:
                    raise
                log.warning("%s skipped for now: %s", contract["trading_symbol"], error)
                continue
            for moment, *prices, volume, interest in candles:
                known = spot.get(moment)
                rows.append(
                    (moment, expiry, side, strike, *prices, volume, interest, None)
                    + (known[4] if known else None, None)
                )
        if rows:
            columns = zip(*rows, strict=True)
            arrays = [pa.array(c, f.type) for c, f in zip(columns, SCHEMA, strict=True)]
            self._merge(path, pa.table(arrays, schema=SCHEMA))
        log.info("%s options expiring %s: %s new prices", index.name, expiry, f"{len(rows):,}")
        return len(rows)

    @staticmethod
    def _saved_to(path: Path) -> dict[tuple[str, float], date]:
        """The last saved day of each contract."""
        if not path.exists():
            return {}
        with duckdb.connect() as db:
            db.execute("SET TimeZone = 'Asia/Kolkata'")
            rows = db.execute(
                "SELECT side, strike, max(time)::DATE FROM read_parquet(?) GROUP BY ALL",
                [str(path)],
            ).fetchall()
        return {(side, strike): day for side, strike, day in rows}

    @staticmethod
    def _merge(path: Path, new: pa.Table) -> None:
        tables = [pq.read_table(path, schema=SCHEMA), new] if path.exists() else [new]
        table = pa.concat_tables(tables)
        order = [("side", "ascending"), ("strike", "ascending"), ("time", "ascending")]
        write_parquet(table.sort_by(order), path)

    def _candles(self, key: str, first: date) -> list[list]:
        """One-minute candles from `first` to the last complete day, oldest first."""
        path = f"/v3/historical-candle/{quote(key, safe='')}/minutes/1"
        found = []
        end = self._today - timedelta(days=1)
        while end >= first:
            start = max(first, end - timedelta(days=27))  # Upstox sends a month at most
            found += self._get(f"{path}/{end}/{start}")
            end = start - timedelta(days=1)
        if self._today_is_complete:
            found += self._get(f"/v3/historical-candle/intraday/{quote(key, safe='')}/minutes/1")
        rows = {}
        for stamp, *values in found:
            moment = datetime.fromisoformat(stamp).astimezone(IST)
            # Today's prices are complete only in the evening.
            if first <= moment.date() < self._today or (
                moment.date() == self._today and self._today_is_complete
            ):
                rows[moment] = [moment, *(float(value) for value in values[:6])]
        return [rows[moment] for moment in sorted(rows)]

    def _get(self, path: str) -> list[list]:
        for attempt in range(ATTEMPTS):
            if attempt:
                time.sleep(min(60, self._retry_seconds * 2**attempt))
            self._pace.wait()
            try:
                response = self._client.get(path)
            except httpx.TransportError:
                continue
            if response.status_code == 429 or response.status_code >= 500:
                continue
            if response.status_code != 200:
                raise CollectorError(
                    f"Upstox refused to send option prices (HTTP {response.status_code})."
                )
            return (response.json().get("data") or {}).get("candles") or []
        raise CollectorError("Upstox did not answer. Run this again later; saved prices are kept.")
