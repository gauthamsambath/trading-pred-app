"""A day that our own recorder saved, played back tick by tick with the real quotes."""

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from pathlib import Path

import duckdb
import numpy as np
import pyarrow.parquet as pq

from collector import market
from collector.indexes import INDEXES, VIX_KEY
from collector.storage import DEPTH, LiveStore
from collector.upstox.instruments import Instrument
from engine.sources import MIN_SPOT_MINUTES

from .minutes import KINDS

COLUMNS = ["key", "price", "previous_close"] + [
    f"{side}_{what}_{level}"
    for level in range(1, DEPTH + 1)
    for side in ("bid", "ask")
    for what in ("price", "quantity")
]


def load(live: Path, day: date) -> "RecordedDay | None":
    """None if the day was not recorded, or if too much of it is missing."""
    store = LiveStore(live, day)
    if not store.files() or not store.contracts_file.exists():
        return None
    found = RecordedDay(store)
    return found if found.complete else None


class RecordedDay:
    def __init__(self, store: LiveStore):
        self.day, self.session = store.day, market.session_for(store.day)
        rows = pq.read_table(store.contracts_file).to_pylist()
        self.options: dict[str, list[Instrument]] = {}
        for name, index in INDEXES.items():
            chain = [r for r in rows if r["underlying"] == name and r["kind"] in ("CE", "PE")]
            if chain:
                dates = sorted({r["expiry"] for r in chain})
                expiry = market.trading_expiry(index, self.day, dates)
                self.options[name] = [Instrument(**r) for r in chain if r["expiry"] == expiry]
        indexes = [index.key for index in INDEXES.values()]
        keys = [*indexes, VIX_KEY, *(o.key for chain in self.options.values() for o in chain)]
        self._db = duckdb.connect()
        # One row a second is enough for an option. Every index price counts for highs and lows.
        self._db.execute(
            f"""CREATE TABLE ticks AS
            SELECT received_ms AS ms, list_contains(?, key) AS is_index, {", ".join(COLUMNS)}
            FROM read_parquet(?) WHERE price > 0 AND list_contains(?, key)
            QUALIFY is_index OR row_number() OVER (
                PARTITION BY key, received_ms // 1000 ORDER BY received_ms DESC, feed_ms DESC) = 1
            ORDER BY ms""",
            [indexes, store.files(), keys],
        )
        minutes = self._db.execute(
            """SELECT key, count(DISTINCT ms // 60000) FROM ticks
            WHERE is_index AND ms BETWEEN ? AND ? GROUP BY key""",
            [self._ms(self.session.start), self._ms(self.session.end)],
        ).fetchall()
        self.complete = len(self.options) == len(indexes) and (
            sum(count >= MIN_SPOT_MINUTES for _, count in minutes) == len(indexes)
        )

    @staticmethod
    def _ms(moment: datetime) -> int:
        return int(moment.timestamp() * 1000)

    def kind(self, _: str) -> str:
        return "recorded"

    def about(self, _: str) -> str:
        return "Real prices and quotes, as your recorder saved them that day."

    def bids(self, index: str, side: int, strike: float, seconds: Sequence[int]) -> list:
        """What a seller of this option would get at each of these seconds after 9:15."""
        kind = KINDS[side]
        key = next(o.key for o in self.options[index] if (o.kind, o.strike) == (kind, strike))
        found = self._db.execute(
            "SELECT ms, bid_price_1 FROM ticks WHERE key = ? ORDER BY ms", [key]
        ).fetchnumpy()
        prices = np.ma.filled(found["bid_price_1"].astype(float), np.nan)
        start = self._ms(self.session.start)
        places = np.searchsorted(found["ms"], [start + 1000 * s for s in seconds], "right") - 1
        return [float(prices[p]) if p >= 0 and prices[p] > 0 else None for p in places]

    def rows(self, before: datetime | None, now: datetime) -> list[dict]:
        """Everything that arrived after `before`, up to `now`, like rows from the live feed."""
        if before is None:
            # Option prices seen before the open. The index opens with its first price after it.
            start, extra = now - timedelta(hours=1), "AND NOT is_index"
        else:
            start, extra = before, ""
        found = self._db.execute(
            f"""SELECT {", ".join(COLUMNS)} FROM ticks WHERE ms > ? AND ms <= ? {extra}
            QUALIFY is_index OR row_number() OVER (PARTITION BY key ORDER BY ms DESC) = 1
            ORDER BY ms""",
            [self._ms(start), self._ms(now)],
        ).fetchall()
        return [dict(zip(COLUMNS, row, strict=True)) for row in found]
