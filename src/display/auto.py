"""Auto mode: buys and sells in the paper account by itself, following the signal screen.

It adds no rules of its own. It buys when the screen says BUY on the index on screen, and sells
when the screen says SELL, so every loss limit on the screen holds here too. It is only ever given
the paper trading window, so it cannot reach a real account.
"""

import json
import logging
from datetime import datetime
from pathlib import Path

from collector.config import CollectorError
from paper.fills import BUY, SELL
from paper.window import Window

from .desk import PAPER, Desk

log = logging.getLogger("display")


class Auto:
    def __init__(self, desk: Desk, window: Window, file: Path | None = None, on: bool = False):
        """With a `file`, the switch is remembered when the app is closed."""
        self._desk, self._window, self._file = desk, window, file
        self.on = on
        self._tried = -1  # the minute of the last buy, so a failed one is not repeated at once
        self._problem = ""
        if file and file.exists():
            try:
                self.on = json.loads(file.read_text(encoding="utf-8"))["on"] is True
            except (ValueError, KeyError, TypeError):
                log.warning("%s could not be read, so auto mode starts switched off", file.name)

    def switch(self, on) -> None:
        if type(on) is not bool:
            raise CollectorError("Auto mode can only be on or off.")
        if on and self._desk.following != PAPER:
            self._desk.follow_app(PAPER)
        self.on, self._problem = on, ""
        if self._file:
            self._file.parent.mkdir(parents=True, exist_ok=True)
            temporary = self._file.with_suffix(".tmp")
            temporary.write_text(json.dumps({"on": on}), encoding="utf-8")
            temporary.replace(self._file)

    def update(self, now: datetime) -> None:
        """Call this straight after the signal screen has been updated."""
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
        account = self._window.account
        held, order = account.holding, account.waiting
        if not self._desk.should_sell_paper:
            self._problem = ""
            return
        if order and order.action == SELL and order.limit is None:
            return  # already on its way
        if order:
            # A limit order of yours is in the way, and the SELL cannot wait for its price.
            account.cancel(now, "Cancelled by auto mode, to sell now")
        option = held.contract
        self._window.trade(
            SELL, option.index, option.side, option.strike, held.lots, None, now, True
        )
        self._problem = ""

    def _buy(self, now: datetime) -> None:
        wanted = self._desk.paper_buy()
        if wanted is None:
            self._problem = ""
            return
        minute = int(now.timestamp() // 60)
        if minute == self._tried:
            return
        self._tried = minute
        self._window.trade(BUY, *wanted, None, now, True)
        self._problem = ""

    def snapshot(self, now: datetime) -> dict:
        return {"on": self.on, "text": self._text(now)}

    def _text(self, now: datetime) -> str:
        account = self._window.account
        if not self.on:
            if account.holding:
                return "Off. You sell what you hold yourself."
            return "Off. You make each paper trade yourself."
        if self._problem:
            return f"On, but the last order was not placed. {self._problem}"
        if account.waiting:
            return "On. An order is on its way."
        if account.holding:
            return "On. Holding, and it sells by itself when the screen says SELL."
        if self._desk.following != PAPER:
            return "On, but not buying while the screen follows Zerodha. Switch to Paper."
        name, blocked = self._desk.paper_outlook(now)
        if blocked:
            return f"On, but not buying {name} now. {blocked}"
        return f"On. Watching {name}, and it buys by itself when the screen says BUY."
