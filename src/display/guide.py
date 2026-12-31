"""The after-buy guide: follows a paper trade after it is bought, and says when to sell.

It only ever sells. It may move the stop closer to the price, never further away. In suggestion
mode it only speaks; in full control it also places the sale, in the paper account. Auto mode
places the sale too, whatever the guide's mode is. Where config.toml gives a paper trade its own
stop and target, touching one sells it at once, in every mode and with the guide off.

The rules here are the "simple trend" choice for selling. When a trained model is chosen instead,
that decides and the guide shows what it says. The suggestions to exit are shown either way.

What past Nifty 50 days say, on 2022 to 2024 and then 2025 to 2026, one lot, after charges, with
estimated option prices and the screen's own BUY signals:

    hold until the stop or 3:10 pm                +79,000   -35,000
    stop moves to the price paid, `protect`       +61,000   -26,000   always used
    sell when the trend turns, `early`            -63,000  -126,000   only if switched on

Two later tests, corrected for real options losing value faster, disagree on whether `protect` is
better or worse than holding. Treat them as equal.

Trailing the best price, and selling once a gain stalls or half of it is gone, lost more too.
"""

import json
import logging
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from math import isfinite, sqrt
from pathlib import Path

import numpy as np

from collector.config import CollectorError
from collector.files import Saver
from paper.window import Window

log = logging.getLogger("display")

AGAINST = 0.25  # the trend counts as with or against a trade from here
STRONG = 1.0
AHEAD = 30  # minutes the guide looks ahead
SESSION_MINUTES = 252 * 375  # in a year, as in engine.features
# How far an option near the money still rose within half an hour, by trend at that moment: half
# of the time at least the first number, one time in four the second. As shares of the index move
# that its volatility suggests. From 277,000 moments on 1,227 Nifty 50 days, January 2022 to
# December 2026, with estimated option prices. 2025 and 2026 alone, and Bank Nifty, give nearly
# the same.
REACH = [
    (-STRONG, 0.23, 0.42),
    (-AGAINST, 0.17, 0.32),
    (AGAINST, 0.16, 0.29),
    (STRONG, 0.18, 0.34),
    (float("inf"), 0.25, 0.48),
]
# Minutes without a better price before it suggests to leave. Of seven signs tried on 936 real days,
# this one cost the least. None of them earned anything: see the README.
STALLED = 10
CANDLE = 5  # minutes in the candles that patterns are looked for in


@dataclass(frozen=True)
class Choice:
    """The switches. `early` also sells when the trend turns against the trade."""

    on: bool = False
    full: bool = False
    early: bool = False


def reach(
    trend: float, spot: float, volatility: float, minutes: float
) -> tuple[float, float] | None:
    """Option points it may still rise: the usual rise, and a good one that comes one in four."""
    minutes = min(minutes, AHEAD)
    if minutes < 1 or not isfinite(volatility):
        return None
    usual, good = next((u, g) for below, u, g in REACH if trend <= below)
    move = spot * volatility * sqrt(minutes / SESSION_MINUTES)
    return usual * move, good * move


def trend_words(trend: float | None) -> tuple[int, str]:
    if trend is None:
        return 0, "Not known yet"
    if abs(trend) < AGAINST:
        return 0, "No clear direction"
    strong = "Strongly " if abs(trend) >= STRONG else ""
    text = f"{strong}{'with' if trend > 0 else 'against'} you"
    return (1 if trend > 0 else -1), text[0].upper() + text[1:]


def turned(trends: list[float | None]) -> bool:
    """`trends` are those of the last two finished minutes, seen from the side that is held."""
    return len(trends) == 2 and all(t is not None and t <= -AGAINST for t in trends)


def candle_signs(minutes: np.ndarray, way: int) -> list[dict]:
    """Well-known patterns in the index's last five-minute candles. `way` is 1 for a call.

    On past days none of them said anything about the next 15 minutes, so they are only shown.
    """
    count = len(minutes) // CANDLE
    if count < 3 or not np.isfinite(minutes[-3 * CANDLE :]).all():
        return []
    last = minutes[-3 * CANDLE :].reshape(3, CANDLE, 4)
    first, high, low, close = (
        last[:, 0, 0], last[:, :, 1].max(1), last[:, :, 2].min(1), last[:, -1, 3],
    )  # fmt: skip
    if way < 0:  # turned upside down, so that up always helps the trade
        first, high, low, close = -first, -low, -high, -close
    up, down = ("up", "down") if way > 0 else ("down", "up")
    highs, lows = ("highs", "lows") if way > 0 else ("lows", "highs")
    falling, rising = ("lower", "higher") if way > 0 else ("higher", "lower")
    found = []
    (before_open, now_open), (before, now) = first[1:], close[1:]
    if now < now_open and before > before_open and now <= before_open and now_open >= before:
        found.append((-1, f"The last candle went {down} and swallowed the one before it"))
    elif now > now_open and before < before_open and now >= before_open and now_open <= before:
        found.append((1, f"The last candle went {up} and swallowed the one before it"))
    size = high[2] - low[2]
    if size > 0 and high[2] - max(now_open, now) >= 0.6 * size:
        found.append((-1, f"The index was pushed back after going {up}"))
    elif size > 0 and min(now_open, now) - low[2] >= 0.6 * size:
        found.append((1, f"The index recovered after going {down}"))
    if high[0] > high[1] > high[2]:
        found.append((-1, f"Each candle made {falling} {highs}"))
    elif low[0] < low[1] < low[2]:
        found.append((1, f"Each candle made {rising} {lows}"))
    return [{"way": w, "text": text} for w, text in found]


class Guide:
    """The guide's switches, and its hands: in full control it sells in the paper account.

    It is only ever given the paper trading window, so it cannot reach a real account.
    """

    def __init__(self, desk, window: Window, file: Path | None = None, choice: Choice = Choice()):
        """With a `file`, the switches are remembered when the app is closed."""
        self._desk, self._window, self._file = desk, window, file
        self._saver = Saver()
        self._problem = ""
        desk.guide = choice
        if file and file.exists():
            try:
                saved = json.loads(file.read_text(encoding="utf-8"))
                desk.guide = Choice(**{name: saved[name] is True for name in asdict(choice)})
            except (ValueError, KeyError, TypeError):
                log.warning("%s could not be read, so the guide starts as usual", file.name)

    @property
    def choice(self) -> Choice:
        return self._desk.guide

    def switch(self, name, value) -> None:
        if name not in asdict(self.choice) or type(value) is not bool:
            raise CollectorError("That is not one of the guide’s switches.")
        self._desk.guide = replace(self.choice, **{name: value})
        self._problem = ""
        if self._file:
            self._saver.save(self._file, asdict(self.choice))

    def update(self, now: datetime) -> None:
        """Call this straight after the signal screen has been updated."""
        self._saver.retry()
        self._problem = ""
        if not self._window.account.holding:
            return
        by = ""
        if touched := self._desk.paper_must_sell:
            by = f"the app, at the {touched}"
        elif self.choice.on and self.choice.full and (seller := self._desk.paper_seller):
            by = f"the after-buy guide, {seller}"
        if by:
            try:
                self._window.sell_held(now, auto=True, by=by)
            except CollectorError as error:
                self._problem = str(error)

    def snapshot(self) -> dict:
        return asdict(self.choice) | {"text": self._text()}

    def _text(self) -> str:
        choice = self.choice
        if self._desk.hands_free:
            return "Auto mode is on, so it sells by itself, on paper only."
        if self._problem:
            return f"The sale was not placed. {self._problem}"
        levels = " The stop and the target still sell at once."
        levels = levels if self._desk.paper_sells_at_once() else ""
        if not choice.on:
            if levels:
                return f"Off, so there are no exit suggestions.{levels}"
            return "Off. After a buy, the screen only watches the first stop and the close."
        if not choice.full:
            says = "It tells you when to exit, and you press the button."
            return f"{says}{levels} Not proven to beat holding."
        return "It sells by itself, on paper only. Not proven to beat holding."
