"""Strategies of several options: the page to put one together, its graph, its test on past days,
and paper trading with all of its options bought and sold together.

They have a paper account of their own, because selling options needs far more money than buying
them. The account that the signal screen uses is not touched. Nothing is held overnight.
"""

import asyncio
import json
import logging
import time
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
from websockets import ConnectionClosed
from websockets.asyncio.server import ServerConnection

from collector.config import CollectorError
from collector.files import Saver, write_text
from collector.indexes import NIFTY
from collector.market import from_ms
from engine.legs import DAYS, READY, Leg, Scene, Strategy, clock, read
from engine.rule_test import NEWEST
from paper.account import BUY, DELAY_MS, SELL, WAIT_MS, charges, walk

from .board import Board
from .greeks import Chain, chain, years_left
from .own import Tester, period_from

log = logging.getLogger("display")

LIVE = "/strategies/live"
START_MONEY = 300_000.0  # a sold straddle blocks about ₹2 lakh
MOST_OPEN = 10
MOST_SETS = 100
DAY_LOSS = 0.10  # what runs by itself stops for the day at this loss
LATE_MINUTES = 5  # one that runs by itself opens at most this long after its time
LAST_MINUTES = 1  # everything is closed this long before the options stop
SHOW_SECONDS = 1.0
SAVE_MS = 60_000
KEPT = 1000  # finished trades in the file
EARLIER = 90  # condors and the like that this project tested on the same days before this page
SIDES = ("call", "put")


@dataclass
class Held:
    """One strategy that was opened, or is about to be."""

    id: int
    name: str
    legs: list[dict]  # way, side, strike, lots, and price once it is filled
    sets: int
    end: int  # minutes after 9:15
    stop: float | None  # rupees for all sets
    target: float | None
    asked_ms: int
    blocked: float
    lot: int
    by: str = ""  # the saved strategy that opened it by itself
    opened_ms: int = 0  # 0 while it waits for its prices
    fees: float = 0.0
    result: float = 0.0  # the newest one seen
    seen_ms: int = 0
    closing_ms: int = 0  # since when it is being closed
    why: str = ""


class Saved:
    """Your strategies, in one small file. Another open window of the app may change it too."""

    def __init__(self, home: Path):
        folder = home / "data" / "engine" / NIFTY.id / "own-strategies"
        self._file, self._tests = folder / "strategies.json", folder / "tested.json"

    def _read(self, file: Path, empty: dict) -> dict:
        try:
            found = json.loads(file.read_text(encoding="utf-8"))
            return found if isinstance(found, dict) else empty
        except FileNotFoundError:
            return empty
        except (OSError, ValueError):
            log.warning("%s could not be read", file.name)
            return empty

    def all(self) -> list[Strategy]:
        found = []
        for values in self._read(self._file, {}).get("strategies", []):
            try:
                found.append(read(values))
            except CollectorError:
                log.warning("A saved strategy could not be read, so it is left out")
        return found

    def running(self) -> dict[str, int]:
        """The ones that open by themselves every day, with their sets."""
        ids = {strategy.id for strategy in self.all()}
        running = self._read(self._file, {}).get("running", {})
        return {id: sets for id, sets in running.items() if id in ids}

    def _write(self, strategies: list[Strategy], running: dict[str, int]) -> None:
        values = {"strategies": [asdict(s) for s in strategies], "running": running}
        write_text(self._file, json.dumps(values, indent=1))

    def save(self, strategy: Strategy) -> str:
        if not strategy.name:
            raise CollectorError("Give the strategy a name.")
        others = self.all()
        if any(s.name.casefold() == strategy.name.casefold() for s in others):
            raise CollectorError("You already have a strategy with that name.")
        id = f"s{time.time_ns() // 1_000_000}"
        new = read(asdict(strategy) | {"id": id, "legs": [asdict(leg) for leg in strategy.legs]})
        self._write([*others, new], self.running())
        return id

    def remove(self, id: str) -> None:
        running = {k: v for k, v in self.running().items() if k != id}
        self._write([s for s in self.all() if s.id != id], running)

    def run(self, id: str, sets: int | None) -> None:
        """None stops it."""
        running = {k: v for k, v in self.running().items() if k != id}
        if sets is not None:
            if id not in {s.id for s in self.all()}:
                raise CollectorError("That strategy is not saved any more.")
            running[id] = _sets(sets)
        self._write(self.all(), running)

    def tested(self) -> dict[str, list[str]]:
        return {"older": [], "newest": []} | self._read(self._tests, {})

    def count(self, strategy: Strategy, kind: str) -> None:
        tested = self.tested()
        if strategy.mark not in tested[kind]:
            tested[kind] = [*tested[kind], strategy.mark]
            write_text(self._tests, json.dumps(tested))


def _sets(value) -> int:
    if type(value) is not int or not 1 <= value <= MOST_SETS:
        raise CollectorError(f"Sets must be a whole number from 1 to {MOST_SETS}.")
    return value


@dataclass
class News:
    """Something the alerts may tell. `more` is about your money."""

    title: str
    text: str
    more: str = ""


@dataclass
class Strategies:
    """The paper account for strategies, on live prices."""

    board: Board
    file: Path
    saved: Saved
    source: str
    money: float = START_MONEY  # without what is open
    opening: float = START_MONEY  # when the day began
    held: list[Held] = field(default_factory=list)
    done: list[dict] = field(default_factory=list)
    opened_today: list[str] = field(default_factory=list)  # those that open by themselves
    note: str = ""
    news: list[News] = field(default_factory=list)

    def __post_init__(self):
        self._saver, self._saved_ms, self._next = Saver(), 0, 1
        self._seen: tuple[float, Chain | None] = (0.0, None)
        self._runs: tuple[int, dict[str, int], list[Strategy]] = (0, {}, [])
        self.day = self.board.session.day
        if self.file.exists():
            self._load()

    # Kept on disk

    def _load(self) -> None:
        try:
            saved = json.loads(self.file.read_text(encoding="utf-8"))
            held = [Held(**values) for values in saved["held"]]
            self.money, self.done = float(saved["money"]), list(saved["done"])
            self._next = int(saved["next"])
            same = saved["day"] == str(self.day)
            self.opening = float(saved["opening"]) if same else self.money
            self.opened_today = list(saved["opened_today"]) if same else []
        except (OSError, ValueError, KeyError, TypeError):
            log.warning("%s could not be read, so the account starts again", self.file.name)
            self._saver.save(self.file.with_suffix(".broken.json"), {"text": _text(self.file)})
            return
        # What was still waiting for its prices when the app closed is not opened late.
        held = [h for h in held if h.opened_ms]
        self.held = held if same else []
        left = [] if same else held
        for old in left:
            old.why = "closed"
            self._finish(old, old.result, old.seen_ms)
        if left:
            self.opening = self.money
            self.note = (
                "The app was closed while a strategy was still open. It was counted as closed at "
                "the last prices seen."
            )
            self._save(0)

    def _save(self, now_ms: int) -> None:
        self._saved_ms = now_ms
        values = {
            "day": str(self.day),
            "money": self.money,
            "opening": self.opening,
            "held": [asdict(h) for h in self.held],
            "done": self.done[-KEPT:],
            "opened_today": self.opened_today,
            "next": self._next,
        }
        self._saver.save(self.file, values)

    # Money

    @property
    def blocked(self) -> float:
        return sum(h.blocked for h in self.held)

    @property
    def value(self) -> float:
        return self.money + sum(h.result for h in self.held)

    # Orders

    def chain(self, now: datetime) -> Chain | None:
        """The newest prices, worked out once for everything that asks within half a second."""
        moment = now.timestamp()
        if not 0 <= moment - self._seen[0] < 0.4:
            self._seen = moment, chain(self.board, now)
        return self._seen[1]

    def scene(self, strategy: Strategy, now: datetime) -> Scene:
        """What the strategy looks like at live prices. Says so when that is not possible."""
        found = self.chain(now)
        if found is None:
            raise CollectorError("There are no live prices yet.")
        strikes = np.array(strategy.strikes(found.spot, self.board.index.step))
        prices = np.array(
            [self._side_price(leg, k) for leg, k in zip(strategy.legs, strikes, strict=True)]
        )
        if not np.isfinite(prices).all():
            missing = next(
                f"{SIDES[leg.side]} {k:,.0f}"
                for leg, k, p in zip(strategy.legs, strikes, prices, strict=True)
                if not np.isfinite(p)
            )
            raise CollectorError(f"There is no live price for the {missing}. Choose a nearer one.")
        vols = found.vol(strikes)
        today = self.board.expiry == self.board.session.day
        return Scene(
            strategy.legs, strikes, prices, vols, found.spot, found.ahead, found.years,
            self.board.lot_size, today,
        )  # fmt: skip

    def _side_price(self, leg: Leg, strike: float) -> float:
        """A bought option costs what sellers ask, and a sold one brings what buyers offer."""
        quote = self.board.quote(leg.side, strike)
        price = quote and (quote.ask if leg.way > 0 else quote.bid)
        return price or float("nan")

    def picture(self, strategy: Strategy, now: datetime) -> dict:
        market = self.scene(strategy, now)
        end = self.board.session.start + timedelta(minutes=strategy.end)
        picture = market.picture(years_left(self.board, max(end, now)))
        return picture | {"closing": end > now, "until": clock(strategy.end)}

    def open(self, strategy: Strategy, sets: int, now: datetime, by: str = "") -> None:
        sets, board = _sets(sets), self.board
        if not board.fresh(now):
            raise CollectorError("Prices are not arriving, so nothing was opened.")
        end = board.session.start + timedelta(minutes=strategy.end)
        if now >= end or board.left(now) <= LAST_MINUTES:
            raise CollectorError(
                f"It closes at {clock(strategy.end)}, and that has passed. Choose a later time."
            )
        if len(self.held) >= MOST_OPEN:
            raise CollectorError(f"At most {MOST_OPEN} strategies can be open at once.")
        market = self.scene(strategy, now)
        need, free = market.blocked() * sets, self.value - self.blocked
        if need > free:
            raise CollectorError(
                f"This blocks about ₹{need:,.0f} and the account has ₹{max(free, 0):,.0f} free."
            )
        legs = [
            {"way": leg.way, "side": leg.side, "strike": float(k), "lots": leg.lots}
            for leg, k in zip(strategy.legs, market.strikes, strict=True)
        ]
        now_ms = _ms(now)
        self.held.append(
            Held(
                self._next, strategy.name or "My strategy", legs, sets, strategy.end,
                strategy.stop and strategy.stop * sets, strategy.target and strategy.target * sets,
                now_ms, need, board.lot_size, by,
            )
        )  # fmt: skip
        self._next += 1
        self._save(now_ms)

    def close(self, id: int, now: datetime, why: str = "you") -> None:
        held = next((h for h in self.held if h.id == id), None)
        if held is None:
            raise CollectorError("That strategy is already closed.")
        if not held.opened_ms:
            self.held.remove(held)
        elif not held.closing_ms:
            if not self.board.fresh(now):
                raise CollectorError("Prices are not arriving, so nothing was closed.")
            held.closing_ms, held.why = _ms(now), why
        self._save(_ms(now))

    def reset(self, money, now: datetime) -> None:
        if type(money) not in (int, float) or not 1 <= money < 1e12:
            raise CollectorError("Enter an amount above zero.")
        if self.held:
            raise CollectorError("Close what is open first.")
        self.money = self.opening = float(money)
        self._save(_ms(now))

    # The market

    def update(self, now: datetime) -> None:
        """Call this about twice a second."""
        self._saver.retry()
        now_ms, fresh = _ms(now), self.board.fresh(now)
        late = self.board.left(now) <= LAST_MINUTES
        if fresh or late:
            for held in list(self.held):
                self._one(held, now, now_ms, late)
        if fresh and not late:
            self._by_themselves(now)
        if self.held and now_ms - self._saved_ms > SAVE_MS:
            self._save(now_ms)

    def _one(self, held: Held, now: datetime, now_ms: int, late: bool) -> None:
        if not held.opened_ms:
            if late:
                self.held.remove(held)
            elif now_ms - held.asked_ms >= DELAY_MS:
                self._fill(held, now_ms)
            return
        prices = self._prices(held, opening=False)
        if prices is not None:
            held.result, held.seen_ms = self._result(held, prices), now_ms
        if late:
            held.why = held.why or "close"
            self._finish(held, held.result, now_ms)
            self.held.remove(held)
            self._save(now_ms)
            return
        if prices is None:
            return  # one of its options has no buyer or seller right now
        if held.closing_ms:
            if now_ms - held.closing_ms >= DELAY_MS:
                self._finish(held, held.result, now_ms)
                self.held.remove(held)
                self._save(now_ms)
            return
        over = now >= self.board.session.start + timedelta(minutes=held.end)
        day_lost = held.by and self._day_lost()
        for why, yes in (
            ("stop", held.stop and held.result <= -held.stop),
            ("target", held.target and held.result >= held.target),
            ("day", day_lost),
            ("time", over),
        ):
            if yes:
                held.closing_ms, held.why = now_ms, why
                self._save(now_ms)
                return

    def _prices(self, held: Held, opening: bool) -> list[float] | None:
        """What each option trades at now, buying from sellers and selling to buyers."""
        prices = []
        for leg in held.legs:
            quote = self.board.quote(leg["side"], leg["strike"])
            buying = (leg["way"] > 0) == opening
            levels = (quote.asks if buying else quote.bids) if quote else []
            if not levels:
                return None
            prices.append(walk(levels, leg["lots"] * held.sets * held.lot))
        return prices

    def _fees(self, held: Held, prices: list[float], opening: bool) -> float:
        return sum(
            charges(
                BUY if (leg["way"] > 0) == opening else SELL, p, leg["lots"] * held.sets * held.lot
            )
            for leg, p in zip(held.legs, prices, strict=True)
        )

    def _result(self, held: Held, prices: list[float]) -> float:
        """After the charges for opening and for closing."""
        made = sum(
            leg["way"] * leg["lots"] * held.sets * held.lot * (p - leg["price"])
            for leg, p in zip(held.legs, prices, strict=True)
        )
        return made - held.fees - self._fees(held, prices, opening=False)

    def _fill(self, held: Held, now_ms: int) -> None:
        prices = self._prices(held, opening=True)
        if prices is None:
            if now_ms - held.asked_ms > WAIT_MS:
                self.held.remove(held)
                self.note = f"{held.name} was not opened, because an option had no live price."
                self._save(now_ms)
            return
        for leg, price in zip(held.legs, prices, strict=True):
            leg["price"] = price
        held.fees = self._fees(held, prices, opening=True)
        held.opened_ms = held.seen_ms = now_ms
        now_worth = self._prices(held, opening=False)
        held.result = self._result(held, now_worth) if now_worth else -2 * held.fees
        self.news.append(News(held.name, f"Opened on paper: {_words(held)}."))
        self._save(now_ms)

    def _finish(self, held: Held, result: float, now_ms: int) -> None:
        self.money += result
        self.done.append(
            {
                "id": held.id, "name": held.name, "sets": held.sets, "legs": held.legs,
                "opened_ms": held.opened_ms, "closed_ms": now_ms, "why": held.why,
                "rupees": result, "blocked": held.blocked, "by": held.by,
            }
        )  # fmt: skip
        sign = "+" if result >= 0 else "−"
        self.news.append(
            News(held.name, "Closed on paper.", f" It made {sign}₹{abs(result):,.0f}.")
        )

    def _day_lost(self) -> bool:
        return self.value - self.opening <= -DAY_LOSS * self.opening

    def _by_themselves(self, now: datetime) -> None:
        """Open the saved strategies whose time has come."""
        now_ms = _ms(now)
        if now_ms - self._runs[0] >= 2000 or now_ms < self._runs[0]:
            running = self.saved.running()
            self._runs = now_ms, running, self.saved.all() if running else []
        _, running, strategies = self._runs
        today = self.board.expiry == self.board.session.day
        for strategy in strategies:
            sets = running.get(strategy.id)
            if sets is None or strategy.id in self.opened_today:
                continue
            due = self.board.session.start + timedelta(minutes=strategy.start)
            if not due <= now < due + timedelta(minutes=LATE_MINUTES):
                continue
            if strategy.days != "any" and today != (strategy.days == "expiry"):
                continue
            if self._day_lost():
                continue
            try:
                self.open(strategy, sets, now, strategy.id)
            except CollectorError as error:
                self.note = f"{strategy.name} was not opened by itself. {error}"
                continue  # tried again until it is too late
            self.opened_today.append(strategy.id)
            self._save(now_ms)

    def snapshot(self, now: datetime) -> dict:
        board, found = self.board, self.chain(now)
        notice = ""
        if not board.fresh(now) and board.session.start <= now < board.session.end:
            notice = "Prices are not arriving. What is open waits until they return."
        open_now = []
        for h in self.held:
            state = "opening" if not h.opened_ms else "closing" if h.closing_ms else "open"
            shown = asdict(h) | {"state": state, "until": clock(h.end), "from": _clock(h.opened_ms)}
            open_now.append(shown)
        start = datetime.combine(self.day, datetime.min.time(), board.session.start.tzinfo)
        today = [t for t in self.done if t["closed_ms"] >= _ms(start)]
        return {
            "source": self.source,
            "time": f"{now:%I:%M:%S %p}".lstrip("0").lower(),
            "index": board.spot,
            "step": board.index.step,
            "expiry": f"{board.expiry:%d %b %Y}".lstrip("0"),
            "ready": found is not None,
            "notice": notice,
            "note": self.note,
            "account": {
                "value": self.value,
                "today": self.value - self.opening,
                "free": self.value - self.blocked,
                "opening": self.opening,
            },
            "held": open_now,
            "done": [
                t | {"from": _clock(t["opened_ms"]), "to": _clock(t["closed_ms"])}
                for t in reversed(today)
            ],
            "finished": len(self.done),
            "total": sum(t["rupees"] for t in self.done),
        }


def _ms(now: datetime) -> int:
    return int(now.timestamp() * 1000)


def _clock(ms: int) -> str:
    return f"{from_ms(ms):%H:%M}" if ms else ""


def _text(file: Path) -> str:
    try:
        return file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _words(held: Held) -> str:
    return ", ".join(
        f"{'bought' if leg['way'] > 0 else 'sold'} {SIDES[leg['side']]} {leg['strike']:,.0f}"
        for leg in held.legs
    )


class StrategiesPage:
    """Browser windows talk to `serve`. Without `live`, there is no graph before a test and no
    paper trading."""

    def __init__(self, home: Path, tester: Tester, live: Strategies | None = None, clock=None):
        self._saved = live.saved if live else Saved(home)
        self._tester, self._live, self._clock = tester, live, clock

    def _state(self) -> dict:
        tested = self._saved.tested()
        return {
            "saved": [asdict(strategy) for strategy in self._saved.all()],
            "running": self._saved.running(),
            "tested": {kind: len(marks) for kind, marks in tested.items()},
        }

    async def serve(self, socket: ServerConnection) -> None:
        draft: dict = {}

        async def send(**message) -> None:
            await socket.send(json.dumps(message, allow_nan=False))

        async def show() -> None:
            while True:
                message = {"alive": True}  # the page looks for a new line when it hears nothing
                if self._live:
                    message["live"] = self._live.snapshot(self._clock())
                    if strategy := draft.get("strategy"):
                        message |= self._picture(strategy)
                if not socket.transport.get_write_buffer_size():  # a page that sleeps gets none
                    await send(**message)
                await asyncio.sleep(SHOW_SECONDS)

        showing = None
        try:
            await send(
                ready=READY, days=DAYS, newest=NEWEST.year, earlier=EARLIER,
                can_trade=self._live is not None, **self._state(),
            )  # fmt: skip
            showing = asyncio.create_task(show())
            async for text in socket:
                try:
                    await self._act(json.loads(text), draft, send)
                except CollectorError as error:
                    await send(problem=str(error))
                except (ValueError, AttributeError, TypeError, KeyError):
                    log.warning("The strategies page sent something unreadable")
        except ConnectionClosed:
            pass
        finally:
            if showing:
                showing.cancel()

    async def _act(self, action: dict, draft: dict, send) -> None:
        kind = action.get("type")
        if kind == "draft":  # while you are still changing it
            draft.pop("strategy", None)
            try:
                draft["strategy"] = read(action.get("strategy"))
                await send(unfinished="", **self._picture(draft["strategy"]))
            except CollectorError as error:
                await send(unfinished=str(error))
        elif kind == "test":
            await self._test(action, send)
        elif kind == "save":
            id = self._saved.save(read(action.get("strategy")))
            await send(saved_as=id, **self._state())
        elif kind == "remove":
            self._saved.remove(str(action.get("id")))
            await send(**self._state())
        elif kind == "run":
            self._saved.run(str(action.get("id")), action.get("sets"))
            await send(**self._state())
        elif self._live and kind == "open":
            self._live.open(read(action.get("strategy")), action.get("sets"), self._clock())
            await send(live=self._live.snapshot(self._clock()))
        elif self._live and kind == "close":
            self._live.close(action.get("id"), self._clock())
            await send(live=self._live.snapshot(self._clock()))
        elif self._live and kind == "reset":
            self._live.reset(action.get("value"), self._clock())
            await send(live=self._live.snapshot(self._clock()))

    def _picture(self, strategy: Strategy) -> dict:
        if not self._live:
            return {}
        try:
            return {"picture": self._live.picture(strategy, self._clock())}
        except CollectorError as error:
            return {"no_picture": str(error)}

    async def _test(self, action: dict, send) -> None:
        strategy, newest = read(action.get("strategy")), action.get("newest") is True
        period = period_from(action.get("period"))
        if period:
            newest = not period[1] or date.fromisoformat(period[1]) >= NEWEST
        tested = self._saved.tested()
        if newest and strategy.mark not in tested["older"]:
            about = f"Those dates reach into {NEWEST.year}, which is kept for a second check. "
            raise CollectorError(f"{about if period else ''}Test it on the older days first.")
        tried = EARLIER + len({*tested["older"], strategy.mark})

        async def tell(progress: dict) -> None:
            await send(progress=progress)

        await tell({})
        asked = {
            "strategy": asdict(strategy), "newest": newest, "tried": tried, "period": period,
        }  # fmt: skip
        report = await self._tester.strategy(asked, tell)
        self._saved.count(strategy, "newest" if newest else "older")
        await send(report=report, **self._state())
