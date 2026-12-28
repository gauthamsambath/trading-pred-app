"""Keep the board up to date from the Upstox feed, reconnecting whenever it drops."""

import asyncio
import logging

import httpx
import websockets
from google.protobuf.message import DecodeError

from collector import market
from collector.upstox.api import UpstoxApi, UpstoxAuthError
from collector.upstox.instruments import Instrument, Universe
from collector.upstox.proto import MarketDataFeedV3_pb2 as pb
from collector.upstox.recorder import (
    INDEX_KEY,
    KEYS_PER_REQUEST,
    MAX_BACKOFF,
    subscribe_message,
    tick_rows,
)

from .board import VIX_KEY, Board

log = logging.getLogger("display")

QUIET_SECONDS = 20


class Feed:
    def __init__(self, api: UpstoxApi, universe: Universe, board: Board):
        self._api, self._universe, self._board = api, universe, board
        self._known = {i.key: i for i in universe.base if i.key in (INDEX_KEY, VIX_KEY)}

    async def run(self) -> None:
        failures = 0
        while market.now() < self._board.session.end:
            try:
                await self._connect()
                failures = 0
            except UpstoxAuthError:
                raise
            except (
                OSError,  # includes TimeoutError
                httpx.HTTPError,
                websockets.WebSocketException,
                KeyError,
                ValueError,
            ) as error:
                # Only the type: the text can contain the one-time feed address.
                log.info("The price feed dropped (%s), reconnecting", type(error).__name__)
            seen = self._board.spot_seen
            recent = seen and (market.now() - seen).total_seconds() < 60
            failures = 1 if recent else failures + 1
            await asyncio.sleep(min(MAX_BACKOFF, 2 ** (failures - 1)))

    async def _connect(self) -> None:
        async with websockets.connect(
            await self._api.feed_url(), max_size=None, open_timeout=20, close_timeout=2
        ) as socket:
            log.info("Connected to the price feed")
            subscribed: set[str] = set()
            await self._subscribe(socket, list(self._known.values()), subscribed)
            while (now := market.now()) < self._board.session.end:
                quiet = QUIET_SECONDS if now >= self._board.session.start else 120
                async with asyncio.timeout(quiet):
                    data = await socket.recv()
                try:
                    message = pb.FeedResponse.FromString(data)
                except (DecodeError, TypeError):
                    continue
                now = market.now()
                rows = list(tick_rows(message, int(now.timestamp() * 1000), self._known))
                self._board.update(rows, now)
                if any(row["key"] == INDEX_KEY for row in rows) and self._board.spot:
                    options = self._universe.options_around(self._board.spot)
                    near = [o for o in options if o.expiry == self._board.expiry]
                    await self._subscribe(socket, near, subscribed)

    async def _subscribe(self, socket, instruments: list[Instrument], subscribed: set[str]):
        new = [i for i in instruments if i.key not in subscribed]
        for start in range(0, len(new), KEYS_PER_REQUEST):
            batch = new[start : start + KEYS_PER_REQUEST]
            self._known |= {i.key: i for i in batch}
            await socket.send(subscribe_message([i.key for i in batch]))
            subscribed |= {i.key for i in batch}


async def earlier_today(api: UpstoxApi, board: Board) -> None:
    """Fill in the index from this morning when the app is opened during the day."""
    try:
        candles = await api.candles_today(INDEX_KEY)
    except (httpx.HTTPError, KeyError, ValueError) as error:
        log.warning("Earlier prices could not be read (%s)", type(error).__name__)
        return
    now = board.bar(market.now())
    for moment, first, high, low, last in candles:
        if (bar := board.bar(moment)) < now:
            board.add_index(bar, first, high, low, last)
