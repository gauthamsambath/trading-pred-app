"""Free one-minute Nifty 50, Bank Nifty and India VIX history from Upstox, back to January 2022.

This lets the engine work with real index prices before the Dhan option history exists.
No token is needed. Upstox staff confirmed that these candles are open to everyone:
https://community.upstox.com/t/critical-security-bug-v3-historical-intraday-data-not-protected/14072
"""

import logging
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import httpx
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from collector.config import CollectorError
from collector.dhan.history import month_spans
from collector.indexes import INDEXES, VIX_KEY
from collector.market import IST
from collector.storage import write_parquet

log = logging.getLogger("engine")

API_URL = "https://api.upstox.com"
KEYS = {index.id: index.key for index in INDEXES.values()} | {"INDIAVIX": VIX_KEY}
FIRST_MONTH = date(2022, 1, 1)
PAUSE_SECONDS = 0.2  # Upstox allows 500 requests a minute
ATTEMPTS = 4
SCHEMA = pa.schema(
    [("time", pa.timestamp("s", tz="Asia/Kolkata"))]
    + [(name, pa.float64()) for name in ("open", "high", "low", "close")]
)


def _candles(client: httpx.Client, key: str, start: date, end: date) -> list[list]:
    return _ask(client, f"/v3/historical-candle/{quote(key, safe='')}/minutes/1/{end}/{start}")


def _ask(client: httpx.Client, path: str) -> list[list]:
    for attempt in range(ATTEMPTS):
        if attempt:
            time.sleep(2**attempt)
        try:
            response = client.get(path)
        except httpx.TransportError:
            continue
        if response.status_code in (401, 403):
            raise CollectorError(
                "Upstox refused to send index history. It may now need a token: create an "
                "Analytics Token on the Upstox Developer Apps page and put it in secrets.toml."
            )
        if response.status_code == 429 or response.status_code >= 500:
            continue
        if response.status_code != 200:
            raise CollectorError(
                f"Upstox rejected the index history request (HTTP {response.status_code})."
            )
        return (response.json().get("data") or {}).get("candles") or []
    raise CollectorError("Upstox did not answer. Try again later; finished months are kept.")


def _table(candles: list[list], start: date, end: date) -> pa.Table:
    rows = {}
    for candle in candles:
        moment = datetime.fromisoformat(candle[0]).astimezone(IST)
        if start <= moment.date() <= end:
            rows[int(moment.timestamp())] = [float(value) for value in candle[1:5]]
    times = sorted(rows)
    columns = {"time": pa.array(times, pa.int64()).cast(SCHEMA.field("time").type)}
    for place, name in enumerate(("open", "high", "low", "close")):
        columns[name] = pa.array([rows[t][place] for t in times], pa.float64())
    return pa.table(columns, schema=SCHEMA)


def _client(token: str, api_url: str) -> httpx.Client:
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return httpx.Client(base_url=api_url, headers=headers, timeout=30)


def add_today(token: str, history: Path, today: date, api_url: str = API_URL) -> None:
    """Add today's prices, which Upstox keeps apart from its history. Call it after the close.

    The month still counts as fetched only to yesterday, so tomorrow's download replaces these.
    """
    with _client(token, api_url) as client:
        for name, key in KEYS.items():
            path = f"/v3/historical-candle/intraday/{quote(key, safe='')}/minutes/1"
            table = _table(_ask(client, path), today, today)
            if not table.num_rows:
                continue  # a holiday
            file = history / "upstox_index" / name / f"{today:%Y-%m}.parquet"
            asked_to = (today - timedelta(days=1)).isoformat()
            if file.exists():
                earlier = pq.read_table(file)
                asked_to = earlier.schema.metadata[b"asked_to"].decode()
                begin = pa.scalar(table["time"][0].as_py(), SCHEMA.field("time").type)
                earlier = earlier.filter(pc.less(earlier["time"].cast(begin.type), begin))
                table = pa.concat_tables(
                    [earlier.replace_schema_metadata(None).cast(SCHEMA), table]
                )
            write_parquet(table.replace_schema_metadata({"asked_to": asked_to}), file)


def download(
    token: str, history: Path, today: date, api_url: str = API_URL, first: date = FIRST_MONTH
) -> str:
    """Fetch the months that are missing. A month that was still running is fetched again."""
    last = today - timedelta(days=1)
    fetched = 0
    with _client(token, api_url) as client:
        for name, key in KEYS.items():
            for start, end in month_spans(first, last):
                path = history / "upstox_index" / name / f"{start:%Y-%m}.parquet"
                if path.exists():
                    saved_to = pq.read_schema(path).metadata[b"asked_to"].decode()
                    if date.fromisoformat(saved_to) >= end:
                        continue
                table = _table(_candles(client, key, start, end), start, end)
                if not table.num_rows:
                    log.info("Upstox has no %s prices for %s", name, f"{start:%B %Y}")
                    if end < last.replace(day=1):
                        write_parquet(
                            table.replace_schema_metadata({"asked_to": end.isoformat()}), path
                        )
                    continue
                write_parquet(table.replace_schema_metadata({"asked_to": end.isoformat()}), path)
                fetched += 1
                time.sleep(PAUSE_SECONDS)
    return f"Index history is up to date ({fetched} months fetched)."
