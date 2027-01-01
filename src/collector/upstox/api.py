"""The few Upstox web calls the recorder needs. All are read-only."""

import gzip
import json
from datetime import date, datetime, timedelta
from urllib.parse import quote

import httpx

from ..config import MOCK_PORT, MOCK_TOKEN, CollectorError, Config
from ..market import IST, Session, from_ms, session_for

API_URL = "https://api.upstox.com"
INSTRUMENTS_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
MOCK_URL = f"http://127.0.0.1:{MOCK_PORT}"


class UpstoxAuthError(CollectorError):
    pass


class UpstoxApi:
    def __init__(self, token: str, api_url: str = API_URL, instruments_url: str = INSTRUMENTS_URL):
        self._instruments_url = instruments_url
        self._api_url = api_url
        self._headers = {"Accept": "application/json"}
        if token:  # prices of past days are open to everyone
            self._headers["Authorization"] = f"Bearer {token}"

    async def _get(self, path: str) -> dict:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.get(self._api_url + path, headers=self._headers)
        if response.status_code in (401, 403):
            raise UpstoxAuthError(
                "Upstox refused the token. Create a new Analytics Token on the Upstox "
                "Developer Apps page and put it in secrets.toml."
            )
        response.raise_for_status()
        return response.json()

    async def feed_url(self) -> str:
        """A one-time address for the live feed. It contains a key, so never log it."""
        body = await self._get("/v3/feed/market-data-feed/authorize")
        data = body["data"]
        return data.get("authorized_redirect_uri") or data["authorizedRedirectUri"]

    async def session(self, day: date) -> Session | None:
        """Trading hours for `day`, or None when the derivatives market is closed."""
        body = await self._get(f"/v2/market/timings/{day.isoformat()}")
        for row in body.get("data") or []:
            if row["exchange"] == "NFO":
                start, end = from_ms(row["start_time"]), from_ms(row["end_time"])
                if start.date() != day:
                    raise ValueError(f"Upstox sent trading hours for {start.date()}, not {day}")
                return session_for(day, start, end)
        return None

    async def candles_today(self, key: str) -> list[tuple]:
        """Today's one-minute prices so far: time, open, high, low, close, volume."""
        return await self._candles(f"intraday/{quote(key, safe='')}/minutes/1")

    async def candles(self, key: str, unit: str, first: date, last: date) -> list[tuple]:
        """The same for past days, by `minutes` or `days`. Upstox sends at most a month of
        minutes at a time."""
        return await self._candles(f"{quote(key, safe='')}/{unit}/1/{last}/{first}")

    async def interest_before(self, key: str, day: date) -> float | None:
        """Open interest at the end of the last trading day before `day`, in units. None if the
        contract did not trade yet."""
        first, last = day - timedelta(days=14), day - timedelta(days=1)
        body = await self._get(f"/v3/historical-candle/{quote(key, safe='')}/days/1/{last}/{first}")
        candles = (body.get("data") or {}).get("candles") or []
        return float(max(candles, key=lambda row: row[0])[6]) if candles else None

    async def _candles(self, path: str) -> list[tuple]:
        path = f"/v3/historical-candle/{path}"
        candles = ((await self._get(path)).get("data") or {}).get("candles") or []
        return [
            (datetime.fromisoformat(row[0]).astimezone(IST), *(float(v) for v in row[1:6]))
            for row in candles
        ]

    async def instruments(self) -> list[dict]:
        """Every NSE contract that trades today. This file is public and needs no token."""
        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.get(self._instruments_url)
        response.raise_for_status()
        return json.loads(gzip.decompress(response.content))


def open_upstox(config: Config) -> UpstoxApi:
    """Real Upstox, or the practice server. The real token is never sent to the practice one."""
    if config.mock:
        return UpstoxApi(MOCK_TOKEN, MOCK_URL, f"{MOCK_URL}/NSE.json.gz")
    return UpstoxApi(config.require_upstox())
