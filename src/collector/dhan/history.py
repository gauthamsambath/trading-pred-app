"""Download the option history of an index and rebuild it into fixed contracts.

Dhan lists old options by distance from the money ("ATM+2"), and that strike changes as the
index moves. The download keeps Dhan's layout. `build` then regroups it by real strike and
expiry, which is what a backtest needs.
"""

import calendar
import json
import logging
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import pairwise
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from ..config import CollectorError, HistoryConfig
from ..files import swap
from ..indexes import Index
from ..market import at, expiries, expiry_for
from ..storage import write_parquet
from .api import INDIA_VIX, OPTION_FIELDS, DhanAccessError, DhanApi, DhanError, schema_for

log = logging.getLogger("collector")

# Dhan's documents say up to 30 calendar days a call. In December 2026 it refused more than 2.
LONG_CALL_DAYS = 28
SHORT_CALL_DAYS = 2
CALLS_PER_MONTH = {1: 21, 2: 13, LONG_CALL_DAYS: 2}
SIDES = ("CALL", "PUT")
MAX_FAILURES_IN_A_ROW = 25
# Strikes on each side of the money for the near expiry, most useful first. The first group holds
# every price of the trades that training samples on 99% of days, so all its months come first.
NEAR_GROUPS = (4, 6, 10)
# On expiry day an at-the-money option ends almost at its exercise value. More time value
# than this share of the index means the expiry date is probably wrong.
MAX_EXPIRY_TIME_VALUE = 0.0015


@dataclass(frozen=True)
class Job:
    """One month of one relative strike."""

    code: int
    side: str
    offset: int
    start: date
    end: date
    only_expiry_days: bool = False

    def path(self, root: Path) -> Path:
        strike = f"ATM{self.offset:+d}" if self.offset else "ATM"
        folder = root / f"expiry{self.code}" / self.side / strike
        return folder / f"{self.start:%Y-%m}.parquet"

    def __str__(self) -> str:
        return f"{self.start:%b %Y} {self.side} ATM{self.offset:+d} expiry {self.code}"


def month_spans(first: date, last: date) -> Iterator[tuple[date, date]]:
    start = first
    while start <= last:
        month_end = start.replace(day=calendar.monthrange(start.year, start.month)[1])
        yield start, min(month_end, last)
        start = month_end + timedelta(days=1)


def chunks(start: date, end: date, days: int) -> Iterator[tuple[date, date]]:
    while start <= end:
        stop = min(end, start + timedelta(days=days - 1))
        yield start, stop
        start = stop + timedelta(days=1)


def spans(days: list[date], length: int) -> Iterator[tuple[date, date]]:
    """The fewest calls for `days`, each over at most `length` calendar days."""
    while days:
        inside = [day for day in days if (day - days[0]).days < length]
        yield inside[0], inside[-1]
        days = days[len(inside) :]


def days_in(table: pa.Table) -> set[date]:
    return {moment.date() for moment in table["time"].to_pylist()}


class History:
    def __init__(
        self, api: DhanApi | None, root: Path, index: Index, config: HistoryConfig, today: date
    ):
        self._api, self._root, self._index, self._config = api, root, index, config
        self._options = root / "options" / index.id
        self._contracts = root / "contracts" / index.id
        self._last = today - timedelta(days=1)
        self._first = today - timedelta(days=round(365.25 * config.years) - 2)
        self._probe_file = root / f"probe-{index.id}.json"
        self._trading: set[date] = set()
        self._expiries: set[date] = set()

    # Step 1: a handful of calls that show what the plan really delivers.

    def probe(self) -> str:
        end, start = self._last, self._last - timedelta(days=LONG_CALL_DAYS - 1)
        index = self._api.index(self._index.dhan_id, start, end)
        if not index.num_rows:
            raise DhanError(
                f"Dhan sent no {self._index.name} index prices for the last four weeks."
            )
        expected = days_in(index)
        try:
            table = self._options_of("CALL", 0, 1, start, end)
        except DhanAccessError:
            raise
        except DhanError:
            table = index.slice(0, 0)  # the range may be too long, so try single days
        chunk = LONG_CALL_DAYS
        # A day or two can be missing at the end while Dhan catches up. Half cannot.
        if len(days_in(table)) < len(expected) / 2:
            chunk, table = self._short_calls(sorted(expected)[-6:])
        self._check_values(table)
        wide = self._options_of("PUT", self._config.near_expiry_strikes, 1, *self._recent(table))
        following = self._options_of("CALL", 0, 2, *self._recent(table))
        oldest = self._oldest_available(chunk)
        self._probe_file.parent.mkdir(parents=True, exist_ok=True)
        self._probe_file.write_text(
            json.dumps({"days_per_call": chunk, "oldest": oldest.isoformat()}), encoding="utf-8"
        )
        jobs = len(self._jobs(oldest))
        calls = jobs * CALLS_PER_MONTH[chunk]
        essential = self._essential(oldest)
        first_calls = sum(
            min(5, CALLS_PER_MONTH[chunk]) if job.only_expiry_days else CALLS_PER_MONTH[chunk]
            for job in essential
        )
        minutes = calls / self._config.requests_per_second / 60
        yes = {True: "yes", False: "NO"}
        return "\n".join(
            [
                f"Dhan test download worked for {self._index.name}.",
                f"  Oldest option prices found: about {oldest:%B %Y}",
                f"  Days Dhan sends per request: {chunk}",
                f"  Far strikes available: {yes[wide.num_rows > 0]}",
                f"  Following expiry available: {yes[following.num_rows > 0]}",
                f"  Most useful part, which comes first: about {first_calls:,} requests",
                f"  Full download: about {calls:,} requests, at least {minutes:.0f} minutes",
            ]
        )

    def _short_calls(self, days: list[date]) -> tuple[int, pa.Table]:
        """Find out if a call can cover two days, on the most recent ones."""
        for length in (SHORT_CALL_DAYS, 1):
            for start, end in reversed(list(spans(days, length))):
                try:
                    table = self._options_of("CALL", 0, 1, start, end)
                except DhanAccessError:
                    raise
                except DhanError:
                    if length == 1:
                        raise
                    break  # Dhan refuses two days, so try one
                if table.num_rows and len(days_in(table)) >= length:
                    return length, table
        raise DhanError(
            f"Dhan sent index prices but no {self._index.name} option prices, so the "
            "download would be empty. Do not pay for another month before Dhan "
            "explains this."
        )

    @staticmethod
    def _recent(table: pa.Table) -> tuple[date, date]:
        day = max(days_in(table))
        return day, day

    def _options_of(self, side: str, offset: int, code: int, start: date, end: date) -> pa.Table:
        return self._api.options(self._index, side, offset, code, start, end)

    def _check_values(self, table: pa.Table) -> None:
        for row in table.slice(0, 2000).to_pylist():
            moment = row["time"]
            day = moment.date()
            # Wide enough for evening and weekend special sessions, but not for a UTC mix-up.
            if not at(day, 9, 0) <= moment <= at(day, 20, 0):
                raise DhanError(f"Dhan's times look wrong: a price is stamped {moment}.")
            if row["strike"] and row["spot"] and abs(row["strike"] / row["spot"] - 1) > 0.02:
                raise DhanError(
                    f"Dhan's at-the-money strike {row['strike']:.0f} is far from the index "
                    f"at {row['spot']:.0f}, so this may not be {self._index.name}."
                )

    def _oldest_available(self, chunk: int) -> date:
        """Search by halves for the oldest week with option prices."""
        low, high = self._first, self._last - timedelta(days=30)

        def has_data(start: date) -> bool:
            week = chunks(start, start + timedelta(days=6), chunk)
            try:
                return any(self._options_of("CALL", 0, 1, a, b).num_rows for a, b in week)
            except DhanAccessError:
                raise
            except DhanError:
                return False  # Dhan can reject dates that are too old

        if has_data(low):
            return low
        while (high - low).days > 7:
            middle = low + (high - low) / 2
            if has_data(middle):
                high = middle
            else:
                low = middle
        return high

    # Step 2: the full download. Finished files are skipped, so it can stop and resume.

    def _months(self, first: date) -> list[tuple[date, date]]:
        """Newest first, so the most useful data arrives early if the subscription runs out."""
        return list(reversed(list(month_spans(first, self._last))))

    def _essential(self, first: date) -> list[Job]:
        """What training needs: near strikes, and next week's contract on days that one expires."""
        near = min(NEAR_GROUPS[0], self._config.near_expiry_strikes)
        return [
            Job(code, side, offset, start, end, only_expiry_days=code == 2)
            for start, end in self._months(first)
            for code, width in ((1, near), (2, self._config.next_expiry_strikes))
            for offset in sorted(range(-width, width + 1), key=abs)
            for side in SIDES
        ]

    def _jobs(self, first: date) -> list[Job]:
        """Everything: a group of strikes for all months, before the next group."""
        limit = self._config.near_expiry_strikes
        edges = sorted({min(edge, limit) for edge in NEAR_GROUPS} | {limit})
        groups = [(1, range(low, high)) for low, high in pairwise([0, *(e + 1 for e in edges)])]
        groups.append((2, range(self._config.next_expiry_strikes + 1)))
        return [
            Job(code, side, offset, start, end)
            for code, distances in groups
            for start, end in self._months(first)
            for distance in distances
            for offset in ((-distance, distance) if distance else (0,))
            for side in SIDES
        ]

    def download(self, essential: bool = False) -> str:
        """Everything, or only the part that training needs most."""
        if not self._probe_file.exists():
            raise CollectorError("Run the Dhan test first, so the download knows Dhan's limits.")
        probe = json.loads(self._probe_file.read_text(encoding="utf-8"))
        first, chunk = max(self._first, date.fromisoformat(probe["oldest"])), probe["days_per_call"]
        self._download_index()
        jobs = self._essential(first) if essential else self._jobs(first)
        todo = [job for job in jobs if not self._is_done(job)]
        part = "the most useful part" if essential else "everything"
        log.info("%s, %s: %s months of strikes left", self._index.name, part, f"{len(todo):,}")
        failed: list[Job] = []
        in_a_row = 0
        pool = ThreadPoolExecutor(self._config.workers)
        try:
            running = {pool.submit(self._download_job, job, chunk): job for job in todo}
            for count, future in enumerate(as_completed(running), 1):
                try:
                    future.result()
                    in_a_row = 0
                except DhanAccessError:
                    raise
                except DhanError as error:
                    failed.append(running[future])
                    log.warning("%s failed: %s", running[future], error)
                    in_a_row += 1
                    if in_a_row >= MAX_FAILURES_IN_A_ROW:
                        raise DhanError(
                            f"{in_a_row} requests in a row failed, so the download stopped. "
                            f"Finished months are kept. Last problem: {error}"
                        ) from None
                if count % 50 == 0 or count == len(todo):
                    log.info("%s of %s done", f"{count:,}", f"{len(todo):,}")
        except BaseException:
            self._api.stop()
            raise
        finally:
            pool.shutdown(cancel_futures=True)
        if failed:
            return f"{len(failed)} pieces failed. Run the download again to retry just those."
        if essential:
            return f"{self._index.name}: the most useful part is complete."
        return f"{self._index.name}: the download is complete."

    def _is_done(self, job: Job) -> bool:
        path = job.path(self._options)
        if not path.exists():
            return False
        # A month saved while it was still running must be fetched again once more days exist.
        saved = pq.read_schema(path).metadata
        if b"only_expiry_days" in saved and not job.only_expiry_days:
            return False
        return date.fromisoformat(saved[b"asked_to"].decode()) >= job.end

    def _download_job(self, job: Job, chunk: int) -> None:
        length = (job.end - job.start).days + 1
        month = [job.start + timedelta(days=n) for n in range(length)]
        wanted = [day for day in month if self._wanted(day, job.only_expiry_days)]
        # A month can hold no wanted day at all, such as one that began yesterday, on a holiday.
        tables = [schema_for(OPTION_FIELDS).empty_table()]
        tables += [
            self._api.options(self._index, job.side, job.offset, job.code, start, end, patient=True)
            for start, end in spans(wanted, chunk)
        ]
        self._save(tables, job.path(self._options), job.end, job.only_expiry_days)

    def _wanted(self, day: date, only_expiry_days: bool) -> bool:
        if only_expiry_days:
            return day in self._expiries
        # The index prices of the last days can be late, so only trust them for older days.
        return day in self._trading or (day.weekday() < 5 and day > max(self._trading))

    def _download_index(self) -> None:
        for name, security_id in ((self._index.id, self._index.dhan_id), ("INDIAVIX", INDIA_VIX)):
            for start, end in month_spans(self._first, self._last):
                path = self._root / "index" / name / f"{start:%Y-%m}.parquet"
                if path.exists():
                    saved_to = pq.read_schema(path).metadata[b"asked_to"].decode()
                    if date.fromisoformat(saved_to) >= end:
                        continue
                self._save([self._api.index(security_id, start, end, patient=True)], path, end)
        days = self.trading_days()
        self._trading, self._expiries = set(days), set(expiries(self._index, days))

    @staticmethod
    def _save(tables: list[pa.Table], path: Path, asked_to: date, part: bool = False) -> None:
        about = {"asked_to": asked_to.isoformat()} | ({"only_expiry_days": "yes"} if part else {})
        write_parquet(pa.concat_tables(tables).replace_schema_metadata(about), path)

    # Step 3: regroup into real contracts, then check the result.

    def trading_days(self) -> list[date]:
        pattern = self._root / "index" / self._index.id / "*.parquet"
        with duckdb.connect() as db:
            db.execute("SET TimeZone = 'Asia/Kolkata'")
            query = "SELECT DISTINCT time::DATE FROM read_parquet(?) ORDER BY 1"
            try:
                return [day for (day,) in db.execute(query, [str(pattern)]).fetchall()]
            except duckdb.IOException:
                raise CollectorError("There is no downloaded history yet.") from None

    def build(self) -> str:
        days = self.trading_days()
        dates = expiries(self._index, days)
        out = self._contracts
        out.mkdir(parents=True, exist_ok=True)
        calendar_rows = [
            {"day": day, "code": code, "expiry": expiry_for(day, code, dates)}
            for day in days
            for code in (1, 2)
        ]
        written = 0
        with duckdb.connect() as db:
            db.execute("SET TimeZone = 'Asia/Kolkata'")
            schema = pa.schema(
                [("day", pa.date32()), ("code", pa.int32()), ("expiry", pa.date32())]
            )
            db.register("expiry_days", pa.Table.from_pylist(calendar_rows, schema=schema))
            for expiry in sorted({row["expiry"] for row in calendar_rows}):
                months = {
                    r["day"].strftime("%Y-%m") for r in calendar_rows if r["expiry"] == expiry
                }
                files = [
                    str(path)
                    for month in sorted(months)
                    for path in self._options.glob(f"expiry*/*/*/{month}.parquet")
                ]
                if not files:
                    continue
                target = out / f"{expiry}.parquet"
                temporary = target.with_name(target.name + ".tmp")
                (count,) = db.execute(
                    f"""
                    COPY (
                        WITH prices AS (
                            SELECT *,
                                   CASE WHEN regexp_matches(filename, '[/\\\\]CALL[/\\\\]')
                                        THEN 'CE' ELSE 'PE' END AS side,
                                   regexp_extract(filename, 'expiry(\\d)[/\\\\](CALL|PUT)', 1)::INT
                                       AS code
                            FROM read_parquet(?, filename = true)
                        )
                        SELECT time, expiry, side, strike, open, high, low, close, volume, oi,
                               iv, spot, prices.code AS expiry_code
                        FROM prices JOIN expiry_days
                          ON prices.time::DATE = expiry_days.day AND prices.code = expiry_days.code
                        WHERE expiry = ? AND strike > 0
                        -- The same contract can appear twice when the money moves mid-minute.
                        QUALIFY row_number() OVER (
                            PARTITION BY time, side, strike ORDER BY volume DESC NULLS LAST
                        ) = 1
                        ORDER BY side, strike, time
                    ) TO '{str(temporary).replace("'", "''")}' (FORMAT parquet, COMPRESSION zstd)
                    """,
                    [files, expiry],
                ).fetchone()
                if count:
                    swap(temporary, target)
                    written += count
                else:
                    temporary.unlink()
        # The files of an expiry date that has been corrected since would count days twice.
        for file in out.glob("*.parquet"):
            if file.stem not in {f"{row['expiry']}" for row in calendar_rows}:
                file.unlink()
        return (
            f"{self._index.name}: built {written:,} one-minute prices into fixed contracts.\n"
            f"{self.check()}"
        )

    def check(self) -> str:
        """Look for missing days and expiry dates that do not fit the prices."""
        files = str(self._contracts / "*.parquet")
        days = self.trading_days()
        with duckdb.connect() as db:
            db.execute("SET TimeZone = 'Asia/Kolkata'")
            try:
                db.from_parquet(files).create_view("contracts")
            except duckdb.IOException:
                raise CollectorError("Build the contracts first.") from None
            have = {
                day
                for (day,) in db.execute(
                    "SELECT DISTINCT time::DATE FROM contracts WHERE expiry_code = 1"
                ).fetchall()
            }
            # Time value left in the at-the-money option at the end of each expiry day.
            leftover = db.execute(
                """
                WITH last_minutes AS (
                    SELECT expiry, side, strike, close, spot
                    FROM contracts WHERE time::DATE = expiry
                    QUALIFY row_number() OVER (
                        PARTITION BY expiry, side ORDER BY time DESC, abs(strike - spot)
                    ) = 1
                )
                SELECT expiry, avg((close - greatest(0,
                    CASE side WHEN 'CE' THEN spot - strike ELSE strike - spot END)) / spot)
                FROM last_minutes GROUP BY expiry ORDER BY expiry
                """
            ).fetchall()
        missing = [day for day in days if min(have, default=date.max) <= day and day not in have]
        doubtful = [expiry for expiry, value in leftover if value > MAX_EXPIRY_TIME_VALUE]
        lines = [f"  Trading days covered: {len(have):,}"]
        lines.append(f"  Trading days with no option prices: {len(missing)}{_listed(missing)}")
        lines.append(
            f"  Expiry days checked against prices: {len(leftover)}, "
            f"doubtful: {len(doubtful)}{_listed(doubtful)}"
        )
        return "\n".join(lines)


def _listed(days: list[date], limit: int = 10) -> str:
    if not days:
        return ""
    more = f" and {len(days) - limit} more" if len(days) > limit else ""
    return " (" + ", ".join(day.isoformat() for day in days[:limit]) + more + ")"
