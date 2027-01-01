"""Chart patterns: names the one in the index now, what the books say about it, and the trend.

It has a switch, and while that is on it is there before and after a buy, whether anything is
recommended or not. Without an open paper trade it only
informs. With one, a complete pattern against the trade suggests selling, and one that helps it
suggests holding. You follow a suggestion to sell or ignore it. It never sells by itself, never
says buy, and is not part of auto mode, the after-buy guide or Mixed.

On past days most patterns were right about half of the time, and selling on them did not beat
holding. So each one is shown with its own record, from `engine.patterns`.
"""

import json
import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path

import numpy as np

from collector.config import CollectorError
from collector.files import Saver
from collector.indexes import Index
from engine.patterns import AHEAD, CANDLE, FORMS, Pattern, day_before, find, records, sure
from paper.window import Window

from . import practice
from .desk import PAPER, SIDES, Desk, Live, Position
from .guide import AGAINST, STRONG

log = logging.getLogger("display")

LASTS = AHEAD  # minutes a complete pattern counts, the same as its record was measured over
SHAPES = ("head", "triple", "double", "rectangle", "triangle", "wedge", "channel")
SHOWN = 24  # five-minute candles drawn at least, when the day has that many
MOST = 75
FEW = 100  # below this many past cases, the record says little
CAUTION = (
    "In tests on past days, selling whenever a pattern went against the trade did not beat holding."
)
NAMES = {
    ("double", 1): "Double bottom",
    ("double", -1): "Double top",
    ("triple", 1): "Triple bottom",
    ("triple", -1): "Triple top",
    ("head", 1): "Upside-down head and shoulders",
    ("head", -1): "Head and shoulders",
    ("flag", 1): "Bull flag",
    ("flag", -1): "Bear flag",
    ("level_break", 1): "Break above a level",
    ("level_break", -1): "Break below a level",
    ("level_bounce", 1): "Bounce up from a level",
    ("level_bounce", -1): "Turned back at a level",
    ("yesterday_break", 1): "Break above yesterday’s high",
    ("yesterday_break", -1): "Break below yesterday’s low",
    ("opening_break", 1): "Break above the first half hour",
    ("opening_break", -1): "Break below the first half hour",
}


def name_of(pattern: Pattern) -> str:
    if name := NAMES.get((pattern.kind, pattern.way)):
        return name
    form = "" if pattern.form == "flat" else f"{pattern.form} "
    return f"{form}{pattern.kind}".capitalize()


def began(pattern: Pattern) -> int | None:
    """The minute of its first turn, or None for a break that has no shape before it."""
    if pattern.kind == "opening_break":
        return 0
    return min((minute for minute, _ in pattern.points), default=None)


def number(price: float) -> str:
    return f"{price:,.0f}"


def story(p: Pattern, index: str) -> str:
    """What the price did to make this pattern."""
    prices, way = [price for _, price in p.points], p.way
    if p.kind in ("double", "triple"):
        times = "twice" if p.kind == "double" else "three times"
        end = "highs" if way < 0 else "lows"
        text = f"{index} turned {times} at nearly the same {end[:-1]}, around {number(prices[-1])}"
        gap = "low" if way < 0 else "high"
        line = f"the {gap} between them, {number(p.broken.at(p.minute))}"
    elif p.kind == "head":
        what = ("highs", "higher") if way < 0 else ("lows", "lower")
        text = (
            f"{index} made three {what[0]}, and the middle one, {number(prices[2])}, "
            f"was {what[1]} than its two shoulders"
        )
        line = f"the neckline, about {number(p.broken.at(p.minute))}"
    elif p.kind in ("rectangle", "triangle", "wedge", "channel"):
        how = {
            "flat": "moved sideways between two level lines",
            "ascending": "kept meeting the same high while its lows rose",
            "descending": "kept meeting the same low while its highs fell",
            "symmetrical": "swung in a range that kept getting narrower",
            "rising": "climbed between two rising lines",
            "falling": "slid between two falling lines",
        }[p.form]
        if p.kind == "wedge":
            how += " that come together"
        text = f"{index} {how}"
        line = ""
    elif p.kind == "flag":
        rose = "rose" if way > 0 else "fell"
        return (
            f"{index} {rose} fast from {number(prices[0])} to {number(prices[1])}, rested, and "
            f"then closed {'above' if way > 0 else 'below'} that rest."
        )
    elif p.kind in ("level_break", "level_bounce"):
        level, times = number(p.broken.price), len(prices)
        if p.kind == "level_bounce":
            side = "up from" if way > 0 else "down from"
            return f"{index} turned {side} a level near {level}. It has turned there {times} times."
        side = "above" if way > 0 else "below"
        return (
            f"{index} closed {side} a level near {level}, where it had turned {times} times today."
        )
    else:
        level = number(p.broken.price)
        what = "yesterday’s" if p.kind == "yesterday_break" else "the first half hour’s"
        end = ("above", "high") if way > 0 else ("below", "low")
        return f"{index} closed {end[0]} {what} {end[1]}, {level}, for the first time today."
    if p.forming:
        return f"{text}. It is still inside the pattern."
    side = "above" if way > 0 else "below"
    line = line or f"the {'upper' if way > 0 else 'lower'} line, about " + number(
        p.broken.at(p.minute)
    )
    return f"{text}. Then it closed {side} {line}."


def expects(p: Pattern, minute: int) -> str:
    """What the books say comes next."""
    if not p.forming:
        aim = f", to about {number(p.aim)}" if p.aim else ""
        return f"The books expect a {'rise' if p.way > 0 else 'fall'} from here{aim}."
    low, high = number(p.lower.at(minute)), number(p.upper.at(minute))
    if p.way < 0:
        return f"The books expect a fall if a five-minute candle closes below {low}."
    if p.way > 0:
        return f"The books expect a rise if a five-minute candle closes above {high}."
    return (
        "The books wait for a five-minute candle to close outside it: above "
        f"{high} for a rise, below {low} for a fall."
    )


def record(p: Pattern, index: Index, known: dict) -> dict:
    """How this pattern did on past days of the same index."""
    years = f"{known['from'][:4]} to {known['to'][:4]}"
    if p.forming:
        r = known["forming"].get(f"{p.record_name}-{p.form}")
        if not r:
            return {"text": "This has no past record.", "verdict": ""}
        up, down = (round(100 * r[way] / r["times"]) for way in ("up", "down"))
        text = (
            f"Of {r['times']:,} like this from {years}, {up}% broke up and {down}% broke down "
            f"within {FORMS} minutes."
        )
        return {"text": text, "verdict": ""}
    r = known["complete"].get(p.record_name)
    if not r:
        return {"text": "This has no past record.", "verdict": ""}
    share, times = round(100 * r["right"] / r["times"]), r["times"]
    text = (
        f"From {years}, {index.name} had moved the way the books say after {AHEAD} minutes in "
        f"{share}% of {times:,} cases."
    )
    tells = sure(r["right"], times)
    if times < FEW:
        verdict = "Too few cases to trust."
    elif tells > 0:
        verdict = "A little better than a coin toss."
    elif tells < 0:
        verdict = "Worse than a coin toss."
    else:
        verdict = "No better than a coin toss."
    return {"text": text, "verdict": verdict}


@lru_cache(maxsize=8)
def _yesterday(history: Path, index: str, day) -> np.ndarray | None:
    try:
        return day_before(history, index, day)
    except (OSError, ValueError) as error:
        log.warning("Yesterday’s prices could not be read (%s)", type(error).__name__)
        return None


class Patterns:
    def __init__(self, desk: Desk, window: Window, history: Path | None = None,
                 note: Callable[[dict], None] | None = None, file: Path | None = None,
                 on: bool = True):  # fmt: skip
        """`history` holds earlier days. Without yesterday it starts about half an hour later.
        `note` keeps what was suggested and what you did, for training. With a `file`,
        the switch is remembered when the app is closed."""
        self.on, self._file, self._saver = on, file, Saver()
        if file and file.exists():
            try:
                self.on = json.loads(file.read_text(encoding="utf-8"))["on"] is True
            except (ValueError, KeyError, TypeError):
                log.warning("%s could not be read, so chart patterns start switched on", file.name)
        self._desk, self._window, self._history = desk, window, history
        self._note = note or (lambda row: None)
        self._records = records()
        self._found: tuple[tuple[str, int], list[Pattern]] | None = None
        self._ignored: set[tuple[int, str]] = set()
        self._told: tuple[str, int, str] | None = None

    @property
    def _held(self) -> Position | None:
        """The open paper trade, if the screen follows Paper."""
        return self._desk.position if self._desk.following == PAPER else None

    @property
    def _live(self) -> Live:
        """The index on screen. While an option is held it is always that option's."""
        return self._desk.live[self._desk.index]

    def _all(self, now: datetime) -> tuple[list[Pattern], int]:
        """Everything found up to the last finished five-minute candle, and its last minute."""
        board = self._live.board
        done = max(board.bar(now), 0) // CANDLE * CANDLE
        key = board.index.id, done
        if self._found is None or self._found[0] != key:
            before = None
            if self._history:
                before = _yesterday(self._history, board.index.id, board.session.day)
            self._found = key, find(board.minutes(done), before)
        return self._found[1], done - 1

    def _current(self, now: datetime) -> list[Pattern]:
        """The pattern to show first, and then the others that count now."""
        found, last = self._all(now)
        closes = self._live.board.closes[: last + 1]
        complete = [
            p for p in found
            if not p.forming and last - p.minute < LASTS and not p.failed(closes)
        ]  # fmt: skip
        forming = [p for p in found if p.forming and self._still(p, found, closes, last)]

        def first(p: Pattern) -> tuple:
            """Real shapes come before levels, then the newest, the larger and the rarer."""
            shape = SHAPES.index(p.kind) if p.kind in SHAPES else len(SHAPES)
            return p.kind not in SHAPES, -p.minute, p.size == "small", shape

        result, seen = [], set()
        for p in sorted(complete, key=first) + sorted(forming, key=first):
            if (what := (p.kind, p.way)) not in seen:  # small and large can be the same one
                seen.add(what)
                result.append(p)
        return result

    @staticmethod
    def _still(p: Pattern, found: list[Pattern], closes: np.ndarray, last: int) -> bool:
        """A forming pattern counts until a candle closes outside it, a newer one of its size
        takes its place, or the hour in which its record was measured is over."""
        if last - p.minute >= FORMS:
            return False
        later = [o for o in found if o.size == p.size and o.forming and o.minute > p.minute]
        inside = (
            p.lower.at(m) <= closes[m] <= p.upper.at(m) for m in range(p.minute, last + 1, CANDLE)
        )
        return not later and all(inside)

    @staticmethod
    def _suggests(p: Pattern, held: Position | None) -> str:
        """sell or hold for an open trade, up or down without one, or watch while it forms."""
        if p.forming:
            return "watch"
        if not held:
            return "up" if p.way > 0 else "down"
        return "hold" if p.way == (1 if held.side == "call" else -1) else "sell"

    def update(self, now: datetime) -> None:
        """Call this after the signal screen has been updated. It keeps each new suggestion."""
        self._saver.retry()
        if not self.on:
            return
        held, current = self._held, self._current(now)
        bought = held.bought_ms if held else 0
        if current and self._told != (told := (self._desk.index, bought, current[0].key)):
            self._told = told
            self._keep("shown", current[0], held, now)

    def _keep(self, did: str, p: Pattern, held: Position | None, now: datetime) -> None:
        board = self._live.board
        quote = board.quote(SIDES[held.side], held.strike) if held else None
        self._note(
            {
                "type": "pattern",
                "did": did,
                "time_ms": int(now.timestamp() * 1000),
                "bar": board.bar(now),
                "index": board.index.id,
                "side": held.side if held else None,
                "strike": held.strike if held else None,
                "bought_ms": held.bought_ms if held else None,
                "entry": held.entry if held else None,
                "bid": quote.sell_at if quote else None,
                "spot": board.spot,
                "pattern": p.key,
                "name": name_of(p),
                "way": p.way,
                "from_bar": began(p),
                "to_bar": None if p.forming else p.minute,
                "suggests": self._suggests(p, held),
            }
        )

    def switch(self, on) -> None:
        if type(on) is not bool:
            raise CollectorError("Chart patterns can only be on or off.")
        self.on = on
        if self._file:
            self._saver.save(self._file, {"on": on})

    def act(self, action: dict, now: datetime) -> None:
        """Follow the suggestion to sell, or ignore it. Or turn the whole section on or off."""
        if action.get("do") == "switch":
            self.switch(action.get("value"))
            return
        if not self.on:
            raise CollectorError("Chart patterns are switched off.")
        held, did = self._held, action.get("do")
        current = self._current(now) if held else []
        if did not in ("follow", "ignore") or not current:
            raise CollectorError("That suggestion no longer applies.")
        p = current[0]
        if p.key != action.get("id") or self._suggests(p, held) != "sell":
            raise CollectorError("The pattern has changed, so nothing was done. Look again.")
        if did == "follow":
            self._window.sell_held(now)
        else:
            self._ignored.add((held.bought_ms, p.key))
        self._keep("followed" if did == "follow" else "ignored", p, held, now)

    def _trend(self, now: datetime) -> dict:
        """Where the index has been going, in words."""
        readings, bar = self._live.readings, self._live.board.bar(now)
        value = None
        if readings is not None and 0 <= bar < len(readings["vix"]):
            value = practice.trend(readings, bar)
        if value is None:
            return {"way": 0, "text": "Not known yet", "reasons": "It needs about five minutes."}
        reasons = [r["text"] for r in practice.reasons(readings, bar, 1)]
        reasons = "; ".join([reasons[0], *(t[0].lower() + t[1:] for t in reasons[1:])])
        if abs(value) < AGAINST:
            return {"way": 0, "text": "No clear direction", "reasons": f"{reasons}."}
        way = 1 if value > 0 else -1
        word = "up" if way > 0 else "down"
        text = f"Strongly {word}" if abs(value) >= STRONG else word.capitalize()
        return {"way": way, "text": text, "reasons": f"{reasons}."}

    def snapshot(self, now: datetime) -> dict:
        if not self.on:
            return {"on": False}
        held, board = self._held, self._live.board
        current, last = self._current(now), self._all(now)[1]
        state = {
            "on": True,
            "name": "No clear pattern now",
            "suggests": "",
            "index": board.index.name,
            "trend": self._trend(now),
        }
        if not current:
            text = (
                "Nothing in the index’s five-minute candles looks like a pattern from the books. "
                "It looks again when each candle ends."
            )
            return state | {"story": text}
        p, others = current[0], current[1:]
        suggests, trade = self._suggests(p, held), f"your {held.side}" if held else ""
        advice = {
            "sell": f"By the book, sell. This pattern is against {trade}.",
            "hold": f"By the book, hold. This pattern helps {trade}.",
            "up": "By the book, this points up. It is not a signal to buy.",
            "down": "By the book, this points down. It is not a signal to buy.",
            "watch": "Nothing to do yet. It is still forming.",
        }[suggests]
        return state | {
            "id": p.key,
            "name": name_of(p),
            "kind": p.kind,
            "form": p.form,
            "way": p.way,
            "forming": p.forming,
            "when": self._when(board, p),
            "until": "" if p.forming else self._clock(board, p.minute + 1 + LASTS),
            "story": story(p, board.index.name),
            "expects": expects(p, last),
            "record": record(p, board.index, self._records[board.index.id]),
            "suggests": suggests,
            "advice": advice,
            "caution": CAUTION if suggests == "sell" else "",
            "ignored": bool(held) and (held.bought_ms, p.key) in self._ignored,
            "others": [
                {
                    "text": f"{name_of(o)}{', forming' if o.forming else ''}",
                    "when": self._when(board, o),
                    "suggests": self._suggests(o, held),
                }
                for o in others[:3]
            ],
            "chart": self._chart(board, p, held, last),
        }

    def _when(self, board, p: Pattern) -> str:
        """From what time to what time the pattern is there on the chart."""
        begin, end = began(p), self._clock(board, p.minute + 1)
        if begin is None:
            return f"at {end}"
        return f"{self._clock(board, begin)} to {'now' if p.forming else end}"

    @staticmethod
    def _clock(board, minute: int) -> str:
        moment = board.session.start + timedelta(minutes=minute)
        return f"{moment:%I:%M %p}".lstrip("0").lower()

    def _chart(self, board, p: Pattern, held: Position | None, last: int) -> dict:
        """The candles around the pattern, with its turns and lines, by minute of the session."""
        begin = p.minute if (start := began(p)) is None else start
        first = max(0, min(begin // CANDLE - 3, (last + 1) // CANDLE - SHOWN))
        first = max(first, (last + 1) // CANDLE - MOST)
        bars = board.minutes(last + 1)[first * CANDLE :].reshape(-1, CANDLE, 4)
        rows = []
        for n, bar in enumerate(bars):
            good = bar[np.isfinite(bar[:, 3])]
            if len(good):
                values = good[0, 0], good[:, 1].max(), good[:, 2].min(), good[-1, 3]
                rows.append([(first + n) * CANDLE, *(round(float(v), 2) for v in values)])
        start = max(begin, first * CANDLE)
        ends = p.minute if not p.forming else last
        two_sided = p.kind in ("rectangle", "triangle", "wedge", "channel", "flag")
        lines = (p.lower, p.upper) if two_sided else (p.broken,)
        if p.kind == "yesterday_break":
            start = first * CANDLE
        bought = held.bar if held and first * CANDLE <= held.bar <= last + 1 else None
        times = [n for n in range(first * CANDLE, last + 2) if n % 30 == 15]
        return {
            "bars": rows,
            "from": first * CANDLE,
            "to": last + 1,
            "points": [[m, round(price, 2)] for m, price in p.points if m >= first * CANDLE],
            "joined": p.kind in SHAPES or p.kind == "flag",
            "lines": [
                [[m, round(line.at(m), 2)] for m in (start, max(ends, start + 1))] for line in lines
            ],
            "broke": None if p.forming else [p.minute, float(board.closes[p.minute])],
            "aim": round(p.aim, 2) if p.aim else None,
            "bought": bought,
            "span": None
            if began(p) is None
            else [
                begin,
                last + 1 if p.forming else p.minute + 1,
                self._clock(board, begin)[:-3],
                "now" if p.forming else self._clock(board, p.minute + 1)[:-3],
            ],
            "times": [[n, self._clock(board, n)[:-3]] for n in times],
        }
