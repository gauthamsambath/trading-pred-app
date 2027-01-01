"""Scans and summaries of shares and indexes, from their daily and one-minute candles.

A scan is a list of the same comparisons and candlestick patterns that your own rules are made of,
see `parts`. It is asked about one moment: now. Candles inside the day count once they have ended.
The candle of today counts while it is still growing, so a scan on day candles can use today.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

import numpy as np

from collector.config import CollectorError

from . import candlesticks, parts, values
from . import formulas as f
from .day import MINUTES
from .parts import ANY, CANDLESTICK, COMPARE
from .track import DAY, HEIKIN, Track, heikin
from .values import NUMBER, VALUES

OPEN, SESSION = 9 * 60 + 15, 375  # minutes
NEWEST = 1500  # candles that are looked at, enough for every indicator
MOST_PARTS = 8
AFTER = (1, 5, 20)  # trading days, for what happened after a scan in the past
LARGEST_MOVE = 0.35  # a bigger one in a day is a split or a mistake in the prices, not a trade


# Prices


class Prices:
    """The candles of one share or index. `today` may be added again and again."""

    def __init__(self, days: list[date], daily: np.ndarray, minutes: list[tuple]):
        """`daily` has open, high, low, close and volume of each day. `minutes` is a list of
        (time, open, high, low, close, volume), oldest first."""
        self.days, self.daily = list(days), np.asarray(daily, float).reshape(-1, 5)
        self._past, self._today = _rows(minutes), _rows([])
        self._kept: dict[int, tuple[np.ndarray, ...]] = {}
        self._track: Track | None = None

    def today(self, minutes: list[tuple]) -> None:
        self._today = _rows(minutes)
        self._kept, self._track = {}, None

    @property
    def minutes(self) -> np.ndarray:
        """Rows of day number, minute since 9:15, open, high, low, close and volume."""
        return np.concatenate([self._past, self._today])

    def _new_days(self) -> np.ndarray:
        """Minutes of days that are not among the daily candles yet, normally only today."""
        rows, last = self.minutes, self.days[-1].toordinal() if self.days else 0
        return rows[rows[:, 0] > last]

    @property
    def dates(self) -> list[date]:
        new = np.unique(self._new_days()[:, 0]) if len(self.minutes) else []
        return self.days + [date.fromordinal(int(n)) for n in new]

    def candles(self, size: int) -> tuple[np.ndarray, ...]:
        """Open, high, low, close and volume."""
        if size not in self._kept:
            if size == DAY:
                new = self._new_days()
                made = [np.r_[old, late] for old, late in zip(
                    self.daily.T, _grouped(new, new[:, 0]), strict=True)]  # fmt: skip
            else:
                rows = self.minutes
                rows = rows[(rows[:, 1] >= 0) & (rows[:, 1] < SESSION)]
                made = _grouped(rows, rows[:, 0] * 1000 + rows[:, 1] // size)
                if len(rows):
                    end = min((rows[-1, 1] // size + 1) * size, SESSION) - 1
                    if rows[-1, 1] < end:  # the last candle has not ended
                        made = [line[:-1] for line in made]
            self._kept[size] = tuple(line[-NEWEST if size != DAY else 0 :] for line in made)
        return self._kept[size]

    @property
    def track(self) -> Track:
        """For values that are made from whole days, such as the opening range."""
        if self._track is None:
            tables = {}
            rows = self.minutes
            for number in np.unique(rows[:, 0]):
                day = rows[rows[:, 0] == number]
                day = day[(day[:, 1] >= 0) & (day[:, 1] < MINUTES)]
                if len(day):
                    running = number == rows[-1, 0] and day[-1, 1] < MINUTES - 1
                    table = np.full((int(day[-1, 1]) + 1 if running else MINUTES, 4), np.nan)
                    table[day[:, 1].astype(int)] = day[:, 2:6]
                    tables[date.fromordinal(int(number))] = table
            self._track = _DayTrack(tables, dict(zip(self.days, self.daily, strict=True)))
        return self._track

    @property
    def price(self) -> float | None:
        close = self.candles(DAY)[3]
        return float(close[-1]) if len(close) else None

    def quote(self) -> dict | None:
        """The newest price, and how today compares with the days before."""
        o, h, low, c, v = self.candles(DAY)
        if len(c) < 2:
            return None
        usual = v[-21:-1].mean()
        return {
            "price": c[-1], "before": c[-2], "open": o[-1], "high": h[-1], "low": low[-1],
            "volume": v[-1], "busy": v[-1] / usual if usual > 0 else None,
            "year_high": h[-250:].max(), "year_low": low[-250:].min(),
            "week": 100 * (c[-1] / c[-6] - 1) if len(c) > 5 else None,
            "month": 100 * (c[-1] / c[-22] - 1) if len(c) > 21 else None,
            "day": str(self.dates[-1]),
        }  # fmt: skip


class _DayTrack(Track):
    """With the official candle of each finished day, which has the last minutes and the closing
    auction too. The minutes here stop earlier."""

    def __init__(self, tables: dict[date, np.ndarray], daily: dict[date, np.ndarray]):
        super().__init__(tables)
        self._daily = [daily.get(day) for day in self.place]

    def candles(self, size: int, style: str = "usual") -> tuple[np.ndarray, ...]:
        made = super().candles(size, style)
        if size != DAY or style == HEIKIN:
            return made
        rows = np.stack(made, axis=1)
        for n, row in enumerate(self._daily[: len(rows)]):
            if row is not None:
                rows[n] = row[:4]
        return tuple(rows.T)


def _rows(minutes: list[tuple]) -> np.ndarray:
    rows = [
        (t.toordinal(), t.hour * 60 + t.minute - OPEN, *(float(v) for v in numbers))
        for t, *numbers in sorted(minutes, key=lambda row: row[0])
    ]
    return np.array(rows, float).reshape(-1, 7)


def _grouped(rows: np.ndarray, names: np.ndarray) -> list[np.ndarray]:
    if not len(rows):
        return [np.zeros(0) for _ in range(5)]
    starts = np.flatnonzero(np.r_[True, names[1:] != names[:-1]])
    ends = np.r_[starts[1:], len(rows)] - 1
    return [
        rows[starts, 2],
        np.maximum.reduceat(rows[:, 3], starts),
        np.minimum.reduceat(rows[:, 4], starts),
        rows[ends, 5],
        np.add.reduceat(rows[:, 6], starts),
    ]


# Scans


@dataclass(frozen=True)
class Scan:
    name: str
    parts: tuple[dict, ...]
    id: str = ""
    about: str = ""
    group: str = ""

    def text(self) -> str:
        return " and ".join(words(part) for part in self.parts)


def words(part: dict) -> str:
    return parts.words(part).replace("Nifty’s", "the")


def read(given) -> Scan:
    """A scan as the page or a file gives it. Anything odd is refused with a reason."""
    if not isinstance(given, dict):
        raise CollectorError("That is not a scan.")
    name = str(given.get("name") or "").strip()
    if len(name) > 40:
        raise CollectorError("Keep the name to 40 letters or fewer.")
    wanted = given.get("parts")
    if not isinstance(wanted, list | tuple) or not 1 <= len(wanted) <= MOST_PARTS:
        raise CollectorError(f"A scan needs 1 to {MOST_PARTS} conditions.")
    found = []
    for part in wanted:
        kind = part.get("what") if isinstance(part, dict) else None
        inside = part.get("of") if kind == ANY else [part]
        for one in inside if isinstance(inside, list | tuple) else [None]:
            if not isinstance(one, dict) or one.get("what") not in (COMPARE, CANDLESTICK):
                raise CollectorError("A scan is made of comparisons and candlestick patterns.")
        found.append(parts.checked(part))
    return Scan(name, tuple(found), str(given.get("id") or ""))


def _line(prices: Prices, value: dict) -> np.ndarray:
    """A value at every candle of its own size."""
    kind, k = VALUES[value["id"]], prices.candles(value["candle"])
    if value["style"] == HEIKIN:
        k = (*heikin(*k[:4]), k[4])
    made = kind.make(k, [value[setting.id] for setting in kind.settings])
    made = made[value["line"]] if kind.lines else made
    return f.shift(made, value["back"]) if value["back"] else made


def _last_two(prices: Prices, value: dict) -> np.ndarray:
    """What it was one candle ago, and what it is now."""
    if value["id"] == NUMBER:
        return np.full(2, float(value["value"]))
    if VALUES[value["id"]].daily:
        track = prices.track
        if not len(track):
            return np.full(2, np.nan)
        table = values.read(track, value)
        running = track.days()[-1, :, 3]
        last = int(np.flatnonzero(np.isfinite(running))[-1])
        line = table[-2:].ravel()
        end = len(line) - MINUTES + last + 1
        return np.r_[np.nan, line[:end]][-2:]
    return np.r_[np.nan, np.nan, _line(prices, value)][-2:]


def _total(side: dict, look: Callable[[dict], np.ndarray]) -> np.ndarray:
    total = look(side["of"][0])
    for sign, value in zip(side["signs"], side["of"][1:], strict=True):
        number = look(value)
        if sign == "+":
            total = total + number
        elif sign == "-":
            total = total - number
        elif sign == "*":
            total = total * number
        else:
            total = np.where(number == 0, np.nan, total / np.where(number == 0, 1, number))
    return total


def _compared(part: dict, look: Callable[[dict], np.ndarray]) -> np.ndarray:
    gap = _total(part["left"], look) - _total(part["right"], look)
    if part["is"] in ("below", "crosses_below"):
        gap = -gap
    if not part["is"].startswith("crosses"):
        return gap > 0
    return (gap > 0) & np.r_[False, gap[:-1] <= 0]


def _pattern(prices: Prices, part: dict) -> np.ndarray:
    k = prices.candles(part["candle"])[:4]
    k = heikin(*k) if part["style"] == HEIKIN else k
    return candlesticks.find(part["pattern"], part["way"], k) == 1 if len(k[3]) else np.zeros(1)


def holds(prices: Prices, part: dict) -> bool:
    """Whether it is true now. A crossing or a pattern stays true until the next candle ends."""
    with np.errstate(all="ignore"):
        if part["what"] == ANY:
            return any(holds(prices, p) for p in part["of"])
        if part["what"] == CANDLESTICK:
            return bool(_pattern(prices, part)[-1])
        return bool(_compared(part, lambda value: _last_two(prices, value))[-1])


def found(prices: Prices, scan: Scan) -> bool:
    return all(holds(prices, part) for part in scan.parts)


# What happened after it in the past


def on_days_only(scan: Scan) -> bool:
    """Whether day candles are enough for it, so that it can be checked over years."""
    flat = [p for part in scan.parts for p in (part["of"] if part["what"] == ANY else [part])]
    sizes = {p["candle"] for p in flat if p["what"] == CANDLESTICK}
    sizes |= {v.get("candle") for p in flat for v in parts.values_in(p)}
    return sizes == {DAY}


def _on_days(prices: Prices, part: dict) -> np.ndarray:
    if part["what"] == ANY:
        return np.logical_or.reduce([_on_days(prices, p) for p in part["of"]])
    if part["what"] == CANDLESTICK:
        return _pattern(prices, part)
    count = len(prices.daily)

    def look(value: dict) -> np.ndarray:
        if value["id"] == NUMBER:
            return np.full(count, float(value["value"]))
        return _line(prices, value)

    return _compared(part, look)


def past(shares: dict[str, Prices], scan: Scan, first: date | None = None) -> dict:
    """What the price did after each time the scan was newly true: bought at the next day's open,
    sold at the close 1, 5 and 20 trading days later, next to doing that on every day. Charges are
    not taken off."""
    if not on_days_only(scan):
        raise CollectorError(
            "Only scans on day candles can be checked in the past. There are too few days of "
            "shorter candles."
        )
    gains = {n: [] for n in AFTER}  # (day, gain) after the scan
    every = {n: [] for n in AFTER}
    times, names, from_day, to_day = 0, {}, None, None
    for name, prices in shares.items():
        kept = Prices(prices.days, prices.daily, [])  # finished days only
        days = np.array([day.toordinal() for day in kept.days])
        if len(days) < 260:
            continue
        o, _h, _low, c, _v = kept.candles(DAY)
        with np.errstate(all="ignore"):
            hit = np.logical_and.reduce([_on_days(kept, part) for part in scan.parts])
            jump = np.abs(np.r_[0, c[1:] / c[:-1] - 1]) > LARGEST_MOVE
        new = hit & ~np.r_[False, hit[:-1]]
        new[:250] = False  # long averages need a year before they mean something
        usable = np.arange(len(days)) >= 250
        if first:
            late = days >= first.toordinal()
            new, usable = new & late, usable & late
        jumps = np.cumsum(jump)
        for n in AFTER:
            start, end = np.arange(len(days)) + 1, np.arange(len(days)) + n
            fine = usable & (end < len(days))
            at = np.flatnonzero(fine)
            at = at[jumps[end[at]] == jumps[at]]
            gain = 100 * (c[end[at]] / o[start[at]] - 1)
            every[n].append(gain)
            chosen = new[at]
            gains[n].append(np.stack([days[at][chosen], gain[chosen]], axis=1))
        count = int(new.sum())
        times += count
        names[name] = count
        known = days[usable]
        if len(known):
            from_day = min(from_day or known[0], known[0])
            to_day = max(to_day or known[-1], known[-1])
    after = []
    for n in AFTER:
        rows = np.concatenate(gains[n]) if gains[n] else np.zeros((0, 2))
        rest = np.concatenate(every[n]) if every[n] else np.zeros(0)
        usual = float(rest.mean()) if len(rest) else None
        row = {"days": n, "times": len(rows), "usual": usual, "average": None, "won": None,
               "luck": None}  # fmt: skip
        if len(rows):
            row |= {"average": float(rows[:, 1].mean()), "won": float((rows[:, 1] > 0).mean())}
            row["luck"] = _against(rows, usual, n)
        after.append(row)
    return {
        "times": times,
        "shares": len(names),
        "most": sorted(names.items(), key=lambda item: -item[1])[:5],
        "from": str(date.fromordinal(int(from_day))) if from_day else None,
        "to": str(date.fromordinal(int(to_day))) if to_day else None,
        "after": after,
    }


def _against(rows: np.ndarray, usual: float, held: int) -> float | None:
    """The t value of the extra gain. Shares move together and holding times overlap, so all gains
    that start in the same stretch of days count as one."""
    blocks: dict[int, float] = {}
    for day, gain in rows:
        block = int(day // max(1, round(held * 7 / 5)))
        blocks[block] = blocks.get(block, 0.0) + gain - usual
    totals = np.array(list(blocks.values()))
    spread = np.sqrt((totals**2).sum())
    return float(totals.sum() / spread) if len(totals) >= 10 and spread else None


# The summary of one share


def technicals(prices: Prices, size: int) -> dict:
    """How many well-known indicators point up and down. A count, not a forecast."""
    k = prices.candles(size)
    _o, h, low, c, _v = k
    rows = []

    def add(group: str, name: str, value: float, way: float) -> None:
        if np.isfinite(value) and np.isfinite(way):
            rows.append({"group": group, "name": name, "value": float(value), "way": int(way)})

    if len(c) < 30:
        return {"size": size, "rows": [], "up": 0, "down": 0, "word": "Too few candles"}
    with np.errstate(all="ignore"):
        for name, make in (("Simple average", f.sma), ("Exponential average", f.ema)):
            for n in (10, 20, 50, 100, 200):
                if len(c) > n:
                    line = make(c, n)[-1]
                    add("Averages", f"{name} {n}", line, np.sign(c[-1] - line))
        line = f.supertrend(h, low, c, 10, 3)["line"][-1]
        add("Averages", "Supertrend 10, 3", line, np.sign(c[-1] - line))
        rsi = f.rsi(c, 14)[-1]
        add("Momentum", "RSI 14", rsi, (rsi > 55) * 1 - (rsi < 45) * 1)
        macd = f.macd(c, 12, 26, 9)["gap"][-1]
        add("Momentum", "MACD histogram", macd, np.sign(macd))
        pair = f.stochastic(h, low, c, 14, 3, 3)
        add("Momentum", "Stochastic %K", pair["k"][-1], np.sign(pair["k"][-1] - pair["d"][-1]))
        cci = f.cci(h, low, c, 20)[-1]
        add("Momentum", "CCI 20", cci, (cci > 100) * 1 - (cci < -100) * 1)
        adx = f.adx(h, low, c, 14)
        way = np.sign(adx["plus"][-1] - adx["minus"][-1]) if adx["adx"][-1] > 20 else 0
        add("Momentum", "ADX 14", adx["adx"][-1], way)
        roc = f.change(c, 10)[-1]
        add("Momentum", "Change over 10 candles, %", roc, np.sign(roc))
    up, down = sum(r["way"] > 0 for r in rows), sum(r["way"] < 0 for r in rows)
    score = (up - down) / max(len(rows), 1)
    word = "Mixed"
    if abs(score) >= 0.2:
        word = ("Strongly " if abs(score) >= 0.6 else "Mostly ") + ("up" if score > 0 else "down")
    return {"size": size, "rows": rows, "up": up, "down": down, "word": word}


def levels(prices: Prices) -> list[dict]:
    """The nearest prices where many expect support or resistance, highest first."""
    o, h, low, c, _v = prices.candles(DAY)
    if len(c) < 30:
        return []
    price, rows = c[-1], []
    # The day before the one on screen gives the pivot points.
    top, bottom, close = h[-2], low[-2], c[-2]
    pivot = (top + bottom + close) / 3
    for name, level in (
        ("Resistance 2", pivot + top - bottom), ("Resistance 1", 2 * pivot - bottom),
        ("Pivot", pivot), ("Support 1", 2 * pivot - top), ("Support 2", pivot - top + bottom),
    ):  # fmt: skip
        rows.append({"price": level, "name": f"{name}, pivot points", "touches": 0})
    rows += [
        {"price": top, "name": "High of the day before", "touches": 0},
        {"price": bottom, "name": "Low of the day before", "touches": 0},
    ]
    rows += _turns(h[-250:-1], low[-250:-1], price)
    near = [
        *sorted((r for r in rows if r["price"] > price), key=lambda r: r["price"])[:5],
        *sorted((r for r in rows if r["price"] <= price), key=lambda r: -r["price"])[:5],
    ]
    return [
        r | {"price": float(r["price"]), "away": float(100 * (r["price"] / price - 1))}
        for r in sorted(near, key=lambda r: -r["price"])
    ]


def _turns(h: np.ndarray, low: np.ndarray, price: float, side: int = 3) -> list[dict]:
    """Prices where the day candles turned round at least twice in a year."""
    marks = []
    for n in range(side, len(h) - side):
        if h[n] == h[n - side : n + side + 1].max():
            marks.append(h[n])
        if low[n] == low[n - side : n + side + 1].min():
            marks.append(low[n])
    groups: list[list[float]] = []
    for mark in sorted(marks):
        if groups and mark - groups[-1][0] <= 0.01 * groups[-1][0]:
            groups[-1].append(mark)
        else:
            groups.append([mark])
    return [
        {"price": np.mean(g), "name": f"Turned here {len(g)} times in a year", "touches": len(g)}
        for g in groups
        if len(g) >= 2 and abs(np.mean(g) / price - 1) < 0.15
    ]


# Ready-made scans


def _v(id: str, candle: int = DAY, line: str | None = None, back: int = 0, **settings) -> dict:
    if id == NUMBER:
        return {"id": NUMBER, **settings}
    kind = VALUES[id]
    given = {"id": id} | {s.id: settings.get(s.id, s.usual) for s in kind.settings}
    if kind.lines:
        given["line"] = line or kind.lines[0][0]
    return given if kind.daily else given | {"candle": candle, "style": "usual", "back": back}


def _is(left: dict, way: str, right: dict, times: float | None = None) -> dict:
    of, signs = [right], []
    if times is not None:
        of, signs = [right, {"id": NUMBER, "value": times}], ["*"]
    return {"what": COMPARE, "left": {"of": [left], "signs": []}, "is": way,
            "right": {"of": of, "signs": signs}}  # fmt: skip


def _n(value: float) -> dict:
    return {"id": NUMBER, "value": value}


def _candle(pattern: str, way: str = "up", size: int = DAY) -> dict:
    return {"what": CANDLESTICK, "pattern": pattern, "way": way, "candle": size, "style": "usual"}


_CLOSE = _v("price")
_BUSY = _is(_v("volume"), "above", _v("volume_average"), 1.5)
UP, DOWN, QUIET = "Going up", "Going down", "Turning or quiet"


@dataclass
class _Ready:
    rows: list[Scan] = field(default_factory=list)

    def add(self, id: str, group: str, name: str, about: str, *given: dict) -> None:
        made = read({"name": name, "parts": given})
        self.rows.append(Scan(name, made.parts, id, about, group))


_ready = _Ready()
for _args in (
    ("year-high", UP, "New 52-week high", "The price is above every high of the 250 days before.",
     _is(_CLOSE, "above", _v("donchian", line="upper", length=250))),
    ("break-20", UP, "Breaks its 20-day high, busy",
     "Above the highest price of 20 days, with at least half more volume than usual.",
     _is(_CLOSE, "above", _v("donchian", line="upper", length=20)), _BUSY),
    ("golden", UP, "50-day average crosses above 200-day", "Often called the golden cross.",
     _is(_v("sma", length=50), "crosses_above", _v("sma", length=200))),
    ("super-up", UP, "Supertrend turns up, 15 minutes", "The price crossed the Supertrend line.",
     _is(_v("price", 15), "crosses_above", _v("supertrend", 15))),
    ("range-up", UP, "Above the first 15 minutes", "And above its average price of 20 candles.",
     _is(_v("price", 5), "above", _v("opening", line="high")),
     _is(_v("price", 5), "above", _v("ema", 5, length=20))),
    ("macd-up", UP, "MACD turns up, day", "The MACD line crossed above its signal line.",
     _is(_v("macd", line="line"), "crosses_above", _v("macd", line="signal"))),
    ("year-low", DOWN, "New 52-week low", "The price is below every low of the 250 days before.",
     _is(_CLOSE, "below", _v("donchian", line="lower", length=250))),
    ("break-20-down", DOWN, "Breaks its 20-day low, busy",
     "Below the lowest price of 20 days, with at least half more volume than usual.",
     _is(_CLOSE, "below", _v("donchian", line="lower", length=20)), _BUSY),
    ("death", DOWN, "50-day average crosses below 200-day", "Often called the death cross.",
     _is(_v("sma", length=50), "crosses_below", _v("sma", length=200))),
    ("super-down", DOWN, "Supertrend turns down, 15 minutes",
     "The price crossed the Supertrend line.",
     _is(_v("price", 15), "crosses_below", _v("supertrend", 15))),
    ("range-down", DOWN, "Below the first 15 minutes",
     "And below its average price of 20 candles.",
     _is(_v("price", 5), "below", _v("opening", line="low")),
     _is(_v("price", 5), "below", _v("ema", 5, length=20))),
    ("macd-down", DOWN, "MACD turns down, day", "The MACD line crossed below its signal line.",
     _is(_v("macd", line="line"), "crosses_below", _v("macd", line="signal"))),
    ("rsi-low", QUIET, "RSI below 30, day", "Fell a lot lately. Many wait here for a turn.",
     _is(_v("rsi"), "below", _n(30))),
    ("rsi-high", QUIET, "RSI above 70, day", "Rose a lot lately. Many become careful here.",
     _is(_v("rsi"), "above", _n(70))),
    ("engulf-up", QUIET, "Bullish engulfing, day", "A green candle covers the red one before it.",
     _candle("engulfing")),
    ("engulf-down", QUIET, "Bearish engulfing, day", "A red candle covers the green one before it.",
     _candle("engulfing", "down")),
    ("squeeze", QUIET, "Quiet: narrow Bollinger Bands, day",
     "The bands are less than 5% of the price apart. It says nothing about the direction.",
     _is(_v("bollinger_width"), "below", _n(5))),
    ("busy", QUIET, "Twice the usual volume", "Today’s volume so far against the last 20 days.",
     _is(_v("volume"), "above", _v("volume_average"), 2)),
):  # fmt: skip
    _ready.add(*_args)
READY = _ready.rows


def bars(prices: Prices, size: int, most: int = 300) -> list[list[float]]:
    """Candles for a chart: day number, minute since 9:15, and the prices. Newest last."""
    if size == DAY:
        days = [day.toordinal() for day in prices.dates]
        rows = zip(days, [0] * len(days), *prices.candles(DAY), strict=True)
        return [list(map(float, row)) for row in list(rows)[-most:]]
    rows = prices.minutes
    rows = rows[(rows[:, 1] >= 0) & (rows[:, 1] < SESSION)]
    if not len(rows):
        return []
    names = rows[:, 0] * 1000 + rows[:, 1] // size
    starts = np.flatnonzero(np.r_[True, names[1:] != names[:-1]])
    times = rows[starts, 0], rows[starts, 1] // size * size
    return np.stack([*times, *_grouped(rows, names)], axis=1)[-most:].tolist()
