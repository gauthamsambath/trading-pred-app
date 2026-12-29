"""Dhan chart calls: past index prices and past option prices."""

import threading
import time
from datetime import date, timedelta

import httpx
import pyarrow as pa

from ..config import CollectorError
from ..indexes import Index
from ..market import from_ms

API_URL = "https://api.dhan.co/v2"
INDIA_VIX = "21"
OPTION_FIELDS = ["open", "high", "low", "close", "iv", "volume", "strike", "oi", "spot"]
INDEX_FIELDS = ["open", "high", "low", "close", "volume"]
ATTEMPTS = 6


class DhanError(CollectorError):
    pass


class DhanAccessError(DhanError):
    """The token or the data subscription is the problem, so retrying cannot help."""


class RateLimiter:
    def __init__(self, per_second: float):
        self._gap = 1 / per_second
        self._next = 0.0
        self._lock = threading.Lock()

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            start = max(now, self._next)
            self._next = start + self._gap
        time.sleep(start - now)


class DhanApi:
    def __init__(
        self,
        client_id: str,
        token: str,
        requests_per_second: float = 4,
        api_url: str = API_URL,
        retry_seconds: float = 1,
    ):
        self._client_id, self._limiter = client_id, RateLimiter(requests_per_second)
        self._retry_seconds = retry_seconds
        self._client = httpx.Client(
            base_url=api_url,
            timeout=60,
            headers={"access-token": token, "client-id": client_id, "Accept": "application/json"},
        )

    def _post(self, path: str, body: dict) -> dict | None:
        """Returns None when Dhan says it has no data for the request."""
        problem = ""
        for attempt in range(ATTEMPTS):
            if attempt:
                time.sleep(min(30, self._retry_seconds * 2 ** (attempt - 1)))
            self._limiter.wait()
            try:
                response = self._client.post(path, json={**body, "dhanClientId": self._client_id})
            except httpx.TransportError as error:
                problem = f"the connection failed ({type(error).__name__})"
                continue
            try:
                reply = response.json()
            except ValueError:
                problem = f"Dhan sent an unreadable answer (HTTP {response.status_code})"
                continue
            if response.is_success:
                return reply
            code = str(reply.get("errorCode", "")) if isinstance(reply, dict) else ""
            text = str(reply.get("errorMessage", "")) if isinstance(reply, dict) else ""
            problem = f"{code} {text}".strip() or f"HTTP {response.status_code}"
            if code == "DH-907":
                return None
            if response.status_code == 429 or response.status_code >= 500 or code == "DH-904":
                continue
            if response.status_code in (401, 403) or code in ("DH-901", "DH-902", "DH-903"):
                raise DhanAccessError(
                    f"Dhan refused access: {problem}. The access token lasts 24 hours, so create "
                    "a new one. If that does not help, check that the Data API plan is active."
                )
            raise DhanError(f"Dhan rejected the request: {problem}")
        raise DhanError(f"Dhan did not answer after {ATTEMPTS} tries: {problem}")

    def options(
        self, index: Index, side: str, offset: int, expiry_code: int, start: date, end: date
    ) -> pa.Table:
        """One-minute prices of the option `offset` strikes from the money, both days included."""
        reply = self._post(
            "/charts/rollingoption",
            {
                "exchangeSegment": "NSE_FNO",
                "interval": "1",
                "securityId": index.dhan_id,
                "instrument": "OPTIDX",
                "expiryFlag": "WEEK" if index.weekly else "MONTH",
                "expiryCode": expiry_code,
                "strike": f"ATM{offset:+d}" if offset else "ATM",
                "drvOptionType": side,
                "requiredData": OPTION_FIELDS,
                "fromDate": start.isoformat(),
                # Dhan may leave out the end date, so ask one day more and trim.
                "toDate": (end + timedelta(days=1)).isoformat(),
            },
        )
        data = (reply or {}).get("data") or {}
        return _table(data.get("ce" if side == "CALL" else "pe"), OPTION_FIELDS, start, end)

    def index(self, security_id: str, start: date, end: date) -> pa.Table:
        reply = self._post(
            "/charts/intraday",
            {
                "securityId": security_id,
                "exchangeSegment": "IDX_I",
                "instrument": "INDEX",
                "interval": "1",
                "oi": False,
                "fromDate": start.isoformat(),
                "toDate": (end + timedelta(days=1)).isoformat(),
            },
        )
        return _table(reply, INDEX_FIELDS, start, end)


def _table(columns: dict | None, fields: list[str], start: date, end: date) -> pa.Table:
    """Dhan sends one list per field. Rows outside the asked days are dropped."""
    schema = pa.schema(
        [("time", pa.timestamp("s", tz="Asia/Kolkata"))] + [(f, pa.float64()) for f in fields]
    )
    stamps = (columns or {}).get("timestamp") or []
    if not stamps:
        return schema.empty_table()
    values = {}
    for name in fields:
        series = columns.get(name) or [None] * len(stamps)
        if len(series) != len(stamps):
            raise DhanError(
                f"Dhan sent {len(series)} values of {name} for {len(stamps)} times, "
                "so this answer was not saved."
            )
        values[name] = pa.array(series, pa.float64(), from_pandas=True)
    keep = [start <= from_ms(int(s) * 1000).date() <= end for s in stamps]
    times = pa.array([int(s) for s in stamps], pa.int64()).cast(schema.field("time").type)
    return pa.table({"time": times, **values}, schema=schema).filter(pa.array(keep))
