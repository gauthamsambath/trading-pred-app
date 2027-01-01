"""Serve the practice market through the same web addresses and live feed as Upstox."""

import asyncio
import gzip
import json
import logging
import math
import os
import re
import secrets
import threading
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import date, datetime, time, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from urllib.parse import parse_qs, unquote, urlsplit

import websockets

from collector import market
from collector.config import MOCK_TOKEN
from collector.indexes import INDEXES, VIX_KEY, Index
from collector.upstox.proto import MarketDataFeedV3_pb2 as pb

from . import past
from .contracts import file_rows
from .feed import MODES, feed_message, status_message
from .hours import OpenNow, RealHours
from .simulator import MOODS, Simulator

log = logging.getLogger("mock-upstox")

HOST = "127.0.0.1"  # this computer only
MAX_CONNECTIONS = 2  # Upstox allows two feed connections for each user
MAX_QUOTES = 500  # instruments in one quote request
STEP_SECONDS = 0.5
PAST = re.compile(r"/v3/historical-candle/([^/]+)/(minutes|days)/1/([\d-]+)/([\d-]+)")
CANDLES = re.compile(r"/v3/historical-candle/intraday/([^/]+)/(minutes|hours|days)/(\d+)")


class Refused(Exception):
    def __init__(self, status: int, message: str):
        self.status, self.message = status, message
        super().__init__(message)


class WebServer(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows, reusing an address would let two practice markets run on one port.
    allow_reuse_address = os.name != "nt"


class Client:
    """One feed connection: what it asked for, and what it has not been sent yet."""

    def __init__(self, socket):
        self.socket = socket
        self.modes: dict[str, str] = {}
        self.changed: set[str] = set()
        self.status_due = False
        self.wake = asyncio.Event()


class MockUpstox:
    def __init__(
        self,
        hours: OpenNow | RealHours,
        *,
        port: int = 0,
        prices: dict[str, float] | None = None,
        seed: int | None = None,
        step_seconds: float = STEP_SECONDS,
        clock: Callable[[], datetime] = market.now,
    ):
        self._hours, self._port, self._step_seconds = hours, port, step_seconds
        self._clock = clock
        # A practice market can be open late, so its options expire at the end of the day.
        expiry_time = time(23, 59, 59) if isinstance(hours, OpenNow) else market.EXPIRING_CLOSE
        self.simulator = Simulator(clock(), prices, seed, expiry_time)
        self.clients: set[Client] = set()
        self._codes: set[str] = set()
        self._statuses = self._current_statuses()
        self._quiet_until: datetime | None = None

    @asynccontextmanager
    async def running(self):
        self._loop = asyncio.get_running_loop()
        async with websockets.serve(
            self._serve_feed, HOST, 0, process_request=self._check_code
        ) as feed:
            self._feed_port = feed.sockets[0].getsockname()[1]
            web = WebServer((HOST, self._port), self._handler())
            threading.Thread(target=web.serve_forever, daemon=True).start()
            self.url = f"http://{HOST}:{web.server_port}"
            mover = asyncio.create_task(self._move_market())
            mover.add_done_callback(_report_crash)
            try:
                yield self
            finally:
                mover.cancel()
                await asyncio.to_thread(web.shutdown)
                web.server_close()

    # The market

    def _session(self) -> market.Session | None:
        return self._hours.session(self._clock().date())

    def _current_statuses(self) -> dict[str, int]:
        now, session = self._clock(), self._session()
        is_open = session is not None and session.start <= now < session.end
        shares_open = is_open and now < session.cash_end
        shares = pb.NORMAL_OPEN if shares_open else pb.NORMAL_CLOSE
        return {
            "NSE_EQ": shares,
            "NSE_INDEX": shares,
            "NSE_FO": pb.NORMAL_OPEN if is_open else pb.NORMAL_CLOSE,
        }

    async def _move_market(self) -> None:
        due = self._loop.time()
        while True:
            due = max(due + self._step_seconds, self._loop.time())
            await asyncio.sleep(due - self._loop.time())
            self._tick()

    def _tick(self) -> None:
        now = self._clock()
        statuses = self._current_statuses()
        if statuses != self._statuses:
            self._statuses = statuses
            for client in self.clients:
                client.status_due = True
                client.wake.set()
        if statuses["NSE_FO"] != pb.NORMAL_OPEN:
            return
        if now.date() != self.simulator.day:
            self.simulator.start_day(now)
        shares_open = statuses["NSE_EQ"] == pb.NORMAL_OPEN
        changed = self.simulator.step(now, self._step_seconds, shares_open)
        for client in self.clients:
            wanted = changed & client.modes.keys()
            if wanted:
                client.changed |= wanted
                client.wake.set()

    # The live feed

    def _check_code(self, connection, request):
        code = parse_qs(urlsplit(request.path).query).get("code", [""])[0]
        if code not in self._codes:
            return connection.respond(403, "This feed address is unknown or was already used.\n")
        self._codes.discard(code)
        if len(self.clients) >= MAX_CONNECTIONS:
            log.warning("Refused a feed connection: Upstox allows only %s.", MAX_CONNECTIONS)
            return connection.respond(403, "Too many feed connections.\n")
        return None

    async def _serve_feed(self, socket) -> None:
        client = Client(socket)
        self.clients.add(client)
        log.info("A program connected to the feed (%s now).", len(self.clients))
        reader = asyncio.create_task(self._read_requests(client))
        reader.add_done_callback(lambda _: client.wake.set())
        try:
            await socket.send(status_message(self._statuses, self._now_ms()))
            while not reader.done():
                await client.wake.wait()
                client.wake.clear()
                if self._quiet_until and self._clock() < self._quiet_until:
                    continue  # what changed meanwhile is sent afterwards
                if client.status_due:
                    client.status_due = False
                    await socket.send(status_message(self._statuses, self._now_ms()))
                keys, client.changed = client.changed, set()
                await self._send(client, pb.live_feed, keys)
        except websockets.ConnectionClosed:
            pass
        finally:
            reader.cancel()
            self.clients.discard(client)
            log.info("A program left the feed (%s now).", len(self.clients))

    async def _read_requests(self, client: Client) -> None:
        async for data in client.socket:
            if not isinstance(data, bytes):
                log.warning("Ignored a request sent as text. Upstox reads only binary ones.")
                continue
            try:
                request = json.loads(data)
                method, body = request["method"], request["data"]
                keys = [str(key) for key in body["instrumentKeys"]]
                mode = body.get("mode", "ltpc")
            except (ValueError, KeyError, TypeError, AttributeError):
                log.warning("Ignored a request that could not be read.")
                continue
            if method == "unsub":
                for key in keys:
                    client.modes.pop(key, None)
                    client.changed.discard(key)
            elif method in ("sub", "change_mode") and mode in MODES:
                if method == "change_mode":
                    keys = [key for key in keys if key in client.modes]
                client.modes |= dict.fromkeys(keys, mode)
                await self._send(client, pb.initial_feed, keys)
            else:
                log.warning("Ignored a request with method %r and mode %r.", method, mode)

    async def _send(self, client: Client, kind: int, keys) -> None:
        quotes = [
            (self.simulator.quotes[key], client.modes[key])
            for key in keys
            if key in self.simulator.quotes and key in client.modes
        ]
        if quotes:
            await client.socket.send(feed_message(kind, quotes, self._now_ms()))

    def _now_ms(self) -> int:
        return int(self._clock().timestamp() * 1000)

    # The web addresses

    def _handler(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length)
                # Answer on the market's own thread, so prices cannot change halfway.
                work = server._respond(self.command, self.path, dict(self.headers), body)
                try:
                    status, kind, data = asyncio.run_coroutine_threadsafe(
                        work, server._loop
                    ).result(10)
                except Exception:
                    log.exception("A request failed")
                    status, kind, data = 500, "text/plain", b"The practice server failed."
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = _answer

            def log_message(self, *_):
                pass

        return Handler

    async def _respond(self, method: str, target: str, headers: dict, body: bytes):
        url = urlsplit(target)
        if url.path == "/" and method == "GET":
            page = resources.files(__package__).joinpath("page.html").read_bytes()
            return 200, "text/html; charset=utf-8", page
        try:
            reply = self._route(method, url.path, parse_qs(url.query), headers, body)
        except Refused as error:
            reply = {
                "status": "error",
                "errors": [{"errorCode": f"MOCK{error.status}", "message": error.message}],
            }
            return error.status, "application/json", json.dumps(reply).encode()
        if isinstance(reply, bytes):
            return 200, "application/gzip", reply
        return 200, "application/json", json.dumps(reply).encode()

    def _route(self, method: str, path: str, query: dict, headers: dict, body: bytes):
        # Controls that real Upstox does not have.
        if path == "/mock/status" and method == "GET":
            return self.summary()
        if path == "/mock/control" and method == "POST":
            return self._control(body)
        if method != "GET":
            raise Refused(405, "The practice server only gives out prices. It takes no orders.")
        if path == "/NSE.json.gz":
            self._refresh_day()
            contracts = [q.contract for q in self.simulator.quotes.values()]
            return gzip.compress(json.dumps(file_rows(contracts)).encode())

        sent = {name.lower(): value for name, value in headers.items()}.get("authorization")
        if sent != f"Bearer {MOCK_TOKEN}":
            raise Refused(401, "Invalid token used to access API")
        if path.startswith("/v2/market/timings/"):
            return {"status": "success", "data": self._timings(path.rsplit("/", 1)[1])}
        if path == "/v3/feed/market-data-feed/authorize":
            code = secrets.token_urlsafe(16)
            self._codes.add(code)
            address = f"ws://{HOST}:{self._feed_port}/market-data-feeder/v3?code={code}"
            return {"status": "success", "data": {"authorized_redirect_uri": address}}
        if path == "/v3/market-quote/ltp":
            return {"status": "success", "data": self._last_prices(query)}
        if found := CANDLES.fullmatch(path):
            key, unit, interval = found.groups()
            return {
                "status": "success",
                "data": {"candles": self._candles(unquote(key), unit, int(interval))},
            }
        if found := PAST.fullmatch(path):
            key, unit, last, first = found.groups()
            return {
                "status": "success",
                "data": {"candles": self._past(unquote(key), unit, first, last)},
            }
        raise Refused(404, f"The practice server does not have {path}")

    def _refresh_day(self) -> None:
        """A contract file asked for before the market opens must already be the new day's."""
        now = self._clock()
        if now.date() != self.simulator.day and self._session():
            self.simulator.start_day(now)

    def _timings(self, text: str) -> list[dict]:
        try:
            day = date.fromisoformat(text)
        except ValueError:
            raise Refused(400, "The date must look like 2026-12-28") from None
        session = self._hours.session(day)
        if session is None:
            return []
        return [
            {
                "exchange": exchange,
                "start_time": int(session.start.timestamp() * 1000),
                "end_time": int(end.timestamp() * 1000),
            }
            for exchange, end in (("NSE", session.cash_end), ("NFO", session.end))
        ]

    def _last_prices(self, query: dict) -> dict:
        keys = query.get("instrument_key", [""])[0].split(",")
        if len(keys) > MAX_QUOTES:
            raise Refused(400, f"At most {MAX_QUOTES} instruments in one request")
        result = {}
        for key in keys:
            quote = self.simulator.quotes.get(key)
            if quote:
                name = f"{key.split('|')[0]}:{quote.contract.symbol.replace(' ', '')}"
                result[name] = {
                    "last_price": quote.price,
                    "instrument_token": key,
                    "ltq": quote.quantity,
                    "volume": quote.volume,
                    "cp": quote.previous_close,
                }
        if not result:
            raise Refused(400, "Invalid instrument key")
        return result

    def _candles(self, key: str, unit: str, interval: int) -> list[list]:
        """Today's candles, newest first, including the one still running."""
        quote = self.simulator.quotes.get(key)
        if quote is None:
            raise Refused(400, "Invalid instrument key")
        limit, minutes = {"minutes": (300, 1), "hours": (5, 60), "days": (1, 1440)}[unit]
        if not 1 <= interval <= limit:
            raise Refused(400, f"The interval for {unit} must be 1 to {limit}")
        bars = quote.bars()
        session = self._session()
        if not bars or session is None:
            return []
        first = session.start.replace(second=0, microsecond=0)
        if unit == "days":
            first = market.at(session.day, 0, 0)
        first_ms, width = int(first.timestamp() * 1000), interval * minutes * 60_000
        groups: dict[int, list] = {}
        for bar in bars:
            start = first_ms + (bar.start_ms - first_ms) // width * width
            if start not in groups:
                groups[start] = [bar.open, bar.high, bar.low, bar.close, bar.volume]
                continue
            group = groups[start]
            group[1], group[2] = max(group[1], bar.high), min(group[2], bar.low)
            group[3] = bar.close
            group[4] += bar.volume
        return [
            [market.from_ms(start).isoformat(), *groups[start], quote.open_interest]
            for start in sorted(groups, reverse=True)
        ]

    def _past(self, key: str, unit: str, first: str, last: str) -> list[list]:
        """Candles of earlier days, newest first. Only one-minute and one-day ones."""
        quote = self.simulator.quotes.get(key)
        if quote is None:
            raise Refused(400, "Invalid instrument key")
        try:
            start, end = date.fromisoformat(first), date.fromisoformat(last)
        except ValueError:
            raise Refused(400, "Dates must look like 2026-12-28") from None
        if not timedelta(0) <= end - start <= timedelta(days=31 if unit == "minutes" else 3660):
            raise Refused(400, "Invalid date range")
        contract, close = quote.contract, quote.previous_close
        today = self.simulator.day
        return past.candles(
            key,
            contract.kind,
            contract.lot,
            close,
            today,
            start,
            end,
            unit == "days",
            quote.earlier_interest,
        )

    # Practice controls

    def summary(self) -> dict:
        def option(index: Index, side: str) -> dict:
            quote = self.simulator.in_the_money(index, side)
            return {
                "symbol": quote.contract.symbol,
                "price": quote.price,
                "bid": quote.bids[0][0] if quote.bids else None,
                "ask": quote.asks[0][0] if quote.asks else None,
            }

        def prices(index: Index) -> dict:
            quote = self.simulator.quotes[index.key]
            return {
                "name": index.name,
                "price": quote.price,
                "previous_close": quote.previous_close,
                "call": option(index, "CE"),
                "put": option(index, "PE"),
            }

        return {
            "open": self._statuses["NSE_FO"] == pb.NORMAL_OPEN,
            "mood": self.simulator.mood,
            "moods": list(MOODS),
            "vix": self.simulator.quotes[VIX_KEY].price,
            "indexes": {name: prices(index) for name, index in INDEXES.items()},
            "connections": len(self.clients),
        }

    def _control(self, body: bytes) -> dict:
        try:
            request = json.loads(body)
            mood = request.get("mood")
            jump = float(request.get("jump_percent", 0))
            quiet = float(request.get("quiet_seconds", 0))
        except (ValueError, TypeError, AttributeError):
            raise Refused(400, "This control request could not be read") from None
        if mood is not None and mood not in MOODS:
            raise Refused(400, f"The mood must be one of: {', '.join(MOODS)}")
        if not (math.isfinite(jump) and abs(jump) <= 5):
            raise Refused(400, "jump_percent must be between -5 and 5")
        if not 0 <= quiet <= 600:
            raise Refused(400, "quiet_seconds must be between 0 and 600")
        if mood:
            self.simulator.mood = mood
        if jump:
            self.simulator.jump(jump)
        if quiet:
            self._quiet_until = self._clock() + timedelta(seconds=quiet)
        if request.get("drop_connections"):
            for client in self.clients:
                client.socket.transport.abort()
        log.info("Control: %s", ", ".join(f"{name} {value}" for name, value in request.items()))
        return self.summary()


def _report_crash(task: asyncio.Task) -> None:
    if not task.cancelled() and task.exception():
        log.error("The practice market stopped moving.", exc_info=task.exception())
