"""Keeps the trades you make by hand in a replay, so that the training engine can learn from them.

After you press Buy or Sell, the replay offers a few reasons to tap. The order never waits for
that, and it is fine not to answer. What the app was showing when you pressed is saved with it.

A day you have played before, or watched live, is not new to you. That is saved too, because a
trade made with hindsight looks better than it is. So are the signals you did not act on, and how
far you played, because a choice only means something next to what was passed up.
"""

import hashlib
import json
import logging
import subprocess
import time
from dataclasses import asdict, dataclass
from datetime import date, datetime
from math import isfinite
from pathlib import Path

from collector.config import CollectorError
from collector.files import Saver
from display.desk import SIDES, Desk
from display.pair import saved_pairs
from display.recommended import Recommended
from engine.features import VERSION as FEATURES
from paper.account import CANCELLED, Account, Order
from paper.fills import BUY, SELL, Fill

log = logging.getLogger("replay")

VERSION = 1  # goes up when the meaning of something saved changes
SAVE_SECONDS = 5  # how far you have played is not worth writing down more often
REASONS = {
    BUY: {
        "slowed": "The move slowed down",
        "broke": "Broke the high or low",
        "trend": "Going with the trend",
        "signal": "App’s signal",
        "against": "Against the signal",
        "feeling": "Just a feeling",
    },
    SELL: {
        "profit": "Enough profit",
        "loss": "Cut the loss",
        "slowed": "The move slowed down",
        "turned": "It turned against me",
        "signal": "App said sell",
        "feeling": "Just a feeling",
    },
}


class Played:
    """How often each day has been played."""

    def __init__(self, file: Path):
        self._file, self._saver = file, Saver()
        self._days: dict[str, int] = {}
        try:
            self._days = {str(k): int(v) for k, v in json.loads(file.read_text("utf-8")).items()}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, AttributeError):
            log.warning("%s could not be read, so it starts again", file.name)

    def count(self, day: date) -> int:
        return self._days.get(str(day), 0)

    def add(self, day: date) -> None:
        self._days[str(day)] = self.count(day) + 1
        self._saver.save(self._file, self._days)

    def retry(self) -> None:
        self._saver.retry()


def versions(home: Path) -> dict:
    """What the signals came from: the app itself, its inputs, and the trained models."""
    try:
        asked = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=home, capture_output=True, text=True, timeout=5
        )
        commit = asked.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        commit = None
    models = {}
    for letter, file in saved_pairs(home, "NIFTY").items():
        try:
            digest = hashlib.sha256(file.read_bytes()).hexdigest()[:12]
        except OSError:
            continue
        models[letter] = {"file": file.name, "digest": digest}
    return {"app": commit, "features": FEATURES, "saved_models": models}


def _clock() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


@dataclass
class Press:
    """One press of Buy or Sell by you."""

    order: Order
    pressed_at: str  # on the real clock; the order itself has the market's
    speed: float
    paused: bool
    cash: float
    seen: dict
    reason: str | None = None


class Notebook:
    """One round of one day. Nothing is written until you place an order in it."""

    def __init__(self, folder: Path, about: dict, desk: Desk, account: Account, start: datetime):
        self._desk, self._account = desk, account
        self.about = {"version": VERSION, "started": _clock(), **about}
        self._file = folder / about["day"] / f"{datetime.now():%Y%m%d-%H%M%S-%f}.json"
        self._from = self._now = start
        self._over = False
        self._presses: dict[int, Press] = {}  # by order number
        self._signals, self._extra = Recommended(), []
        self._pauses: list[dict] = []
        self._paused: float | None = None  # when the last pause began
        self._before: dict[str, float] = {}  # the balance before each fill
        self._saver, self._saved, self._saved_at = Saver(), (), 0.0

    # What you did

    def notice(self, orders_before: int, speed: float, playing: bool, now: datetime) -> None:
        """Call this after anything you pressed. It finds the order that came from it, if any."""
        for order in self._account.orders[orders_before:]:
            if not order.auto:
                self._presses[order.id] = Press(
                    order, _clock(), speed, not playing, self._account.cash, self._look(order, now)
                )
                self._save()

    def explain(self, value) -> None:
        """A tap on a reason. A second tap on the same one takes it back."""
        value = value if type(value) is dict else {}
        number, reason = value.get("order"), value.get("reason")
        press = self._presses.get(number) if type(number) is int else None
        if press is None or type(reason) is not str or reason not in REASONS[press.order.action]:
            raise CollectorError("That button no longer applies.")
        press.reason = None if press.reason == reason else reason
        self._save()

    def pause(self, now: datetime) -> None:
        self._paused = time.monotonic()
        self._pauses.append({"time_ms": _ms(now), "seconds": None})
        self._save()

    def resume(self) -> None:
        if self._paused is not None:
            self._pauses[-1]["seconds"] = round(time.monotonic() - self._paused, 1)
            self._paused = None

    def snapshot(self) -> dict | None:
        """The last order you placed, and the reasons to choose from."""
        press = self._presses[max(self._presses)] if self._presses else None
        if press is None or self._order(press).state == CANCELLED:
            return None
        option = press.order.contract
        return {
            "order": press.order.id,
            "action": press.order.action,
            "side": option.side,
            "strike": option.strike,
            "chosen": press.reason,
            "reasons": [{"id": k, "text": v} for k, v in REASONS[press.order.action].items()],
        }

    # What happened

    def record(self, row: dict, speed: float) -> None:
        """Takes the rows of the signal screen, for the signals it showed."""
        self._signals.add(row)
        for signal in self._signals.all[len(self._extra) :]:
            buying = signal.action == BUY
            said = self._desk.live[signal.index].said[signal.side] if buying else None
            chosen = self._desk.models.chosen["sell"]
            self._extra.append(
                {
                    "models": list(said) if buying else [chosen],
                    "on_screen": signal.index == self._desk.index,
                    "speed": speed,
                }
            )

    def update(self, now: datetime, over: bool) -> None:
        """Call this after the signal screen has taken over the newest trades."""
        self._saver.retry()
        self._now, self._over = now, over
        cash = self._account.cash
        for fill in reversed(self._account.fills[len(self._before) :]):
            value = fill.price * fill.lots * fill.contract.lot_size
            cash += fill.charges + (value if fill.action == BUY else -value)
            self._before[fill.id] = cash
        changed = (len(self._desk.trades), len(self._account.fills), over)
        if changed != self._saved or time.monotonic() - self._saved_at > SAVE_SECONDS:
            self._saved = changed
            self._save()

    def close(self) -> None:
        self._save()

    # What the app was showing

    def _look(self, order: Order, now: datetime) -> dict:
        option, desk = order.contract, self._desk
        live = desk.live[option.index]
        board, at = live.board, live.judged
        seen = {
            "spot": board.spot,
            "vix": board.vix,
            "models": dict(desk.models.chosen),
            "minute": at,  # the last finished one, which the inputs are from
            "inputs": {
                name: float(values[at]) if isfinite(values[at]) else None
                for name, values in (live.readings or {}).items()
                if 0 <= at < len(values)
            },
        }
        for side, number in SIDES.items():
            strike = board.strike(number)
            quote = board.quote(number, strike) if strike else None
            seen[side] = {
                "strike": strike,
                "shown": live.shown[side],
                "confidence": desk.trend_chance(option.index, side, now),
                "price": quote.price if quote else None,
                "said_buy": list(live.said[side]),
            }
        if order.action == BUY:
            wanted = [side for side in SIDES if live.shown[side] == "BUY"]
            seen["signal"] = (
                "none" if not wanted else "with" if option.side in wanted else "against"
            )
        return seen

    # Kept on disk

    def _save(self) -> None:
        self._saved_at = time.monotonic()
        if not self._presses:
            return
        trades = [self._trade(row) for row in self._desk.trades]
        played = {"from_ms": _ms(self._from), "until_ms": _ms(self._now), "finished": self._over}
        content = {
            **self.about,
            **played,
            "pauses": self._pauses,
            "orders": [self._written(press) for press in self._presses.values()],
            # A trade that auto mode bought and sold says nothing about how you trade.
            "trades": [t for t in trades if t["buy"]["by_hand"] or t["sell"]["by_hand"]],
            "signals": [
                {k: v for k, v in asdict(signal).items() if k != "app"} | extra
                for signal, extra in zip(self._signals.all, self._extra, strict=True)
            ],
        }
        self._saver.save(self._file, content)

    def _order(self, press: Press) -> Order:
        """The order as it is now; it changes when it is filled or cancelled."""
        return self._account.orders[press.order.id - 1]

    def _written(self, press: Press) -> dict:
        order = self._order(press)
        kept = ("id", "action", "lots", "limit", "state")
        return {
            **{name: getattr(order, name) for name in kept},
            **asdict(order.contract),
            "asked_ms": order.placed_ms,
            "pressed_at": press.pressed_at,
            "speed": press.speed,
            "paused": press.paused,
            "cash": press.cash,
            "reason": press.reason,
            "seen": press.seen,
        }

    def _trade(self, row: dict) -> dict:
        option = (row["index"], row["side"], row["strike"])
        bought = self._fill(BUY, row["bought_ms"], option)
        sold = self._fill(SELL, row["sold_ms"], option)
        return row | {
            "expiry": bought.contract.expiry,
            "lot_size": bought.contract.lot_size,
            "balance_before": self._before.get(bought.id),
            "buy": self._decision(bought),
            "sell": self._decision(sold),
        }

    def _fill(self, action: str, time_ms: int, option: tuple) -> Fill:
        return next(
            f
            for f in self._account.fills
            if (f.action, f.time_ms) == (action, time_ms)
            and (f.contract.index, f.contract.side, f.contract.strike) == option
        )

    def _decision(self, fill: Fill) -> dict:
        """Whether you made it, and which of your orders it was."""
        for number, press in self._presses.items():
            if (press.order.action, press.order.placed_ms) == (fill.action, fill.asked_ms):
                return {"by_hand": True, "order": number}
        return {"by_hand": False, "order": None}
