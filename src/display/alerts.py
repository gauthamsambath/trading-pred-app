"""Alerts: short messages when a rule trades by itself, or when the screen says BUY or SELL.

The open windows of the app show them as notifications of Windows, also while they are in the
background. With `phone`, they go to your phone too. They only tell. Nothing is bought or sold
because of them.
"""

import json
import logging
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from collector.config import CollectorError
from collector.files import Saver
from paper.fills import BUY

from .desk import Desk
from .phone import Phone
from .scanner import Scanner
from .strategies import Strategies
from .trial import Trial, Trials, results

log = logging.getLogger("display")

KEPT = 20  # the newest ones, for a window that was away
AGAIN_MS = 5 * 60_000  # a signal that flickers is told once in this time
KINDS = ("rules", "screen")


@dataclass(frozen=True)
class Alert:
    id: int
    title: str
    text: str
    time_ms: int


class Alerts:
    def __init__(
        self,
        desk: Desk,
        trials: Trials,
        file: Path | None = None,
        phone: Phone | None = None,
        strategies: Strategies | None = None,
        scanner: Scanner | None = None,
    ):
        """With a `file`, what you want to hear about is remembered when the app is closed."""
        self._phone, self._tellers = phone, [t for t in (strategies, scanner) if t]
        self._desk, self._trials, self._file = desk, trials, file
        self._saver = Saver()
        self.wants = {"rules": True, "screen": False}
        self.recent: list[Alert] = []
        self._fills: dict[str, int] = {}  # how many of each rule were told
        self._stopped: set[str] = set()
        self._shown: int | None = None  # how many signals of the screen were looked at
        self._told: dict[tuple, int] = {}
        if file and file.exists():
            try:
                saved = json.loads(file.read_text(encoding="utf-8"))
                self.wants = {kind: saved[kind] is True for kind in KINDS}
            except (ValueError, KeyError, TypeError):
                log.warning("%s could not be read, so alerts start as usual", file.name)

    def switch(self, kind, on) -> None:
        if kind == "phone" and self._phone and type(on) is bool:
            self._phone.switch(on)
            return
        if kind == "test" and self._phone:
            self._phone.test()
            return
        if kind not in KINDS or type(on) is not bool:
            raise CollectorError("That alert is not known.")
        self.wants[kind] = on
        if self._file:
            self._saver.save(self._file, self.wants)

    def update(self, now: datetime) -> None:
        """Call this after everything else. What happened before the app opened is not told."""
        self._saver.retry()
        for trial in self._trials.all:
            self._trial(trial, now)
        for teller in self._tellers:
            told, teller.news = teller.news, []
            for news in told:
                self._tell("rules", news.title, news.text, now, news.more)
        self._screen(now)

    def _tell(self, kind: str, title: str, text: str, now: datetime, more: str = "") -> None:
        """`more` is about your money, so it stays on this computer."""
        if not self.wants[kind]:
            return
        ms = int(now.timestamp() * 1000)
        id = max(ms, self.recent[-1].id + 1) if self.recent else ms  # also new after a restart
        self.recent = [*self.recent[1 - KEPT :], Alert(id, title, text + more, ms)]
        if self._phone:
            self._phone.send(title, text)

    def _trial(self, trial: Trial, now: datetime) -> None:
        id, name, fills = trial.rule.id, trial.rule.name, trial.account.fills
        if id not in self._fills:
            self._fills[id] = len(fills)
            if trial.stopped:
                self._stopped.add(id)
        made = results(fills) if len(fills) > self._fills[id] else []
        for fill, rupees in list(zip(fills, made, strict=False))[self._fills[id] :]:
            option = _option(fill.contract.side, fill.contract.strike)
            more = ""
            if fill.action == BUY:
                text = f"Bought {option} on paper at ₹{fill.price:,.2f}."
                more = f" {fill.lots} lot{'' if fill.lots == 1 else 's'}."
            else:
                text = f"Sold {option} on paper at ₹{fill.price:,.2f}."
                more = f" It made {'+' if rupees >= 0 else '−'}₹{abs(rupees):,.0f}."
            self._tell("rules", name, text, now, more)
        self._fills[id] = len(fills)
        if trial.stopped and id not in self._stopped:
            self._stopped.add(id)
            self._tell("rules", name, "Stopped for the day at the 10% loss limit.", now)

    def _screen(self, now: datetime) -> None:
        shown = self._desk.recommended.all
        if self._shown is None:
            self._shown = len(shown)
        ms = int(now.timestamp() * 1000)
        for signal in shown[self._shown :]:
            key = signal.index, signal.side, signal.action
            if signal.action not in ("buy", "sell") or ms - self._told.get(key, 0) < AGAIN_MS:
                continue
            self._told[key] = ms
            price = f" at about ₹{signal.price:,.2f}" if signal.price else ""
            option = _option(signal.side, signal.strike)
            text = f"{signal.action.upper()} {option}{price}."
            self._tell("screen", "The signal screen", text, now)
        self._shown = len(shown)

    def snapshot(self) -> dict:
        state = {"wants": self.wants, "recent": [asdict(alert) for alert in self.recent]}
        return state | ({"phone": self._phone.snapshot()} if self._phone else {})


def _option(side: str, strike: float | None) -> str:
    return f"{side} {strike:,.0f}" if strike else f"the {side}"
