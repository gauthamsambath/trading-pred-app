"""What the price chart shows: past days from Upstox, and today as it happens.

The page asks for past candles in pages, going back in time, and then follows the newest ones
over its live connection. It only ever gets one-minute and one-day candles, and builds every
other interval from those.
"""

import asyncio
import logging
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from uuid import uuid4

import httpx

from collector import market
from collector.config import CollectorError
from collector.indexes import VIX_KEY
from collector.upstox.api import UpstoxApi
from engine.pricing import CALL, PUT

from .board import Board
from .candles import Bar, Candles, ms
from .desk import Desk

log = logging.getLogger("display")

VIX = "INDIAVIX"
SIDES = {"call": CALL, "put": PUT}
ROWS = 10  # strikes offered on each side of the index
# Upstox sends at most a month of one-minute candles at a time, and ten years of daily ones.
PAGE_DAYS = {"minute": 27, "day": 9 * 365}
RECENT = 3  # enough to finish the last minute while the next one runs
# The page's request must be answered within ten seconds.
PATIENCE_SECONDS = 8


class Chart:
    def __init__(self, desk: Desk, source: str, api: UpstoxApi | None, live: bool = True):
        """`live` is false for a past day, where today's candles must not come from Upstox."""
        self._desk, self._source, self._api, self._live = desk, source, api, live
        self._boards: dict[str, Board] = {name: l_.board for name, l_ in desk.live.items()}
        self._id = uuid4().hex  # a page that sees another one starts again
        self._pages: dict[tuple[str, str, date], list[Bar]] = {}

    def _find(self, symbol: str) -> tuple[Board, str, str, str, float]:
        """The board, Upstox key, name, side and strike behind a name like NIFTY-call-25300."""
        first = next(iter(self._boards.values()))
        if symbol == VIX:
            return first, VIX_KEY, "India VIX", "", 0.0
        name, _, option = symbol.partition("-")
        board = self._boards.get(name)
        if board and not option:
            return board, board.index.key, board.index.name, "", 0.0
        side, _, strike = option.partition("-")
        try:
            key = board.key(SIDES[side], float(strike)) if board else None
        except (KeyError, ValueError):
            key = None
        if key is None:
            raise CollectorError("That chart is not available today.")
        title = f"{board.index.name} {float(strike):,.0f} {side}"
        return board, key, title, side, float(strike)

    # Past candles

    async def bars(self, query: Mapping[str, str], now: datetime) -> dict:
        """One page of candles, oldest first: those before a date, or up to now without one."""
        try:
            board, key, *_ = self._find(query.get("symbol", ""))
            unit, today = query.get("unit", "minute"), board.session.day
            before = date.fromisoformat(query["before"]) if "before" in query else today
            if unit not in PAGE_DAYS or before > today:
                raise ValueError
        except CollectorError as error:
            return {"id": self._id, "bars": [], "more": False, "problem": str(error)}
        except ValueError:
            return {"id": self._id, "bars": [], "more": False, "problem": "Unknown chart."}
        newest = "before" not in query
        problem, past = "", []
        try:
            async with asyncio.timeout(PATIENCE_SECONDS):
                jobs = [self._past(key, unit, before)]
                if newest:
                    jobs.append(self._complete(board.candles, key, now))
                past, *_ = await asyncio.gather(*jobs)
        except (httpx.HTTPError, CollectorError, TimeoutError, KeyError, ValueError) as error:
            log.warning("Past prices for the chart could not be read (%s)", type(error).__name__)
            problem = "Upstox did not send the past prices, so the chart is not complete."
        bars = list(past)
        if newest and unit == "minute":
            bars += board.candles.bars(key)
        elif newest and (day := self._day(board, key)):
            bars.append(day)
        more = bool(past) and unit == "minute"
        return {"id": self._id, "bars": bars, "more": more, "problem": problem}

    async def _past(self, key: str, unit: str, before: date) -> list[Bar]:
        # Options of a replayed day can have made-up keys that Upstox does not know.
        if self._api is None or not key.startswith("NSE_"):
            return []
        page = (key, unit, before)
        if page not in self._pages:
            last = before - timedelta(days=1)
            first = last - timedelta(days=PAGE_DAYS[unit])
            candles = await self._api.candles(key, f"{unit}s", first, last)
            found = {
                ms(moment): (ms(moment), *values)
                for moment, *values in candles
                if first <= moment.date() <= last and all(v > 0 for v in values[:4])
            }
            self._pages[page] = [found[start] for start in sorted(found)]
        return self._pages[page]

    async def _complete(self, candles: Candles, key: str, now: datetime) -> None:
        """Add what this app missed today, because it was opened late or the feed dropped."""
        if self._live and self._api is not None:
            today = await self._api.candles_today(key)
            candles.fill(key, [(ms(moment), *values) for moment, *values in today], now)

    @staticmethod
    def _day(board: Board, key: str) -> Bar | None:
        bars = board.candles.bars(key)
        if not bars:
            return None
        return (
            ms(market.at(board.session.day, 0, 0)),
            bars[0][1],
            max(bar[2] for bar in bars),
            min(bar[3] for bar in bars),
            bars[-1][4],
            sum(bar[5] for bar in bars),
        )

    # The newest candles, and your trades

    def snapshot(self, now: datetime, symbol: str) -> dict:
        state = {
            "id": self._id,
            "source": self._source,
            "time": f"{now:%I:%M:%S %p}".lstrip("0").lower(),
            "indexes": [self._choices(name, board) for name, board in self._boards.items()],
            "problem": "",
        }
        try:
            board, key, title, side, strike = self._find(symbol)
        except CollectorError as error:
            return state | {"problem": str(error)}
        if not board.fresh(now) and board.session.start <= now < board.session.end:
            state["problem"] = "Prices are not arriving. The chart continues when they return."
        day = self._day(board, key)
        return state | {
            "symbol": symbol,
            "name": title,
            "expiry": f"{board.expiry:%d %b %Y}".lstrip("0") if side else "",
            "volume": bool(day and day[5]),  # an index has none, nor do most replayed days
            "minutes": board.candles.recent(key, RECENT),
            "day": day,
            "previous_close": board.previous_close if symbol in self._boards else None,
            **self._trades(board, key, side, strike),
        }

    @staticmethod
    def _choices(name: str, board: Board) -> dict:
        strikes = board.quoted()
        if board.spot is not None and strikes:
            middle = min(range(len(strikes)), key=lambda n: abs(strikes[n] - board.spot))
            strikes = strikes[max(0, middle - ROWS) : middle + ROWS + 1]
        chosen = {side: board.strike(number) for side, number in SIDES.items()}
        return {"id": name, "name": board.index.name, "strikes": strikes, "chosen": chosen}

    def _trades(self, board: Board, key: str, side: str, strike: float) -> dict:
        """Where you bought and sold, on the option's own chart and on its index."""
        held = self._desk.position
        moments = [
            (t, moment, price, kind)
            for t in self._desk.trades
            for moment, price, kind in (
                (t["bought_ms"], t["entry"], "buy"),
                (t["sold_ms"], t["exit"], "sell"),
            )
        ]
        if held:
            about = {"index": held.index, "side": held.side, "strike": held.strike}
            moments.append((about, held.bought_ms, held.entry, "buy"))
        marks = []
        for trade, moment, price, kind in moments:
            own = (trade["side"], trade["strike"]) == (side, strike)
            on_index = key == board.index.key
            if trade["index"] != board.index.id or not (own or on_index):
                continue
            place = board.candles.before(key, moment) if on_index else price
            if place is not None:
                name = f"{'Bought' if kind == 'buy' else 'Sold'} {trade['strike']:,.0f}"
                text = f"{name} {trade['side']}" if on_index else f"{name.split()[0]} {price:,.2f}"
                marks.append({"ms": moment, "price": place, "kind": kind, "text": text})
        levels = None
        if held and (held.index, held.side, held.strike) == (board.index.id, side, strike):
            stop, target = self._desk.levels(held)
            levels = {"stop": stop, "entry": held.entry}
            if target is not None:
                levels["target"] = target
        return {"marks": marks, "levels": levels}
