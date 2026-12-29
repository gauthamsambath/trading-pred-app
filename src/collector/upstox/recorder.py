"""Record the Upstox live feed for one trading day."""

import asyncio
import json
import logging
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta

import httpx
import websockets
from google.protobuf.message import DecodeError

from .. import market
from ..config import Config
from ..indexes import BANKNIFTY
from ..storage import DEPTH, LiveStore
from .api import UpstoxApi, UpstoxAuthError
from .instruments import Instrument, Universe
from .proto import MarketDataFeedV3_pb2 as pb

log = logging.getLogger("collector")

INDEX_KEY = BANKNIFTY.key  # for the signal screen, until it can switch index
MAX_BACKOFF = 30
KEYS_PER_REQUEST = 100
SAVE_AFTER_CLOSE = timedelta(minutes=1)


def subscribe_message(keys: list[str]) -> bytes:
    """Upstox wants JSON sent as a binary message, not as text."""
    request = {
        "guid": uuid.uuid4().hex,
        "method": "sub",
        "data": {"mode": "full", "instrumentKeys": keys},
    }
    return json.dumps(request).encode()


def tick_rows(message: pb.FeedResponse, received_ms: int, known: dict[str, Instrument]):
    """Turn one feed message into table rows."""
    for key, feed in message.feeds.items():
        instrument = known.get(key)
        kind = feed.WhichOneof("FeedUnion")
        if instrument is None or kind is None:
            continue
        market_feed = None
        if kind == "fullFeed":
            union = feed.fullFeed.WhichOneof("FullFeedUnion")
            if union is None:
                continue
            body = getattr(feed.fullFeed, union)
            market_feed = body if union == "marketFF" else None
            last = body.ltpc
        else:
            last = feed.ltpc if kind == "ltpc" else feed.firstLevelWithGreeks.ltpc
        row = {
            "received_ms": received_ms,
            "feed_ms": message.currentTs,
            "trade_ms": last.ltt or None,
            "key": key,
            "symbol": instrument.symbol,
            "kind": instrument.kind,
            "snapshot": message.type == pb.initial_feed,
            "price": last.ltp or None,
            "quantity": last.ltq,
            "previous_close": last.cp or None,
        }
        if market_feed is not None:
            row |= {
                "average_price": market_feed.atp or None,
                "volume": market_feed.vtt,
                "total_buy_quantity": market_feed.tbq,
                "total_sell_quantity": market_feed.tsq,
            }
            if instrument.kind in ("CE", "PE", "FUT"):
                row["open_interest"] = market_feed.oi
            if instrument.kind in ("CE", "PE"):
                row["iv"] = market_feed.iv or None
                if market_feed.HasField("optionGreeks"):
                    for name in ("delta", "gamma", "theta", "vega", "rho"):
                        row[name] = getattr(market_feed.optionGreeks, name)
            for level, quote in enumerate(market_feed.marketLevel.bidAskQuote[:DEPTH], 1):
                # A price of zero means nobody is quoting at that level.
                row[f"bid_price_{level}"] = quote.bidP or None
                row[f"bid_quantity_{level}"] = quote.bidQ
                row[f"ask_price_{level}"] = quote.askP or None
                row[f"ask_quantity_{level}"] = quote.askQ
        yield row


class Recorder:
    def __init__(
        self,
        api: UpstoxApi,
        config: Config,
        universes: list[Universe],
        store: LiveStore,
        session: market.Session,
        clock: Callable[[], datetime] = market.now,
    ):
        self._api, self._config = api, config.recorder
        self._universes = {u.index.key: u for u in universes}
        self._store, self._session, self._clock = store, session, clock
        self._stop_at = session.end + SAVE_AFTER_CLOSE
        self._known = {i.key: i for u in universes for i in u.base}
        self._rows: list[dict] = []
        self._write_lock = asyncio.Lock()
        self.ticks = 0

    async def run(self) -> None:
        """Record until the market closes, reconnecting whenever the feed drops."""
        saver = asyncio.create_task(self._save_regularly())
        try:
            await self._stay_connected()
        finally:
            saver.cancel()
            await asyncio.gather(saver, return_exceptions=True)
            await self._save()

    async def _stay_connected(self) -> None:
        failures, ever_connected = 0, False
        while self._clock() < self._stop_at:
            ticks_before = self.ticks
            try:
                url = await self._api.feed_url()
                async with websockets.connect(
                    url, max_size=None, open_timeout=20, close_timeout=2
                ) as socket:
                    ever_connected = True
                    self._event("connected")
                    await self._listen(socket)
                    return
            except UpstoxAuthError as error:
                if not ever_connected:
                    raise
                reason = str(error)
            except TimeoutError:
                reason = "no data arrived"
            except (
                OSError,
                httpx.HTTPError,
                websockets.WebSocketException,
                KeyError,
                ValueError,
            ) as error:
                # Only the type: the text can contain the one-time feed address.
                reason = type(error).__name__
            failures = 1 if self.ticks > ticks_before else failures + 1
            wait = min(MAX_BACKOFF, 2 ** (failures - 1))
            self._event("disconnected", reason=reason, retry_seconds=wait)
            await asyncio.sleep(wait)

    async def _listen(self, socket) -> None:
        subscribed: set[str] = set()
        # After a reconnect this also asks again for every option chosen earlier.
        await self._subscribe(socket, list(self._known.values()), subscribed)
        while (now := self._clock()) < self._stop_at:
            remaining = (self._stop_at - now).total_seconds()
            in_market = self._session.start <= now < self._session.end
            quiet_limit = self._config.stale_seconds if in_market else 120
            try:
                async with asyncio.timeout(min(quiet_limit, remaining)):
                    data = await socket.recv()
            except TimeoutError:
                if remaining <= quiet_limit:
                    return
                # Nothing is expected before the market opens.
                if in_market and self._clock() >= self._session.start + timedelta(
                    seconds=quiet_limit
                ):
                    raise
                continue
            try:
                message = pb.FeedResponse.FromString(data)
            except (DecodeError, TypeError):
                self._event("unreadable message", size=len(data))
                continue
            if message.type == pb.market_info:
                self._note_market_status(message)
                continue
            received_ms = int(self._clock().timestamp() * 1000)
            rows = list(tick_rows(message, received_ms, self._known))
            self._rows += rows
            self.ticks += len(rows)
            for row in rows:
                universe = self._universes.get(row["key"])
                if universe and row["price"]:
                    options = universe.options_around(row["price"])
                    await self._subscribe(socket, options, subscribed)

    async def _subscribe(self, socket, instruments: list[Instrument], subscribed: set[str]):
        """Ask for anything new. Contracts are only added, so a recorded strike never stops."""
        new = [i for i in instruments if i.key not in subscribed]
        for start in range(0, len(new), KEYS_PER_REQUEST):
            batch = new[start : start + KEYS_PER_REQUEST]
            self._known |= {i.key: i for i in batch}
            await socket.send(subscribe_message([i.key for i in batch]))
            subscribed |= {i.key for i in batch}
        if new:
            self._event("subscribed", added=len(new), total=len(subscribed))

    def _note_market_status(self, message: pb.FeedResponse) -> None:
        status = {
            segment: pb.MarketStatus.Name(value)
            for segment, value in message.marketInfo.segmentStatus.items()
            if segment in ("NSE_FO", "NSE_INDEX", "NSE_EQ")
        }
        self._event("market status", **status)

    async def _save_regularly(self) -> None:
        while True:
            await asyncio.sleep(self._config.flush_seconds)
            try:
                await self._save()
            except OSError as error:
                # Keep the ticks in memory and try again at the next save.
                self._event("save failed", reason=str(error))

    async def _save(self) -> None:
        async with self._write_lock:
            rows, self._rows = self._rows, []
            writing = asyncio.create_task(asyncio.to_thread(self._store.write_part, rows))
            try:
                await asyncio.shield(writing)
            except asyncio.CancelledError:
                await writing  # let the file finish, or its ticks would be lost
                raise
            except OSError:
                self._rows = rows + self._rows
                raise

    def _event(self, name: str, **details) -> None:
        self._store.event(self._clock(), name, **details)
        text = ", ".join(f"{key} {value}" for key, value in details.items())
        log.info("%s%s", name.capitalize(), f": {text}" if text else "")
