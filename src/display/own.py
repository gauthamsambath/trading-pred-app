"""The page where you make your own rules, test them on past days and save them.

It is part of the live app and of the replay, and it also runs alone with `my-rules`, at any hour.
A saved rule joins both model lists. It can only trade on paper, like every model there.
"""

import argparse
import asyncio
import json
import logging
import sys
import time
from dataclasses import asdict
from datetime import date
from pathlib import Path
from weakref import WeakKeyDictionary

import numpy as np
from websockets import ConnectionClosed
from websockets.asyncio.server import ServerConnection, serve
from websockets.http11 import Request, Response

from collector import config as collector_config
from collector.config import CollectorError
from engine.conditions import INPUTS, Earlier, Market, catalogue, earlier_days
from engine.day import MINUTES
from engine.own_rules import CHOICES, FIRST_BAR, LAST_BAR, OwnRule, Shelf, read
from engine.parts import candles_in
from engine.parts import catalogue as parts_catalogue
from engine.risk import DayRisk
from engine.rule_test import NEWEST
from engine.sources import recent_index_days
from engine.track import DAY, Track

from .board import Board

log = logging.getLogger("display")

RULES_LIVE = "/rules/live"  # the page's live connection
HOST, PORT = "127.0.0.1", 8772  # next to the live app and the replay
# How many days of the index a comparison starts from, by its longest candle. An average needs a
# few hundred candles before it no longer matters where it began.
DAYS_BACK = {"minutes": 60, "hours": 400, "days": 1000}
LOOK_SECONDS = 2  # how often the folder is checked for rules saved from another window
HELD_BACK = "Your rule. Fixed since you saved it, and not proven."
# How many rules this project had already tried on the same days before this page existed.
EARLIER = 135_000


def _example(name, about, side, when, first, last, stop, seen=False, **more) -> dict:
    rule = {"name": name, "side": side, "when": when, "first": first, "last": last, "stop": stop}
    return {"about": about, "seen": seen, "rule": asdict(read(rule | {"confirm": 1} | more))}


def _above(left: dict, right: dict, candle: int) -> dict:
    """A comparison of two values on the same candles."""
    left, right = ({"candle": candle, "style": "usual", "back": 0} | v for v in (left, right))
    return {"what": "compare", "left": {"of": [left]}, "is": "above", "right": {"of": [right]}}


UP = {"way": "up"}
CLOSE = {"id": "price", "line": "close"}
EXAMPLES = [
    _example(
        "Midday strong move",
        "Follow a very strong 15-minute move in the quiet middle of the day. The Midday rule on "
        "trial works this way.",
        "both", [{"what": "move_usual", **UP, "value": 2, "minutes": 15}], 135, 285, 12, seen=True,
    ),
    _example(
        "Midday trend score",
        "Follow the screen’s trend score at midday, with a close stop. Of thousands of "
        "rules tried, this one did best.",
        "both", [{"what": "score", **UP, "value": 65}], 135, 285, 8, seen=True, confirm=2,
    ),
    _example(
        "Big day rider",
        "On a day that is already big, buy the side that is winning, once, and hold.",
        "both",
        [{"what": "range", "way": "least", "value": 1}, {"what": "place", **UP, "value": 15},
         {"what": "average", **UP, "value": 0}],
        104, 254, 12, seen=True, most=1,
    ),
    _example(
        "Opening range breakout",
        "Wait for the first 15 minutes, then follow the side that breaks. Known worldwide.",
        "both", [{"what": "opening", **UP, "minutes": 15}], 15, 135, 12, most=1,
    ),
    _example(
        "Average crossover",
        "Buy when a fast average crosses a slow one, sell when they cross back.",
        "both", [{"what": "crossing", **UP, "fast": 20, "slow": 60, "candle": 1}], 59, 365, 12,
        flip=True,
    ),
    _example(
        "Snap back",
        "When the price has run far from the day’s average, bet that it returns.",
        "both", [{"what": "stretched", "way": "down", "value": 2}], 30, 365, 12, average=True,
    ),
    _example(
        "Dip in a trend",
        "The last hour is up and the last 5 minutes are down: buy the small dip.",
        "both",
        [{"what": "move_usual", **UP, "value": 0.7, "minutes": 60},
         {"what": "move_usual", "way": "down", "value": 0.3, "minutes": 5}],
        60, 300, 12, trail=20, most=3,
    ),
    _example(
        "Last half hour",
        "At 3:00 pm, buy the side the whole day has gone.",
        "both", [{"what": "yesterday", **UP, "value": 0}], 344, 344, 12, most=1,
    ),
    _example(
        "Supertrend with the day’s trend",
        "Nifty is above its Supertrend line on 15-minute candles, and yesterday closed above the "
        "average of 20 days. Sell when it falls back under the line.",
        "both",
        [_above(CLOSE, {"id": "supertrend", "length": 10, "times": 3}, 15),
         _above(CLOSE, {"id": "ema", "length": 20}, DAY)],
        15, 330, 25, unit="percent", most=2,
        sell=[_above({"id": "supertrend", "length": 10, "times": 3}, CLOSE, 15)],
    ),
]  # fmt: skip
SEARCHED = {read(example["rule"]).mark for example in EXAMPLES if example["seen"]}


class Past:
    """The days before and the candle line, shared by all your rules on one board, so that each
    indicator is worked out once a minute however many rules ask for it."""

    _all: WeakKeyDictionary = WeakKeyDictionary()

    def __init__(self):
        self._days: dict[tuple, dict[date, np.ndarray]] = {}
        self._tracks: dict[int, tuple[tuple, Track]] = {}

    @classmethod
    def of(cls, board: Board) -> "Past":
        return cls._all.setdefault(board, cls())

    def days(self, history: Path, index: str, today: date, back: int) -> dict[date, np.ndarray]:
        key = history, index, today, back
        if key not in self._days:
            self._days[key] = recent_index_days(history, index, today, back)
        return self._days[key]

    def track(self, key: tuple, days: dict, today: date, spot: np.ndarray) -> Track:
        """`key` is the day, the minute and how many days back it starts."""
        kept = self._tracks.get(key[-1])
        if kept is None or kept[0] != key:
            line = Track({d: t for d, t in days.items() if d < today} | {today: spot[:MINUTES]})
            kept = self._tracks[key[-1]] = key, line
        return kept[1]


class OwnModel:
    """A saved rule in the model lists. One object does both the buying and the selling."""

    index = "NIFTY"  # the index it was tested on
    mixes = False  # "Mixed" asks only the app's own models

    def __init__(self, rule: OwnRule, board: Board, history: Path):
        self.rule, self._board, self._history = rule, board, history
        self.id, self.name = rule.id, rule.name
        words = rule.text()
        self.text = HELD_BACK
        self.sell_text = f"{HELD_BACK} Sells {words['sell']}"
        self.strike = rule.strike  # which one to buy, when the app should not choose
        sizes = set().union(*map(candles_in, (*rule.when, *rule.sell)))
        longest = max(sizes, default=0)
        self._back = (
            DAYS_BACK["days" if longest == DAY else "hours" if longest >= 30 else "minutes"]
            if sizes
            else 30
        )
        self._tracks = bool(sizes)
        self._earlier: Earlier | None = None
        self._seen: tuple[tuple, Market, np.ndarray] | None = None

    def _look(self, finished: int) -> tuple[Market, np.ndarray]:
        """The market and the rule's signals up to the minute that just ended, once a minute."""
        board = self._board
        key = board.session.day, finished
        if self._seen is None or self._seen[0] != key:
            today, past = board.session.day, Past.of(board)
            days = past.days(self._history, self.index, today, self._back)
            if self._earlier is None:
                self._earlier = earlier_days(days, today)
            count, readings = finished + 1, board.readings()
            inputs = {name: readings[name][:count] for name in INPUTS}
            spot, track = board.minutes(count).copy(), None
            if self._tracks and np.isfinite(spot[:, 3]).any():
                track = past.track((*key, self._back), days, today, spot)
            rows = len(track) - 1 if track else 0
            market = Market(spot, inputs, np.array(self._earlier), track, rows)
            self._seen = key, market, self.rule.signals(market)
        return self._seen[1:]

    # Buying

    def way(self, board: Board, readings: dict, finished: int, risk: DayRisk) -> int:
        if not FIRST_BAR <= finished <= LAST_BAR:
            return 0
        if self.rule.most and risk.trades >= self.rule.most:
            return 0
        return int(self._look(finished)[1][-1])

    def says(self, board: Board, readings: dict, finished: int, risk: DayRisk) -> str:
        if self.rule.most and risk.trades >= self.rule.most:
            return "It has made all its trades for today."
        way = self.way(board, readings, finished, risk)
        return {1: "Buy the call.", -1: "Buy the put.", 0: "Nothing to buy now."}[way]

    # Selling

    def levels(self, held) -> tuple[float, float | None]:
        """Stop and target. These watch every price, and the rest waits for the end of a minute."""
        best = held.entry if held.best is None else max(held.best, held.entry)
        return float(self.rule.stop_at(held.entry, best)), self.rule.target_at(held.entry)

    def leaves(self, held, finished: int) -> bool:
        if finished < held.bar:
            return False
        if self.rule.hold and finished - held.bar + 1 >= self.rule.hold:
            return True
        if not (self.rule.flip or self.rule.average or self.rule.sell) or held.bar < 1:
            return False
        market, way = self._look(finished)
        side = 0 if held.side == "call" else 1
        return bool(self.rule.leaves(market, way, side, held.bar)[-1])

    def holding_says(self, held, finished: int) -> str:
        stop, target = self.levels(held)
        text = f"Sells at {stop:.1f} or less"
        if target:
            text += f", or at {target:.1f} or more"
        if self.rule.hold:
            left = max(self.rule.hold - max(finished - held.bar + 1, 0), 0)
            text += f", or in {left} min"
        return f"{text}."


class OwnModels:
    """Your saved rules as models. New ones appear without a restart."""

    def __init__(self, home: Path, board: Board):
        self._shelf, self._board = Shelf(home), board
        self._history = home / "data" / "history"
        self._names: list[str] = []
        self._next = 0.0
        self.all: list[OwnModel] = []

    def refresh(self, at_once: bool = False) -> bool:
        """True when the list has changed."""
        if not at_once and time.monotonic() < self._next:
            return False
        self._next = time.monotonic() + LOOK_SECONDS
        names = self._shelf.names()
        if names == self._names:
            return False
        self._names, known = names, {model.id: model for model in self.all}
        self.all = [
            known.get(rule.id) or OwnModel(rule, self._board, self._history)
            for rule in self._shelf.rules()
        ]
        return True


class Tester:
    """The process that tests, started with the first test."""

    def __init__(self, home: Path):
        self._home, self._process = home, None
        self._turn = asyncio.Lock()

    async def test(self, rule: OwnRule, newest: bool, tried: int, tell, period=None) -> dict:
        asked = {"rule": asdict(rule), "newest": newest, "tried": tried, "period": period}
        return await self._ask(asked, "report", tell)

    async def strategy(self, asked: dict, tell) -> dict:
        """The report on a strategy of several options."""
        return await self._ask(asked, "report", tell)

    async def look(self, trade: dict, tell) -> dict:
        """The prices of the day of one trade."""
        return await self._ask({"look": trade}, "chart", tell)

    async def _ask(self, asked: dict, wanted: str, tell) -> dict:
        async with self._turn:
            if self._process is None or self._process.returncode is not None:
                self._process = await asyncio.create_subprocess_exec(
                    sys.executable, "-m", "engine.rule_worker", str(self._home),
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, limit=2**24,
                )  # fmt: skip
            process = self._process
            line = json.dumps(asked)
            try:
                process.stdin.write(f"{line}\n".encode())
                await process.stdin.drain()
                while text := await process.stdout.readline():
                    answer = json.loads(text)
                    if wanted in answer:
                        return answer[wanted]
                    if "problem" in answer:
                        raise CollectorError(answer["problem"])
                    await tell(answer)
            except (OSError, ValueError):
                log.exception("The test process gave no answer")
            except asyncio.CancelledError:
                self.close()  # half an answer may still be on its way
                raise
            self.close()
            raise CollectorError("The test stopped before it was done. Try again.")

    def close(self) -> None:
        if self._process and self._process.returncode is None:
            self._process.kill()
        self._process = None


class RulesPage:
    """One browser window talks to `serve`. `choose` puts a rule in both model lists. The page
    only links to the scanner where there is one, with `can_scan`."""

    def __init__(self, home: Path, choose=None, can_scan: bool = False):
        self._can_scan = can_scan
        self._shelf, self._choose = Shelf(home), choose
        self.tester = Tester(home)  # the page for strategies of several options uses it too

    def _state(self) -> dict:
        tested = self._shelf.tested()
        rules = [
            {"id": rule.id, "rule": asdict(rule), "words": rule.text()}
            for rule in self._shelf.rules()
        ]
        return {
            "rules": rules,
            "running": self._shelf.running(),
            "tested": {kind: len(marks) for kind, marks in tested.items()},
            "earlier": EARLIER,
        }

    def _opening(self) -> dict:
        return self._state() | {
            "conditions": catalogue(),
            "parts": parts_catalogue(),
            "examples": EXAMPLES,
            "limits": {
                "first": FIRST_BAR,
                "last": LAST_BAR,
                "newest": NEWEST.year,
                **{key: [low, high] for key, (_, low, high) in CHOICES.items()},
            },
            "can_use": self._choose is not None,
            "can_scan": self._can_scan,
        }

    async def serve(self, socket: ServerConnection) -> None:
        async def send(**message) -> None:
            await socket.send(json.dumps(message, allow_nan=False))

        try:
            await send(**self._opening())
            async for text in socket:
                try:
                    await self._act(json.loads(text), send)
                except CollectorError as error:
                    await send(problem=str(error))
                except (ValueError, AttributeError, TypeError):
                    log.warning("The rules page sent something unreadable")
        except ConnectionClosed:
            pass

    async def _act(self, action: dict, send) -> None:
        kind = action.get("type")
        if kind == "words":  # while you are still changing it
            try:
                rule = read(action.get("rule"))
                await send(words=rule.text(), known=rule.mark in self._shelf.tested()["newest"])
            except CollectorError as error:
                await send(unfinished=str(error))
        elif kind == "test":
            rule, newest = read(action.get("rule")), action.get("newest") is True
            period = period_from(action.get("period"))
            if period:  # a look at the newest days counts as one, however they were chosen
                newest = not period[1] or date.fromisoformat(period[1]) >= NEWEST
            tested = self._shelf.tested()
            if newest and rule.mark not in tested["older"]:
                about = f"Those dates reach into {NEWEST.year}, which is kept for a second check. "
                raise CollectorError(f"{about if period else ''}Test it on the older days first.")
            # An example that was found by a search has to beat the luck of that whole search.
            tried = EARLIER if rule.mark in SEARCHED else len({*tested["older"], rule.mark})

            async def tell(progress: dict) -> None:
                await send(progress=progress)

            await tell({})
            report = await self.tester.test(rule, newest, tried, tell, period)
            self._shelf.count(rule, "newest" if newest else "older")
            await send(report=report, words=rule.text(), **self._state())
        elif kind == "look":
            trade = {
                "day": str(date.fromisoformat(str(action.get("day")))),
                "side": int(action.get("side") == "put"),
                "option": int(action.get("option")),
                "wide": action.get("wide") is True,
            }

            async def quiet(_) -> None:
                pass

            await send(chart=await self.tester.look(trade, quiet))
        elif kind == "save":
            rule = self._shelf.save(read(action.get("rule")))
            await send(saved=rule.id, **self._state())
        elif kind == "remove":
            self._shelf.remove(str(action.get("id")))
            await send(**self._state())
        elif kind == "run":
            self._shelf.run(str(action.get("id")), action.get("on") is True)
            await send(**self._state())
        elif kind == "use" and self._choose:
            self._choose(str(action.get("id")))
            await send(used=str(action.get("id")))

    def close(self) -> None:
        self.tester.close()


def period_from(given) -> list[str | None] | None:
    """The first and last day to test, or None for the usual days."""
    if not given or not any(given):
        return None
    try:
        days = [date.fromisoformat(day) if day else None for day in given]
        first, last = days
    except (TypeError, ValueError):
        raise CollectorError("Write both dates in full, or leave them empty.") from None
    if first and last and first > last:
        raise CollectorError("The first date is after the last one.")
    return [str(day) if day else None for day in days]


async def alone(home: Path, ready, port: int = PORT, config=None) -> None:
    """The page without the rest of the app. With a `config`, the scanner is there too."""
    from .scanner import LIVE as SCANNER_LIVE
    from .scanner import ScannerPage, own_scanner
    from .server import page
    from .strategies import LIVE, StrategiesPage

    rules = RulesPage(home, can_scan=config is not None)
    strategies = StrategiesPage(home, rules.tester)
    scanner = own_scanner(config) if config else None
    pages = {LIVE: strategies} | ({SCANNER_LIVE: ScannerPage(scanner)} if scanner else {})

    async def talk(socket: ServerConnection) -> None:
        await pages.get(socket.request.path, rules).serve(socket)

    def answer(socket: ServerConnection, request: Request) -> Response | None:
        if request.path in (RULES_LIVE, LIVE, SCANNER_LIVE):
            return None
        if request.path == "/":
            request.path = "/rules"
        return page(socket, request)

    own = [f"http://{name}:{port}" for name in (HOST, "localhost")]
    try:
        async with serve(talk, HOST, port, process_request=answer, origins=own):
            ready(own[0])
            await (scanner.run() if scanner else asyncio.Event().wait())
    finally:
        rules.close()


def main(arguments: list[str] | None = None) -> int:
    from .cli import open_window

    parser = argparse.ArgumentParser(prog="my-rules", description="Make and test your own rules")
    parser.add_argument("--no-window", action="store_true", help="serve the page, do not open it")
    options = parser.parse_args(arguments)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("websockets").setLevel(logging.WARNING)
    try:
        config = collector_config.load()
        ready = (lambda url: None) if options.no_window else open_window
        asyncio.run(alone(config.home, ready, config=config))
    except CollectorError as error:
        print(f"\nStopped: {error}", file=sys.stderr)
    except OSError as error:
        print(
            f"\nStopped: {error}. If the rules page is already open, use that window "
            f"(http://{HOST}:{PORT}).",
            file=sys.stderr,
        )
    except KeyboardInterrupt:
        print("\nClosed.", file=sys.stderr)
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
