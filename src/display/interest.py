"""Yesterday's closing open interest, so that the paper window can show today's change.

The live feed only has the newest number. Upstox's daily candles have the one from the day before.
"""

import asyncio
import logging

import httpx

from collector import market
from collector.config import CollectorError
from collector.upstox.api import UpstoxApi
from engine.pricing import CALL, PUT

from .board import Board

log = logging.getLogger("display")

LOOK_SECONDS = 5  # how often to look for strikes that were added
APART_SECONDS = 0.2  # between requests. Upstox allows 500 a minute, and the chart needs some too
RETRY_SECONDS = 60


async def follow(
    api: UpstoxApi, boards: list[Board], apart: float = APART_SECONDS, again: float = RETRY_SECONDS
) -> None:
    """Fetch it for every option with live prices. Without it, only the change is not shown."""
    while market.now() < boards[0].session.end:
        pause = LOOK_SECONDS
        for board in boards:
            try:
                await _fetch(api, board, apart)
            except (
                httpx.HTTPError,
                CollectorError,
                LookupError,
                TypeError,
                ValueError,
                AttributeError,
            ) as error:
                log.info("Yesterday's open interest is not here yet (%s)", type(error).__name__)
                pause = again
        await asyncio.sleep(pause)


async def _fetch(api: UpstoxApi, board: Board, apart: float) -> None:
    spot = board.spot or 0
    for strike in sorted(board.quoted(), key=lambda strike: abs(strike - spot)):
        for side in (CALL, PUT):
            key = board.key(side, strike)
            if key and key not in board.earlier_interest and board.quote(side, strike):
                try:
                    found = await api.interest_before(key, board.session.day)
                except httpx.HTTPStatusError as error:
                    if error.response.status_code not in (400, 404):
                        raise
                    found = None  # Upstox does not know this one, so do not ask again
                board.earlier_interest[key] = found
                await asyncio.sleep(apart)
