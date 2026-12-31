"""Save live ticks safely: small files during the day, one tidy file afterwards."""

import json
import os
import time
from datetime import date, datetime
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from .config import CollectorError
from .files import swap

DEPTH = 5
TICK_SCHEMA = pa.schema(
    [
        ("received_ms", pa.int64()),  # when this computer got the message, UTC epoch ms
        ("feed_ms", pa.int64()),  # when Upstox sent it
        ("trade_ms", pa.int64()),  # when the last trade happened
        ("key", pa.string()),
        ("symbol", pa.string()),
        ("kind", pa.string()),
        ("snapshot", pa.bool_()),  # first picture after connecting, not a fresh update
        ("price", pa.float64()),
        ("quantity", pa.int64()),
        ("previous_close", pa.float64()),
        ("average_price", pa.float64()),
        ("volume", pa.int64()),
        ("open_interest", pa.float64()),
        ("iv", pa.float64()),
        ("total_buy_quantity", pa.float64()),
        ("total_sell_quantity", pa.float64()),
        ("delta", pa.float64()),
        ("gamma", pa.float64()),
        ("theta", pa.float64()),
        ("vega", pa.float64()),
        ("rho", pa.float64()),
    ]
    + [
        (f"{side}_{what}_{level}", pa.float64() if what == "price" else pa.int64())
        for level in range(1, DEPTH + 1)
        for side in ("bid", "ask")
        for what in ("price", "quantity")
    ]
)


def write_parquet(table: pa.Table, path: Path) -> None:
    """Write to a temporary name first, so a crash never leaves a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    pq.write_table(table, temporary, compression="zstd")
    swap(temporary, path)


class LiveStore:
    def __init__(self, root: Path, day: date):
        self.root, self.day = root, day
        self.parts_dir = root / "parts" / day.isoformat()
        self.day_file = root / "ticks" / f"{day}.parquet"
        self.contracts_file = root / "contracts" / f"{day}.parquet"
        self.events_file = root / "events" / f"{day}.jsonl"

    def write_part(self, rows: list[dict]) -> None:
        if rows:
            table = pa.Table.from_pylist(rows, schema=TICK_SCHEMA)
            write_parquet(table, self.parts_dir / f"{time.time_ns()}.parquet")

    def event(self, when: datetime, name: str, **details) -> None:
        self.events_file.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps({"time": when.isoformat(), "event": name, **details}, default=str)
        with self.events_file.open("a", encoding="utf-8") as file:
            file.write(line + "\n")

    def events(self) -> list[dict]:
        if not self.events_file.exists():
            return []
        lines = self.events_file.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line]

    def files(self) -> list[str]:
        """Everything recorded for the day, finished or not."""
        parts = sorted(self.parts_dir.glob("*.parquet")) if self.parts_dir.exists() else []
        return [str(p) for p in ([self.day_file] if self.day_file.exists() else []) + parts]

    def finish(self) -> int:
        """Merge the small files into one file for the day. Returns the number of ticks."""
        files = self.files()
        if not files:
            return 0
        self.day_file.parent.mkdir(parents=True, exist_ok=True)
        merged = self.day_file.with_name(self.day_file.name + ".tmp")
        with duckdb.connect() as db:
            db.execute("SET temp_directory = ?", [str(self.root / "tmp")])
            # Distinct, so an interrupted merge that is repeated cannot double any tick.
            source = "(SELECT DISTINCT * FROM read_parquet(?))"
            (count,) = db.execute(
                f"COPY (FROM {source} ORDER BY key, received_ms, feed_ms) "
                f"TO '{str(merged).replace("'", "''")}' (FORMAT parquet, COMPRESSION zstd)",
                [files],
            ).fetchone()
            (before,) = db.execute(f"SELECT count(*) FROM {source}", [files]).fetchone()
        if count != before:
            raise CollectorError(f"Merging {self.day} lost ticks, so the small files were kept.")
        swap(merged, self.day_file)
        for path in self.parts_dir.glob("*.parquet"):
            path.unlink()
        if self.parts_dir.exists():
            self.parts_dir.rmdir()
        return count


class SingleInstance:
    """Stops two recorders, or two of anything else, from running at once."""

    def __init__(
        self, path: Path, busy: str = "The recorder is already running in another window."
    ):
        self._path, self._busy = path, busy

    def __enter__(self):
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._file = self._path.open("a+")
        try:
            if os.name == "nt":
                import msvcrt

                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self._file.close()
            raise CollectorError(self._busy) from None
        return self

    def __exit__(self, *_):
        self._file.close()
