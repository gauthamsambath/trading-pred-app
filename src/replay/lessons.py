"""Did your own sells in the replay earn more than holding on?

Every sell you made by hand is compared with keeping the same option to the safety stop, or to
3:29 pm. Both are played on the same prices. A model should only learn from your sells once they
beat holding, so this comes before any training.
"""

import json
import logging
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import numpy as np

from collector import market
from collector.config import CollectorError
from collector.indexes import INDEXES
from display.desk import SIDES
from display.record import paper_exits
from display.trial import SELL_BAR
from engine import settings as engine_settings
from engine.costs import round_trip
from paper.account import DELAY_MS

from .notebook import VERSION
from .player import HELD_STEP
from .shelf import Shelf

log = logging.getLogger("replay")

ENOUGH = 110  # hand sells needed before a difference of a usual size can show
SURE = 2.0  # how many times its own uncertainty the difference has to be


@dataclass
class Sell:
    """One sale you made by hand, and what holding would have done."""

    day: date
    side: str
    strike: float
    bought: str
    sold: str
    yours: float  # rupees after charges
    held: float
    held_until: str
    stopped: bool  # whether holding ended at the stop
    reason: str | None
    fresh: bool  # a first round of a day you had not watched live
    real: bool  # whether the option prices are real

    @property
    def counts(self) -> bool:
        """With hindsight or invented prices, a sell looks better or worse than it is."""
        return self.fresh and self.real

    @property
    def gain(self) -> float:
        return self.yours - self.held


def rounds(folder: Path) -> Iterator[dict]:
    """Every round that was kept. A broken file is left out."""
    for file in sorted(folder.glob("????-??-??/*.json")):
        try:
            found = json.loads(file.read_text(encoding="utf-8"))
            if found["version"] != VERSION:
                raise ValueError("made by another version of the app")
            yield found
        except (OSError, ValueError, KeyError, TypeError) as error:
            log.warning("%s could not be used: %s", file.name, error)


def hold(past, trade: dict, stop_points: float) -> tuple[float, int, bool]:
    """The price, the second and whether it was the stop, had you kept this option.

    Like the app, it sees prices every second, and the order takes as long to reach the market.
    """
    start = past.session.start.timestamp()
    first = int((trade["bought_ms"] / 1000 - start) // HELD_STEP + 1) * HELD_STEP
    seconds = range(first, SELL_BAR * 60 + 1, HELD_STEP)
    if not seconds:
        raise ValueError("bought too late in the day to compare")
    bids = past.bids(trade["index"], SIDES[trade["side"]], trade["strike"], seconds)
    stop, last = max(trade["entry"] - stop_points, 0.05), None
    due = None  # the second at which the sale reaches the market
    for second, bid in zip(seconds, bids, strict=True):
        if bid is None:
            continue
        last = bid, second
        if due is not None and second >= due:
            return bid, second, True
        if due is None and bid <= stop:
            due = second + DELAY_MS / 1000
    if last is None:
        raise ValueError("no prices after the buy")
    return *last, due is not None


def _clock(past, second: float) -> str:
    return market.from_ms(int((past.session.start.timestamp() + second) * 1000)).strftime(
        "%H:%M:%S"
    )


def sells(home: Path, shelf: Shelf) -> list[Sell]:
    exits, found, days = paper_exits(home), [], {}
    stops = {
        name: exits[name].stop if name in exits else engine_settings.load(home, index).stop_points
        for name, index in INDEXES.items()
    }
    for played in rounds(home / "data" / "replay" / "by-hand"):
        day = date.fromisoformat(played["day"])
        for trade in played["trades"]:
            if not trade["sell"]["by_hand"]:
                continue
            try:
                past = days.get(day) or days.setdefault(day, shelf.load(day))
                price, second, stopped = hold(past, trade, stops[trade["index"]])
            except (CollectorError, ValueError, KeyError, StopIteration) as error:
                log.warning("A sell on %s could not be compared: %s", day, error)
                continue
            units = trade["lots"] * trade["lot_size"]
            paid = trade["entry"]
            order = next(o for o in played["orders"] if o["id"] == trade["sell"]["order"])
            kind = played["prices"][trade["index"]]
            start = past.session.start.timestamp()
            found.append(
                Sell(
                    day,
                    trade["side"],
                    trade["strike"],
                    _clock(past, trade["bought_ms"] / 1000 - start),
                    _clock(past, trade["sold_ms"] / 1000 - start),
                    trade["rupees"],
                    float((price - paid) * units - round_trip(paid, price, units)),
                    _clock(past, second),
                    stopped,
                    order["reason"],
                    not played["earlier_rounds"] and not played["seen_live"],
                    # A day can be made again with real prices after it was played.
                    kind != "estimated" and past.kind(trade["index"]) == kind,
                )
            )
    return found


def verdict(found: Sequence[Sell]) -> str:
    """Trades of one day move together, so the days are what is counted."""
    days: dict[date, float] = {}
    for sell in found:
        days[sell.day] = days.get(sell.day, 0.0) + sell.gain
    gains = np.array(list(days.values()))
    spread = gains.std(ddof=1) if len(gains) > 1 else 0.0
    sure = gains.mean() / spread * len(gains) ** 0.5 if spread else 0.0
    if len(found) < ENOUGH:
        return f"Too early to say: {len(found)} of about {ENOUGH} sells."
    if sure >= SURE:
        return f"Your sells beat holding (certainty {sure:.1f}, needs {SURE:.0f}). Train on them."
    if sure <= -SURE:
        return f"Holding beat your sells (certainty {sure:.1f}). Do not train on them."
    return f"No clear difference yet (certainty {sure:.1f}, needs {SURE:.0f})."


def report(home: Path, shelf: Shelf) -> str:
    found = sells(home, shelf)
    if not found:
        return "No sells made by hand in the replay yet."
    lines = [
        "Rupees after charges. Holding means to the safety stop, or to 3:29 pm.",
        "",
        "day         option        bought    sold         yours   holding  until     reason",
    ]
    for s in found:
        mark = "" if s.counts else "  (not counted)"
        lines.append(
            f"{s.day}  {s.strike:>6.0f} {s.side:<5} {s.bought}  {s.sold}  {s.yours:>+8,.0f}  "
            f"{s.held:>+8,.0f}  {s.held_until}  {s.reason or '-'}{mark}"
        )
    counted = [s for s in found if s.counts]
    if len(counted) < len(found):
        lines += [
            "",
            f"{len(found) - len(counted)} not counted: a day you knew already, or option prices "
            "that were estimated.",
        ]
    lines.append("")
    if counted:
        yours, held = sum(s.yours for s in counted), sum(s.held for s in counted)
        better = sum(s.gain > 0 for s in counted)
        lines += [
            f"Your sells: {yours:+,.0f}. Holding the same buys: {held:+,.0f}. "
            f"You did better in {better} of {len(counted)}.",
        ]
    lines.append(verdict(counted))
    return "\n".join(lines)
