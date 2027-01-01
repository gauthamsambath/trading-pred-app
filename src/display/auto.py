"""Auto mode: buys and sells in the paper account by itself, following the signal screen.

It adds no rules of its own. It buys when the screen says BUY on the index on screen, and sells when
the screen says SELL. Which models say so is chosen in `models`, and every loss limit on the screen
holds here too. Auto mode is only ever given the paper trading window, so it cannot reach a real
account.
"""

import json
import logging
from datetime import datetime
from pathlib import Path

from collector.config import CollectorError
from collector.files import Saver
from paper.fills import BUY
from paper.window import Window

from .desk import PAPER, Desk

log = logging.getLogger("display")


class Auto:
    def __init__(self, desk: Desk, window: Window, file: Path | None = None, on: bool = False):
        """With a `file`, the switch is remembered when the app is closed."""
        self._desk, self._window, self._file = desk, window, file
        self.on = on
        self._saver = Saver()
        self._tried = -1  # the minute of the last buy, so a failed one is not repeated at once
        self._problem = ""
        self._waits = ""  # why it lets a BUY pass
        if file and file.exists():
            try:
                self.on = json.loads(file.read_text(encoding="utf-8"))["on"] is True
            except (ValueError, KeyError, TypeError):
                log.warning("%s could not be read, so auto mode starts switched off", file.name)
        desk.hands_free = self.on

    def switch(self, on) -> None:
        if type(on) is not bool:
            raise CollectorError("Auto mode can only be on or off.")
        if on and self._desk.following != PAPER:
            self._desk.follow_app(PAPER)
        self.on = self._desk.hands_free = on
        self._problem = self._waits = ""
        if self._file:
            self._saver.save(self._file, {"on": on})

    def update(self, now: datetime) -> None:
        """Call this straight after the signal screen has been updated."""
        self._saver.retry()
        if not self.on:
            return
        try:
            if self._window.account.holding:
                self._sell(now)
            elif not self._window.account.waiting:
                self._buy(now)
        except CollectorError as error:
            self._problem = str(error)

    def _sell(self, now: datetime) -> None:
        if seller := self._desk.paper_seller:
            self._window.sell_held(now, auto=True, by=f"auto mode, {seller}")
        self._problem = ""

    def _buy(self, now: datetime) -> None:
        wanted = self._desk.paper_buy()
        self._waits = self._desk.paper_no_room(*wanted) if wanted else ""
        if self._waits:
            return
        if wanted is None:
            self._problem = ""
            return
        minute = int(now.timestamp() // 60)
        if minute == self._tried:
            return
        self._tried = minute
        by = f"auto mode, {self._desk.paper_buyer(wanted[1])}"
        self._window.trade(BUY, *wanted, None, now, True, by)
        self._problem = ""

    def snapshot(self, now: datetime) -> dict:
        return {"on": self.on, "text": self._text(now)}

    def _text(self, now: datetime) -> str:
        account = self._window.account
        if not self.on:
            if account.holding:
                if self._desk.paper_sells_at_once():
                    return "Off. The stop sells at once. Any earlier sale is yours."
                return "Off. You sell what you hold yourself."
            return "Off. You make each paper trade yourself."
        if self._problem:
            return f"On, but the last order was not placed. {self._problem}"
        if account.waiting:
            return "On. An order is on its way."
        if account.holding:
            name = self._desk.models.name("sell")
            return f"On. Holding, and it sells by itself when {name} or a safety rule says so."
        if self._desk.following != PAPER:
            return "On, but not buying while the screen follows Zerodha. Switch to Paper."
        if self._waits:
            return f"On, but not buying. {self._waits}"
        name, blocked = self._desk.paper_outlook(now)
        if blocked:
            return f"On, but not buying {name} now. {blocked}"
        model = self._desk.models.name("buy")
        return f"On. Watching {name}, and it buys by itself when {model} says so."
