"""Stand-ins for the Upstox and Dhan servers, so tests need no account or network."""

import asyncio
import gzip
import json
import math
import threading
import time
from contextlib import asynccontextmanager, contextmanager
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import websockets

from collector import market
from collector.indexes import BANKNIFTY, INDEXES, NIFTY
from collector.upstox.proto import MarketDataFeedV3_pb2 as pb

TOKEN = "test-token"
SPOT = 63_391.75
NIFTY_SPOT = 25_412.3


@contextmanager
def http_server(handle):
    """`handle(method, path, headers, body)` returns (status, body)."""

    class Handler(BaseHTTPRequestHandler):
        def _answer(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            status, reply = handle(self.command, self.path, self.headers, body)
            data = reply if isinstance(reply, bytes) else json.dumps(reply).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = _answer

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


def contract_rows(today: date) -> list[dict]:
    """A contract file in the layout Upstox documents."""
    rows = [
        {"segment": "NSE_INDEX", "instrument_type": "INDEX", "trading_symbol": "Nifty Bank",
         "instrument_key": "NSE_INDEX|Nifty Bank", "name": "Nifty Bank"},
        {"segment": "NSE_EQ", "instrument_type": "EQ", "trading_symbol": "HDFCBANK",
         "instrument_key": "NSE_EQ|INE040A01034", "lot_size": 1},
        {"segment": "NSE_FO", "instrument_type": "CE", "underlying_symbol": "FINNIFTY",
         "instrument_key": "NSE_FO|1", "trading_symbol": "FINNIFTY 26000 CE",
         "strike_price": 26000, "expiry": 1798655399000, "lot_size": 60},
    ]  # fmt: skip
    token = 100
    # Lot sizes as in Upstox's file on 29 December 2026.
    listed = [(BANKNIFTY, days, 30, range(55_000, 72_001, 100)) for days in (-1, 5, 33, 61)]
    listed += [(NIFTY, days, 65, range(23_500, 27_501, 50)) for days in (-1, 5, 12, 33)]
    for index, days, lot_size, strikes in listed:
        expiry = market.at(today + timedelta(days=days), 23, 59)
        common = {
            "segment": "NSE_FO",
            "underlying_symbol": index.id,
            "expiry": int(expiry.timestamp() * 1000),
            "lot_size": lot_size,
        }
        rows.append(
            common
            | {
                "instrument_type": "FUT",
                "instrument_key": f"NSE_FO|{token}",
                "trading_symbol": f"{index.id} FUT {expiry:%d %b %y}".upper(),
            }
        )
        for strike in strikes:
            for side in ("CE", "PE"):
                token += 1
                rows.append(
                    common
                    | {
                        "instrument_type": side,
                        "strike_price": float(strike),
                        "instrument_key": f"NSE_FO|{token}",
                        "trading_symbol": f"{index.id} {strike} {side} {expiry:%d %b %y}".upper(),
                    }
                )
        token += 1
    return rows


class FakeUpstox:
    def __init__(self, today: date):
        self.today = today
        self.rows = contract_rows(today)
        self.kinds = {r["instrument_key"]: r["instrument_type"] for r in self.rows}
        self.timings: list[dict] | None = None
        self.subscribed: list[set[str]] = []  # one set for each connection
        self.connections = 0
        self.spot = SPOT
        self.drop_after: float | None = None  # seconds until the first connection is cut
        self.silent_after: float | None = None  # seconds until the first connection goes quiet
        self.feed_calls = 0

    def http(self, method, path, headers, body):
        if path == "/NSE.json.gz":
            return 200, gzip.compress(json.dumps(self.rows).encode())
        if headers.get("Authorization") != f"Bearer {TOKEN}":
            return 401, {"status": "error"}
        if path.startswith("/v2/market/timings/"):
            return 200, {"status": "success", "data": self.timings or []}
        if path == "/v3/feed/market-data-feed/authorize":
            self.feed_calls += 1
            return 200, {"status": "success", "data": {"authorized_redirect_uri": self.feed_url}}
        return 404, {}

    def feed(self, key: str) -> pb.Feed:
        feed = pb.Feed(requestMode=pb.full_d5)
        now = int(time.time() * 1000)
        if key.startswith("NSE_INDEX"):
            last = feed.fullFeed.indexFF.ltpc
            spot = NIFTY_SPOT if key == NIFTY.key else self.spot
            last.ltp, last.ltt, last.cp = spot, now, spot - 100
            return feed
        body = feed.fullFeed.marketFF
        body.ltpc.ltp, body.ltpc.ltt, body.ltpc.ltq, body.ltpc.cp = 900.5, now, 30, 880
        body.atp, body.vtt, body.oi, body.tbq, body.tsq = 895.2, 120_000, 45_000, 9_000, 8_000
        if self.kinds.get(key) in ("CE", "PE"):
            body.iv, body.optionGreeks.delta, body.optionGreeks.theta = 0.13, 0.52, -21.5
        for level in range(5):
            body.marketLevel.bidAskQuote.add(
                bidP=900 - level, bidQ=30 * (level + 1), askP=901 + level, askQ=60
            )
        return feed

    async def _serve(self, socket):
        self.connections += 1
        first = self.connections == 1
        keys: set[str] = set()
        self.subscribed.append(keys)
        info = pb.FeedResponse(type=pb.market_info)
        info.marketInfo.segmentStatus["NSE_FO"] = pb.NORMAL_OPEN
        await socket.send(info.SerializeToString())
        opened = asyncio.get_running_loop().time()

        async def listen():
            async for data in socket:
                assert isinstance(data, bytes), "Upstox ignores requests sent as text"
                request = json.loads(data)
                assert request["method"] == "sub" and request["data"]["mode"] == "full"
                new = set(request["data"]["instrumentKeys"])
                keys.update(new)
                await self._send(socket, pb.initial_feed, new)

        listener = asyncio.create_task(listen())
        try:
            while not listener.done():  # it ends when the recorder disconnects
                await asyncio.sleep(0.1)
                age = asyncio.get_running_loop().time() - opened
                if first and self.drop_after and age > self.drop_after:
                    socket.transport.abort()
                    return
                if first and self.silent_after and age > self.silent_after:
                    continue
                await self._send(socket, pb.live_feed, keys)
        except websockets.ConnectionClosed:
            pass
        finally:
            listener.cancel()

    async def _send(self, socket, kind, keys):
        message = pb.FeedResponse(type=kind, currentTs=int(time.time() * 1000))
        for key in keys:
            message.feeds[key].CopyFrom(self.feed(key))
        await socket.send(message.SerializeToString())

    @asynccontextmanager
    async def running(self):
        async with websockets.serve(self._serve, "127.0.0.1", 0) as server:
            self.feed_url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/feed?code=secret"
            with http_server(self.http) as url:
                self.url = url
                yield self


class FakeDhan:
    """History of both indexes with a moving index, priced so that options expire at fair value."""

    def __init__(self, trading_days: list[date], days_per_call: int = 30):
        self.days, self.days_per_call = trading_days, days_per_call
        self.expiries = {i.id: market.expiries(i, trading_days) for i in INDEXES.values()}
        self.calls: list[dict] = []
        self.failures: list[tuple[int, object]] = []  # answers to give before working normally
        self.oldest = trading_days[0]
        self._lock = threading.Lock()

    def spot(self, day: date, minute: int) -> float:
        return 60_000 + 40 * self.days.index(day) + 300 * math.sin(minute / 40)

    def http(self, method, path, headers, body):
        request = json.loads(body)
        with self._lock:
            self.calls.append({"path": path, **request})
            if self.failures:
                return self.failures.pop(0)
        if headers.get("access-token") != TOKEN:
            return 401, {"errorCode": "DH-901", "errorMessage": "Invalid token"}
        start, end = (date.fromisoformat(request[k]) for k in ("fromDate", "toDate"))
        days = [d for d in self.days if start <= d < end]  # the end date is left out
        minutes = range(0, 375, 25)  # a sample of each day keeps the tests fast
        if path == "/charts/intraday":
            points = [(d, m) for d in days for m in minutes]
            prices = [self.spot(d, m) for d, m in points]
            return 200, {
                **{name: prices for name in ("open", "high", "low", "close")},
                "volume": [0] * len(points),
                "timestamp": [self.stamp(d, m) for d, m in points],
            }
        assert path == "/charts/rollingoption"
        if (end - start).days >= self.days_per_call:
            text = "Missing required fields, bad values for parameters etc."
            return 400, {"errorCode": "DH-905", "errorMessage": text}
        days = [d for d in self.days if max(start, self.oldest) <= d <= end]
        index = next(i for i in INDEXES.values() if i.dhan_id == request["securityId"])
        assert request["expiryFlag"] == ("WEEK" if index.weekly else "MONTH")
        call = request["drvOptionType"] == "CALL"
        offset = int(request["strike"].removeprefix("ATM") or 0)
        rows = {name: [] for name in (*request["requiredData"], "timestamp")}
        for day in days:
            expiry = market.expiry_for(day, request["expiryCode"], self.expiries[index.id])
            for minute in minutes:
                spot = self.spot(day, minute)
                strike = (round(spot / index.step) + offset) * index.step
                value = max(0, spot - strike if call else strike - spot)
                left = (expiry - day).days + (1 - minute / 350)
                price = value + 160 * math.sqrt(left)
                for name, item in {
                    "open": price, "high": price + 2, "low": price - 2, "close": price,
                    "iv": 13.0, "volume": 3000, "strike": strike, "oi": 90_000, "spot": spot,
                    "timestamp": self.stamp(day, minute),
                }.items():  # fmt: skip
                    rows[name].append(item)
        return 200, {"data": {"ce": rows if call else None, "pe": None if call else rows}}

    @staticmethod
    def stamp(day: date, minute: int) -> int:
        return int((market.at(day, 9, 15) + timedelta(minutes=minute)).timestamp())


def weekdays(start: date, end: date, holidays=()) -> list[date]:
    days = [start + timedelta(days=n) for n in range((end - start).days + 1)]
    return [d for d in days if d.weekday() < 5 and d not in holidays]


def fake_session(seconds: float) -> market.Session:
    now = datetime.now(market.IST)
    end = now + timedelta(seconds=seconds)
    return market.Session(now.date(), now, end, end)
