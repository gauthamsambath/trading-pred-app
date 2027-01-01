"""Plays a past day through the same signal screen and paper account as a live day.

The screen and the account only ever see prices up to the replayed moment, and take the time from
here instead of the computer's clock. Trades go to the replay folder, apart from live ones. Those
you make by hand are also kept in `by-hand`, for the training engine to learn from.
"""

import asyncio
import logging
import random
import time
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from pathlib import Path

from collector.config import CollectorError
from collector.indexes import INDEXES
from collector.upstox.api import UpstoxApi
from display.auto import Auto
from display.board import Board
from display.chart import Chart
from display.desk import Desk
from display.guide import Choice, Guide
from display.models import MIXED, STRICT, TREND, Models, on_this_computer
from display.pair import pair_trials
from display.patterns import Patterns
from display.record import let_winners_run, paper_exits, trial_rules
from display.server import Screen
from display.trial import Trials
from engine import settings as engine_settings
from paper.account import Account
from paper.window import Window, depth_on

from .minutes import MinuteDay
from .notebook import Notebook, Played, versions
from .recorded import RecordedDay
from .shelf import FIRST_DAY, NoTrading, Shelf

log = logging.getLogger("replay")

PORT = 8771  # next to the live app, so both can be open
SPEEDS = (1, 2, 5, 10, 30, 60, 75)  # 75 plays 9:15 to 3:30 in five minutes
FASTEST = 300
STEP = 5  # the market is never moved by more than this many seconds at once
HELD_STEP = 1  # and by this many while an option is held or ordered, as a stop is watched live
BUSY_SECONDS = 0.35  # a slow computer plays a little slower, instead of freezing the screen
RANDOM_TRIES = 8
BY_HAND = 10  # the speed to start at when you do the trading
AGAIN_SECONDS = 300  # a signal that comes back sooner than this does not pause the day again
CHOICES = {
    "mixed": {"buy": MIXED, "sell": MIXED},
    "simple": {"buy": TREND, "sell": TREND},
    "trained": {"buy": "buy-a", "sell": "sell-a"},
    "strict": {"buy": STRICT, "sell": "sell-a"},
    "rules": {"buy": "buy-a", "sell": "sell-rules-1"},
}


class Player:
    def __init__(self, home: Path, folder: Path, shelf: Shelf, api: UpstoxApi | None = None,
                 models: Sequence[str] = (), by_hand: bool = False):  # fmt: skip
        """`api` is for the days before the replayed one, on the price chart.

        `models` are names in CHOICES. Auto mode then starts switched on with the first of them
        chosen, and a button plays the same day again with the next. With `by_hand` it stays off:
        the screen only shows signals.
        """
        self._api, self._models, self._signals_only = api, models, by_hand
        self.pauses = False  # whether a new signal pauses the day
        self._told: dict[tuple[str, str], float] = {}  # when each signal was last on
        self._next = list(models[1:])
        self.rounds: list[dict] = []  # how each finished round of this day ended
        self._home, self._folder, self.shelf = home, folder, shelf
        self.playing = self.loading = False
        self.speed = BY_HAND if by_hand else SPEEDS[-1] if models else SPEEDS[0]
        self.problem = ""
        self._task: asyncio.Task | None = None
        self.desk: Desk | None = None
        self.auto: Auto | None = None
        self.guide: Guide | None = None
        self.patterns: Patterns | None = None
        self.trials: Trials | None = None
        self._by_hand = folder.parent / "by-hand"
        self._played = Played(self._by_hand / "played.json")
        self._random = self._started = False
        self._versions = versions(home)
        self.notebook: Notebook | None = None

    # The day

    def start(self, past: MinuteDay | RecordedDay) -> None:
        """Begin at 9:15 with a fresh paper account."""
        if self.notebook:
            self.notebook.close()
        boards = []
        for name, index in INDEXES.items():
            settings = engine_settings.load(self._home, index)
            boards.append(Board(past.session, past.options[name], settings))
        earlier = self._earlier_rounds(past.day)
        folder = self._folder / str(past.day) / f"{datetime.now():%Y%m%d-%H%M%S-%f}"
        account = Account(folder, past.day, settings.capital, lambda c: depth_on(boards, c))
        window = Window(boards, account, mock=False, replay=True)
        journal = folder / "journal" / f"{past.day}.json"
        ride = let_winners_run(self._home)
        models = self._choose(on_this_computer(self._home, boards), boards)
        exits = paper_exits(self._home)
        desk = Desk(
            boards, False, journal, account, replay=True, ride=ride, exits=exits, models=models,
            record=lambda row: self.notebook.record(row, self.speed),
        )  # fmt: skip
        if not self.desk or past.day != self.past.day:
            self.rounds = []
        self.chart = Chart(desk, "Replay", self._api, live=False)
        self.past, self.boards, self.window, self.desk = past, boards, window, desk
        # The switches stay as they were when another day is opened, but not when the app is closed.
        self.auto = Auto(
            desk,
            window,
            on=self.auto.on if self.auto else bool(self._models) and not self._signals_only,
        )
        choice = self.guide.choice if self.guide else Choice(on=True)
        self.guide = Guide(desk, window, choice=choice)
        shown = self.patterns.on if self.patterns else True
        self.patterns = Patterns(desk, window, self._home / "data" / "history", on=shown)
        self.trials = None
        if trial_rules(self._home):
            self.trials = Trials(
                boards,
                folder / "trials",
                lambda c: depth_on(boards, c),
                more=pair_trials(self._home),
            )
        about = {
            "day": str(past.day),
            "random": self._random,
            "earlier_rounds": earlier,
            "seen_live": self.shelf.seen_live(past.day),
            "prices": {name: past.kind(name) for name in INDEXES},
            "versions": self._versions,
        }
        self.notebook = Notebook(self._by_hand, about, desk, account, past.session.start)
        self._second, self._started = 0.0, False
        self._told, self._signal = {}, ""
        self.playing, self.problem = False, ""
        self._show(None)
        self._decide()

    def _earlier_rounds(self, day: date) -> int:
        """Rounds from before they were counted left a folder if anything was traded."""
        traded = sum(1 for _ in (self._folder / str(day)).glob("*/"))
        return max(self._played.count(day), traded)

    def _choose(self, brains, boards) -> Models:
        """The models chosen on screen stay chosen when another day is opened."""
        if {"trained", "rules", "strict"} & {*self._models} and not brains:
            raise CollectorError("The trained models (pair.json) are not on this computer.")
        models = Models(brains, boards=boards, home=self._home)
        before = self.desk.models.chosen if self.desk else {}
        if not before and self._models:
            before = CHOICES[self._models[0]]
        for kind, value in before.items():
            models.choose(kind, value)
        return models

    @property
    def home(self) -> Path:
        return self._home

    @property
    def now(self) -> datetime:
        return self.past.session.start + timedelta(seconds=self._second)

    @property
    def _length(self) -> float:
        return (self.past.session.end - self.past.session.start).total_seconds()

    @property
    def over(self) -> bool:
        return self._second >= self._length

    def _show(self, before: datetime | None) -> None:
        now = self.now
        rows = self.past.rows(before, now)
        for board in self.boards:
            board.update(rows, now)
        self.window.update(now)

    def _decide(self) -> None:
        self.desk.update(self.now, shown_only=self._second % 60 != 0)
        self.auto.update(self.now)
        self.guide.update(self.now)
        self.patterns.update(self.now)
        if self.trials:
            self.trials.update(self.now)
        self.notebook.update(self.now, self.over)
        self._played.retry()
        self._tell()

    def _watch(self) -> None:
        """Between two decisions only the stop and the target matter."""
        self.desk.watch(self.now)
        self.auto.update(self.now)
        self.guide.update(self.now)

    def _tell(self) -> None:
        """Pause at a new signal, so that there is time to trade by hand."""
        acts = self.auto.on or self.window.account.waiting
        for action, side in () if acts else self.desk.signals:
            last = self._told.get((action, side))
            if (
                self.pauses
                and self.playing
                and (last is None or self._second - last > AGAIN_SECONDS)
            ):
                self.playing = False
                self.notebook.pause(self.now)
                self._signal = f"Paused at a signal: {action.upper()} the {side}."
            self._told[action, side] = self._second

    def move(self, seconds: float) -> None:
        """Play on by this much market time."""
        if not self._started:
            self._started = True
            self._played.add(self.past.day)
        until = min(self._second + seconds, self._length)
        deadline = time.monotonic() + BUSY_SECONDS
        was = self.playing
        while self._second < until and time.monotonic() < deadline and self.playing == was:
            before = self.now
            # Highs and lows are on whole multiples of both steps, so no speed can skip one.
            account = self.window.account
            step = HELD_STEP if account.holding or account.waiting else STEP
            self._second = min((self._second // step + 1) * step, until)
            self._show(before)
            # Signals take most of the work. They are decided when a minute ends, and a stop or
            # target matters only while something is held.
            if self._second % 60 == 0 or (
                self._second % STEP == 0 and (self.desk.position or self.window.account.holding)
            ):
                self._decide()
            elif self.window.account.holding:
                self._watch()
            elif self.trials and self.trials.holding:
                self.trials.update(self.now)
        if self.playing == was:
            self._decide()
        if self.over and self.playing:
            self.playing = False
            self._finish()

    def _finish(self) -> None:
        chosen, account = self.desk.models.chosen, self.window.account
        names = [self.desk.models.name(kind) for kind in chosen]
        self.rounds.append(
            {
                "buy": names[0],
                "sell": names[1],
                "auto": self.auto.on,
                "trades": len(self.desk.trades),
                "rupees": account.cash - account.opening,
            }
        )

    def _play_next(self) -> None:
        """The same day again with the next models, and a fresh account."""
        if not self._next:
            raise CollectorError("That button no longer applies.")
        for kind, value in CHOICES[self._next.pop(0)].items():
            self.desk.choose_model(kind, value)
        self.auto.switch(not self._signals_only)
        self.start(self.past)
        self.playing = True

    # The controls

    def act(self, action: dict) -> None:
        kind, value = action.get("do"), action.get("value")
        if kind == "speed":
            if type(value) not in (int, float) or not 1 <= value <= FASTEST:
                raise CollectorError(f"Choose a speed from 1 to {FASTEST}.")
            self.speed = value
        elif kind == "pause":
            self._pause()
        elif kind == "why":
            self.notebook.explain(value)
        elif self.loading:
            raise CollectorError("A day is still being opened.")
        elif kind == "play":
            self.notebook.resume()
            self.playing, self.problem, self._signal = not self.over, "", ""
        elif kind == "pauses":
            if type(value) is not bool:
                raise CollectorError("That can only be on or off.")
            self.pauses = value
        elif kind == "restart":
            self.start(self.past)
        elif kind == "next":
            self._play_next()
        elif kind == "random":
            self._open(self._random_day, by_chance=True)
        elif kind == "open":
            try:
                day = date.fromisoformat(value)
            except (TypeError, ValueError):
                raise CollectorError("Choose a day first.") from None
            self._open(lambda: self.shelf.load(day))
        else:
            raise CollectorError("That button no longer applies.")

    def _pause(self) -> None:
        if self.playing:
            self.notebook.pause(self.now)
        self.playing = False

    def _random_day(self) -> MinuteDay | RecordedDay:
        for _ in range(RANDOM_TRIES):
            back = random.randint(0, (self.shelf.last_day - FIRST_DAY).days)
            try:
                return self.shelf.load(self.shelf.last_day - timedelta(days=back))
            except NoTrading:
                continue
        raise CollectorError("No trading day was found. Try again.")

    def _open(self, load, by_chance: bool = False) -> None:
        self._pause()
        self.loading, self.problem = True, ""
        self._task = asyncio.create_task(self._load(load, by_chance))

    async def _load(self, load, by_chance: bool) -> None:
        try:
            past = await asyncio.to_thread(load)
            self._random = by_chance
            self.start(past)
        except CollectorError as error:
            self.problem = str(error)
        except Exception:
            log.exception("The day could not be opened")
            self.problem = "That day could not be opened. The black window shows why."
        finally:
            self.loading = False

    def snapshot(self, index: str) -> dict:
        day = self.past.day
        title = f"{day:%A} {day.day} {day:%B %Y}."
        if self.loading:
            text = "Opening the day. A new one takes up to half a minute."
        elif self.problem:
            text = self.problem
        elif self.over:
            text = "The day is over. Start it again, or open another one."
        elif self.window.account.waiting and not self.playing:
            text = "Paused. Your order fills when you press Play."
        elif self._signal and not self.playing:
            text = f"{self._signal} Trade it in the paper window or leave it, then press Play."
        else:
            text = self.past.about(index)
        return {
            "day": str(day),
            "first": str(FIRST_DAY),
            "last": str(self.shelf.last_day),
            "title": title,
            "text": text,
            "playing": self.playing,
            "loading": self.loading,
            "over": self.over,
            "pauses": self.pauses,
            "speed": self.speed,
            "speeds": SPEEDS,
            "fastest": FASTEST,
            "rounds": self.rounds,
            "why": self.notebook.snapshot(),
            "next": self._next[0] if self._next else None,
        }


class _Part:
    """The signal screen or the paper window of whichever day is open."""

    def __init__(self, player: Player, name: str):
        self._player, self._name = player, name

    @property
    def selling(self) -> bool:
        return self._player.window.selling

    def snapshot(self, now: datetime) -> dict:
        state = getattr(self._player, self._name).snapshot(now)
        index = state["index"]["id"] if self._name == "desk" else state["id"]
        return state | {"replay": self._player.snapshot(index)}

    def act(self, action: dict, now: datetime) -> None:
        if action.get("type") == "replay":
            self._player.act(action)
        else:
            player = self._player
            orders = len(player.window.account.orders)
            getattr(player, self._name).act(action, now)
            player.notebook.notice(orders, player.speed, player.playing, now)


class _Chart:
    """The chart of whichever day is open."""

    def __init__(self, player: Player):
        self._player = player

    def snapshot(self, now: datetime, symbol: str) -> dict:
        return self._player.chart.snapshot(now, symbol)

    async def bars(self, query: Mapping[str, str], now: datetime) -> dict:
        return await self._player.chart.bars(query, now)


class ReplayScreen(Screen):
    def __init__(self, player: Player, port: int = PORT):
        super().__init__(_Part(player, "desk"), _Part(player, "window"), port, None,
                         lambda: player.now, _Chart(player), home=player.home)  # fmt: skip
        self._player, self._last = player, time.monotonic()

    @property
    def _auto(self) -> Auto | None:
        return self._player.auto

    @property
    def _desk(self) -> Desk:
        return self._player.desk

    @property
    def _guide(self) -> Guide | None:
        return self._player.guide

    @property
    def _patterns(self) -> Patterns | None:
        return self._player.patterns

    @property
    def _trials(self) -> Trials | None:
        return self._player.trials

    def _update(self) -> None:
        real = time.monotonic()
        # After a pause, such as a sleeping laptop, the day goes on from where it was.
        passed, self._last = min(real - self._last, 1), real
        if self._player.playing:
            self._player.move(passed * self._player.speed)
