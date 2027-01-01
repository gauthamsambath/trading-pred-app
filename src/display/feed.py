"""Keep the boards up to date from the Upstox feed, reconnecting whenever it drops."""

import asyncio
import logging

import httpx
import websockets
from google.protobuf.message import DecodeError

from collector import market
from collector.indexes import VIX_KEY
from collector.upstox.api import UpstoxApi, UpstoxAuthError
from collector.upstox.instruments import Instrument, Universe
from collector.upstox.proto import MarketDataFeedV3_pb2 as pb
from collector.upstox.recorder import (
    KEYS_PER_REQUEST,
    MAX_BACKOFF,
    subscribe_message,
    tick_rows,
)

from .board import Board

log = logging.getLogger("display")

QUIET_SECONDS = 20


class Feed:
    def __init__(
        self, api: UpstoxApi, universes: list[Universe], boards: list[Board], scanner=None
    ):
        """The two lists go together: one universe and one board for each index. A `scanner` also
        gets the shares it asks for, while its page is open."""
        self._scanner = scanner
        self._api, self._pairs = api, list(zip(universes, boards, strict=True))
        self._session = boards[0].session
        wanted = {VIX_KEY, *(board.index.key for board in boards)}
        self._known = {i.key: i for u in universes for i in u.base if i.key in wanted}

    async def run(self) -> None:
        failures = 0
        while market.now() < self._session.end:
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
            seen = [board.spot_seen for _, board in self._pairs if board.spot_seen]
            recent = seen and (market.now() - max(seen)).total_seconds() < 60
            failures = 1 if recent else failures + 1
            await asyncio.sleep(min(MAX_BACKOFF, 2 ** (failures - 1)))

    async def _connect(self) -> None:
        async with websockets.connect(
            await self._api.feed_url(), max_size=None, open_timeout=20, close_timeout=2
        ) as socket:
            log.info("Connected to the price feed")
            subscribed: set[str] = set()
            await self._subscribe(socket, list(self._known.values()), subscribed)
            while (now := market.now()) < self._session.end:
                quiet = QUIET_SECONDS if now >= self._session.start else 120
                async with asyncio.timeout(quiet):
                    data = await socket.recv()
                try:
                    message = pb.FeedResponse.FromString(data)
                except (DecodeError, TypeError):
                    continue
                now = market.now()
                rows = list(tick_rows(message, int(now.timestamp() * 1000), self._known))
                keys = {row["key"] for row in rows}
                if self._scanner:
                    self._scanner.feed(rows, now)
                    await self._subscribe(socket, self._scanner.feed_wants(), subscribed)
                for universe, board in self._pairs:
                    board.update(rows, now)
                    if board.index.key in keys and board.spot:
                        options = universe.options_around(board.spot)
                        near = [o for o in options if o.expiry == board.expiry]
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
        candles = await api.candles_today(board.index.key)
    except (httpx.HTTPError, KeyError, ValueError) as error:
        log.warning("Earlier prices could not be read (%s)", type(error).__name__)
        return
    now = board.bar(market.now())
    for moment, first, high, low, last, *_ in candles:
        if (bar := board.bar(moment)) < now:
            board.add_index(bar, first, high, low, last)
