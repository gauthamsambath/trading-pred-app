"""Check a recorded day for gaps."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta

import duckdb

from .indexes import INDEXES
from .market import Session, from_ms
from .storage import LiveStore

MAX_SILENCE = timedelta(seconds=10)


@dataclass
class DayReport:
    session: Session
    ticks: int = 0
    options: int = 0
    options_with_quotes: int = 0
    first: datetime | None = None
    last: datetime | None = None
    gaps: list[tuple[str, datetime, datetime]] = field(default_factory=list)
    disconnects: int = 0

    @property
    def complete(self) -> bool:
        return self.ticks > 0 and not self.gaps

    def text(self) -> str:
        day = f"{self.session.day:%A %d %B %Y}"
        if not self.ticks:
            return f"{day}: nothing was recorded."
        verdict = "complete, no gaps" if self.complete else f"{len(self.gaps)} gap(s) found"
        lines = [
            f"{day}: {verdict}.",
            f"  Recorded {self.ticks:,} updates, "
            f"from {self.first:%H:%M:%S} to {self.last:%H:%M:%S}.",
            f"  {self.options_with_quotes} of {self.options} options had buy and sell quotes.",
            f"  The connection dropped {self.disconnects} time(s).",
        ]
        lines += [
            f"  Gap in {what}: {start:%H:%M:%S} to {end:%H:%M:%S} "
            f"({(end - start).total_seconds():.0f} seconds)"
            for what, start, end in self.gaps
        ]
        return "\n".join(lines)


def find_gaps(
    times: list[datetime], start: datetime, end: datetime, limit: timedelta = MAX_SILENCE
):
    """Stretches between `start` and `end` longer than `limit` with nothing received."""
    points = [start, *(t for t in times if start < t < end), end]
    return [(a, b) for a, b in zip(points, points[1:], strict=False) if b - a > limit]


def check_day(store: LiveStore, session: Session, until: datetime | None = None) -> DayReport:
    """`until` limits the check while a day is still being recorded."""
    report = DayReport(session)
    report.disconnects = sum(e["event"] == "disconnected" for e in store.events())
    files = store.files()
    if not files:
        return report
    end = min(session.end, until) if until else session.end
    cash_end = min(session.cash_end, end)
    with duckdb.connect() as db:
        db.from_parquet(files).create_view("ticks")
        report.ticks, first, last = db.execute(
            "SELECT count(*), min(received_ms), max(received_ms) FROM ticks"
        ).fetchone()
        report.first, report.last = from_ms(first), from_ms(last)
        report.options, report.options_with_quotes = db.execute(
            """
            SELECT count(DISTINCT key),
                   count(DISTINCT key) FILTER (bid_price_1 IS NOT NULL AND ask_price_1 IS NOT NULL)
            FROM ticks WHERE kind IN ('CE', 'PE')
            """
        ).fetchone()

        def arrivals(condition: str) -> list[datetime]:
            query = f"SELECT DISTINCT received_ms FROM ticks WHERE {condition} ORDER BY 1"
            return [from_ms(ms) for (ms,) in db.execute(query).fetchall()]

        # The index follows the shares, so it is only expected while they trade freely.
        streams = []
        for index in INDEXES.values():
            options = f"kind IN ('CE', 'PE') AND starts_with(symbol, '{index.id} ')"
            streams.append((f"the {index.name} index", f"key = '{index.key}'", cash_end))
            streams.append((f"{index.name} options", options, end))
        for name, condition, stream_end in streams:
            for a, b in find_gaps(arrivals(condition), session.start, stream_end):
                report.gaps.append((name, a, b))
    return report
