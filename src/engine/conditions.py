"""What a rule made on the rules page can look at, and how each part is worked out.

The same code serves the test on past days and the live screen. Every value at minute `t` uses only
minutes up to and including `t`. Arrays have the minutes last, so one day and all past days at once
go through the same lines. Candles start again every morning, because the live screen begins each
day at 9:15 too.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import NamedTuple

import numpy as np

from collector.config import CollectorError

from .features import MINUTES_A_YEAR
from .rules import BASE, STRENGTH, WEIGHTS
from .track import Track

# The engine's inputs that conditions use, by their names in `features`.
INPUTS = ("implied_vol", "vix", "vix_change_15m", "vol_burst", "put_call_oi", "days_to_expiry",
          *WEIGHTS)  # fmt: skip
RANGE_DAYS = 5
FULL_DAY = 330  # minutes. Fewer is a holiday session or a broken recording


def carried(values: np.ndarray) -> np.ndarray:
    """Repeat the last value over minutes without one."""
    place = np.where(np.isfinite(values), np.arange(values.shape[-1]), 0)
    return np.take_along_axis(values, np.maximum.accumulate(place, axis=-1), axis=-1)


def before(values: np.ndarray, minutes: int) -> np.ndarray:
    out = np.full(values.shape, np.nan)
    if minutes < values.shape[-1]:
        out[..., minutes:] = values[..., :-minutes]
    return out


class Earlier(NamedTuple):
    """What the days before say when a day opens."""

    close: np.ndarray
    high: np.ndarray
    low: np.ndarray
    usual_range: np.ndarray  # average true range of the last RANGE_DAYS days


def earlier_days(days: dict[date, np.ndarray], today: date) -> Earlier:
    """`days` has the index's minutes as rows of open, high, low and close."""
    good = sorted(d for d in days if d < today and today - d < timedelta(days=30))
    good = [days[d] for d in good if np.isfinite(days[d][:, 3]).sum() >= FULL_DAY]
    if len(good) <= RANGE_DAYS:
        return Earlier(*[np.nan] * 4)
    close = [float(day[np.isfinite(day[:, 3]), 3][-1]) for day in good]
    high, low = ([float(f(day[:, n])) for day in good] for f, n in ((np.nanmax, 1), (np.nanmin, 2)))
    ranges = [
        max(high[n], close[n - 1]) - min(low[n], close[n - 1])
        for n in range(len(good) - RANGE_DAYS, len(good))
    ]
    return Earlier(close[-1], high[-1], low[-1], float(np.mean(ranges)))


class Market:
    """The index and the engine's inputs, minute by minute, for one day or many."""

    def __init__(
        self,
        spot: np.ndarray,
        inputs: dict[str, np.ndarray],
        earlier: np.ndarray | None = None,
        track: Track | None = None,
        rows: np.ndarray | int = 0,
    ):
        """`spot` is (..., minutes, 4): open, high, low and close. `earlier` is (..., 4), see
        `Earlier`. Without it, a condition about the days before never holds. `track` has every
        stored day, and `rows` says which of them these are. Only comparisons need it."""
        self.close = carried(spot[..., 3].astype(float))
        self.open, self.high, self.low = (
            np.where(np.isfinite(spot[..., n]), spot[..., n], self.close) for n in range(3)
        )
        self.known = np.isfinite(self.close)
        self.inputs = {name: np.asarray(inputs[name], float) for name in INPUTS}
        none = np.full((*self.close.shape[:-1], len(Earlier._fields)), np.nan)
        self.table = none if earlier is None else np.asarray(earlier, float)
        self.earlier = Earlier(*(self.table[..., n, None] for n in range(len(Earlier._fields))))
        self._candles: dict[int, tuple[np.ndarray, ...]] = {1: self._minutes()}
        self.track, self.rows = track, rows

    def _minutes(self) -> tuple[np.ndarray, ...]:
        return self.open, self.high, self.low, self.close

    def candles(self, size: int) -> tuple[np.ndarray, ...]:
        """Open, high, low and close of the candles that are finished."""
        if size not in self._candles:
            count = self.close.shape[-1] // size
            shape = (*self.close.shape[:-1], count, size)
            o, h, low, c = (v[..., : count * size].reshape(shape) for v in self._minutes())
            self._candles[size] = o[..., 0], h.max(-1), low.min(-1), c[..., -1]
        return self._candles[size]

    def of_these_days(self, values: np.ndarray) -> np.ndarray:
        """The rows of a (day, minute) table of the track that belong to this market."""
        out = np.zeros(self.close.shape, values.dtype)
        count = min(out.shape[-1], values.shape[-1])
        out[..., :count] = values[self.rows][..., :count]
        return out

    def by_minute(self, values: np.ndarray, size: int) -> np.ndarray:
        """What the last finished candle said, at the end of every minute."""
        if size == 1:
            return values
        last = (np.arange(self.close.shape[-1]) + 1) // size - 1
        out = np.full(self.close.shape, np.nan)
        out[..., last >= 0] = values[..., last[last >= 0]]
        return out


# Indicators, by the usual formulas, as on the price chart


def _smooth(values: np.ndarray, length: int, share: float) -> np.ndarray:
    """An average that starts as the plain one of the first `length` values and then follows."""
    out = np.full(values.shape, np.nan)
    known = np.isfinite(values)
    count, total = np.cumsum(known, axis=-1), np.cumsum(np.where(known, values, 0), axis=-1)
    last = np.full(values.shape[:-1], np.nan)
    for t in range(values.shape[-1]):
        started = count[..., t] == length
        last = np.where(started, total[..., t] / length, last + share * (values[..., t] - last))
        out[..., t] = last = np.where(count[..., t] < length, np.nan, last)
    return out


def ema(values: np.ndarray, length: int) -> np.ndarray:
    return _smooth(values, length, 2 / (length + 1))


def rsi(close: np.ndarray, length: int) -> np.ndarray:
    change = close - before(close, 1)
    up = _smooth(np.where(np.isfinite(change), np.maximum(change, 0), np.nan), length, 1 / length)
    down = _smooth(
        np.where(np.isfinite(change), np.maximum(-change, 0), np.nan), length, 1 / length
    )
    total = up + down
    with np.errstate(all="ignore"):
        return np.where(total == 0, 50, 100 * up / total)


def supertrend(high, low, close, length: int, times: float) -> np.ndarray:
    """1 while it is up and -1 while it is down."""
    last = before(close, 1)
    ranges = np.fmax(high, last) - np.fmin(low, last)
    spread = times * _smooth(np.where(np.isfinite(close), ranges, np.nan), length, 1 / length)
    middle = (high + low) / 2
    out = np.full(close.shape, np.nan)
    top = bottom = np.full(close.shape[:-1], np.nan)
    rising = np.zeros(close.shape[:-1], bool)
    for t in range(close.shape[-1]):
        ready, first = np.isfinite(spread[..., t]), np.isnan(top)
        upper, lower = middle[..., t] + spread[..., t], middle[..., t] - spread[..., t]
        now, then = close[..., t], last[..., t]
        top = np.where(first | (upper < top) | (then > top), upper, top)
        bottom = np.where(first | (lower > bottom) | (then < bottom), lower, bottom)
        stays = np.where(rising, now >= bottom, now > top)
        rising = np.where(first, now >= middle[..., t], stays)
        out[..., t] = np.where(ready, np.where(rising, 1, -1), np.nan)
    return out


def _band(close: np.ndarray, length: int) -> tuple[np.ndarray, np.ndarray]:
    """The average and the spread of the last `length` closes."""
    average, spread = np.full(close.shape, np.nan), np.full(close.shape, np.nan)
    if close.shape[-1] >= length:
        rows = np.lib.stride_tricks.sliding_window_view(close, length, axis=-1)
        average[..., length - 1 :], spread[..., length - 1 :] = rows.mean(-1), rows.std(-1)
    return average, spread


def _path(close: np.ndarray, minutes: int) -> np.ndarray:
    """Everything walked in the last minutes, up and down together."""
    total = np.cumsum(np.nan_to_num(np.abs(close - before(close, 1))), axis=-1)
    return total - before(total, minutes)


# The conditions. Each gives a number that is above zero, or zero, when the first way holds.


@dataclass(frozen=True)
class Field:
    id: str
    unit: str
    usual: float
    low: float
    high: float
    step: float = 1
    choices: tuple[float, ...] = ()


@dataclass(frozen=True)
class Condition:
    id: str
    group: str
    name: str
    ways: tuple[tuple[str, str], ...]  # id and sentence. With two, they are each other's opposite
    fields: tuple[Field, ...]
    help: str
    test: Callable[[Market, str, dict], np.ndarray]
    directional: bool = True  # whether the put wants the opposite of what the call wants
    turn: Callable[[dict], dict] = dict  # what the numbers become for the opposite way

    def mirrored(self, part: dict) -> dict:
        if not self.directional:
            return part
        first, second = (way for way, _ in self.ways)
        return self.turn(part) | {"way": second if part["way"] == first else first}


def _sign(way: str) -> int:
    return -1 if way == "down" else 1


def _by_points(m: Market, way: str, p: dict) -> np.ndarray:
    return _sign(way) * (m.close - before(m.close, int(p["minutes"]))) >= p["value"]


def _by_usual(m: Market, way: str, p: dict) -> np.ndarray:
    minutes = int(p["minutes"])
    usual = m.close * carried(m.inputs["implied_vol"]) * np.sqrt(minutes / MINUTES_A_YEAR)
    return _sign(way) * (m.close - before(m.close, minutes)) / usual >= p["value"]


def _score(m: Market, way: str, p: dict) -> np.ndarray:
    total = sum(w * np.nan_to_num(m.inputs[name]) for name, w in WEIGHTS.items())
    score = np.where(np.isfinite(m.inputs["move_5m"]), np.clip(total, -4, 4), 0)
    odds = np.log(BASE / (1 - BASE)) + STRENGTH * _sign(way) * score
    return 100 / (1 + np.exp(-odds)) >= p["value"]


def day_average(m: Market) -> np.ndarray:
    with np.errstate(all="ignore"):
        return np.cumsum(np.nan_to_num(m.close), axis=-1) / np.cumsum(m.known, axis=-1)


def _average(m: Market, way: str, p: dict) -> np.ndarray:
    return _sign(way) * (m.close - day_average(m)) >= p["value"]


def _stretched(m: Market, way: str, p: dict) -> np.ndarray:
    hour = m.close * carried(m.inputs["implied_vol"]) * np.sqrt(60 / MINUTES_A_YEAR)
    return _sign(way) * (m.close - day_average(m)) / hour >= p["value"]


def _day_place(m: Market, way: str, p: dict) -> np.ndarray:
    high, low = np.fmax.accumulate(m.high, axis=-1), np.fmin.accumulate(m.low, axis=-1)
    edge = p["value"] / 100 * (high - low)
    return m.close >= high - edge if way == "up" else m.close <= low + edge


def _day_range(m: Market, way: str, p: dict) -> np.ndarray:
    size = np.fmax.accumulate(m.high, axis=-1) - np.fmin.accumulate(m.low, axis=-1)
    share = size / m.earlier.usual_range
    return share >= p["value"] if way == "least" else share <= p["value"]


def _yesterday(m: Market, way: str, p: dict) -> np.ndarray:
    return _sign(way) * (m.close - m.earlier.close) >= p["value"]


def _yesterday_edge(m: Market, way: str, p: dict) -> np.ndarray:
    return m.close > m.earlier.high if way == "up" else m.close < m.earlier.low


def _opening(m: Market, way: str, p: dict) -> np.ndarray:
    n = int(p["minutes"])
    if m.close.shape[-1] <= n:
        return np.zeros(m.close.shape, bool)
    edge = m.high[..., :n].max(-1) if way == "up" else m.low[..., :n].min(-1)
    late = np.arange(m.close.shape[-1]) >= n
    return late & (_sign(way) * (m.close - edge[..., None]) > 0)


def _extreme(m: Market, way: str, p: dict) -> np.ndarray:
    if way == "up":
        edge = np.fmax.accumulate(m.high, axis=-1)
    else:
        edge = np.fmin.accumulate(m.low, axis=-1)
    late = np.arange(m.close.shape[-1]) >= p["minutes"]
    return late & (_sign(way) * (m.close - before(edge, 1)) > 0)


def _green(m: Market, way: str, p: dict) -> np.ndarray:
    size, count = int(p["candle"]), int(p["count"])
    o, _, _, c = m.candles(size)
    good = _sign(way) * (c - o) > 0
    row = sum(np.nan_to_num(before(good.astype(float), n)) if n else good for n in range(count))
    return m.by_minute((row >= count).astype(float), size) == 1


def _averages(m: Market, way: str, p: dict) -> np.ndarray:
    size = int(p["candle"])
    c = m.candles(size)[3]
    gap = _sign(way) * (ema(c, int(p["fast"])) - ema(c, int(p["slow"])))
    return m.by_minute(gap, size) > 0


def _crossing(m: Market, way: str, p: dict) -> np.ndarray:
    size = int(p["candle"])
    c = m.candles(size)[3]
    gap = _sign(way) * (ema(c, int(p["fast"])) - ema(c, int(p["slow"])))
    crossed = m.by_minute(((gap > 0) & (before(gap, 1) <= 0)).astype(float), size) == 1
    # Only in the minute the candle ends, so that one crossing is one signal.
    return crossed & ((np.arange(m.close.shape[-1]) + 1) % size == 0)


def _rsi(m: Market, way: str, p: dict) -> np.ndarray:
    size = int(p["candle"])
    value = m.by_minute(rsi(m.candles(size)[3], int(p["length"])), size)
    return value >= p["value"] if way == "above" else value <= p["value"]


def _supertrend(m: Market, way: str, p: dict) -> np.ndarray:
    size = int(p["candle"])
    _, h, low, c = m.candles(size)
    return m.by_minute(supertrend(h, low, c, int(p["length"]), p["times"]), size) == _sign(way)


def _macd(m: Market, way: str, p: dict) -> np.ndarray:
    size = int(p["candle"])
    c = m.candles(size)[3]
    line = ema(c, 12) - ema(c, 26)
    return _sign(way) * m.by_minute(line - ema(line, 9), size) > 0


def _bollinger(m: Market, way: str, p: dict) -> np.ndarray:
    size = int(p["candle"])
    c = m.candles(size)[3]
    average, spread = _band(c, int(p["length"]))
    return m.by_minute(_sign(way) * (c - average) - p["times"] * spread, size) > 0


def _straight(m: Market, way: str, p: dict) -> np.ndarray:
    n = int(p["minutes"])
    share = 100 * np.abs(m.close - before(m.close, n)) / np.maximum(_path(m.close, n), 1e-9)
    return share >= p["value"] if way == "least" else share <= p["value"]


def _level(name: str, scale: float = 1) -> Callable:
    def test(m: Market, way: str, p: dict) -> np.ndarray:
        value = scale * m.inputs[name]
        return value >= p["value"] if way == "least" else value <= p["value"]

    return test


def _put_call(m: Market, way: str, p: dict) -> np.ndarray:
    ratio = np.exp(m.inputs["put_call_oi"])
    return ratio >= p["value"] if way == "above" else ratio <= p["value"]


CANDLE = Field("candle", "minute candles", 5, 1, 15, choices=(1, 3, 5, 15))
SPAN = Field("minutes", "minutes", 15, 1, 120)
FAST, SLOW = Field("fast", "fast", 9, 2, 60), Field("slow", "slow", 21, 3, 100)
LEAST = (("least", "at least"), ("most", "at most"))
TREND, TOOL, CALM = "Price and trend", "Chart indicators", "Market mood"

CONDITIONS = {
    c.id: c
    for c in (
        Condition(
            "move_usual", TREND, "Strong move, against its usual size",
            (("up", "Nifty rose at least {value} times its usual move in {minutes} minutes"),
             ("down", "Nifty fell at least {value} times its usual move in {minutes} minutes")),
            (Field("value", "times the usual move", 1.5, 0.1, 6, 0.1), SPAN),
            "1 is an ordinary move for that many minutes. 2 is rare. It adjusts by itself to calm "
            "and wild days, so it is fairer than points.",
            _by_usual,
        ),
        Condition(
            "move_points", TREND, "Move in points",
            (("up", "Nifty rose at least {value} points in {minutes} minutes"),
             ("down", "Nifty fell at least {value} points in {minutes} minutes")),
            (Field("value", "points", 30, 1, 500), SPAN),
            "The plain change of Nifty 50.",
            _by_points,
        ),
        Condition(
            "average", TREND, "Distance from the day’s average",
            (("up", "Nifty is at least {value} points above the day’s average"),
             ("down", "Nifty is at least {value} points below the day’s average")),
            (Field("value", "points", 10, 0, 500),),
            "The average of every minute since 9:15. Buyers are in charge above it, sellers below.",
            _average,
        ),
        Condition(
            "stretched",
            TREND,
            "Stretched away from the day’s average",
            (
                ("up", "Nifty is at least {value} usual one-hour moves above the day’s average"),
                ("down", "Nifty is at least {value} usual one-hour moves below the day’s average"),
            ),
            (Field("value", "usual one-hour moves", 1.5, 0, 8, 0.1),),
            "The same distance, but it adjusts to calm and wild days. Some follow a stretched "
            "price, others bet on it snapping back.",
            _stretched,
        ),
        Condition(
            "place",
            TREND,
            "Near the day’s high or low",
            (
                ("up", "Nifty is in the top {value}% of the day’s range"),
                ("down", "Nifty is in the bottom {value}% of the day’s range"),
            ),
            (Field("value", "% of the range", 15, 1, 50),),
            "Close to the high buyers are still pushing, close to the low sellers are.",
            _day_place,
        ),
        Condition(
            "yesterday",
            TREND,
            "Against yesterday’s close",
            (
                ("up", "Nifty is at least {value} points above yesterday’s close"),
                ("down", "Nifty is at least {value} points below yesterday’s close"),
            ),
            (Field("value", "points", 0, 0, 1000),),
            "Whether the day as a whole is up or down.",
            _yesterday,
        ),
        Condition(
            "yesterday_edge",
            TREND,
            "Beyond yesterday’s high or low",
            (
                ("up", "Nifty is above yesterday’s high"),
                ("down", "Nifty is below yesterday’s low"),
            ),
            (),
            "Levels that many traders watch.",
            _yesterday_edge,
        ),
        Condition(
            "opening", TREND, "Break of the opening range",
            (("up", "Nifty is above the high of the first {minutes} minutes"),
             ("down", "Nifty is below the low of the first {minutes} minutes")),
            (Field("minutes", "first minutes", 15, 5, 120, 5),),
            "One of the best known day trading ideas: wait for the first range, then follow the "
            "side it breaks to.",
            _opening,
        ),
        Condition(
            "extreme", TREND, "New high or low of the day",
            (("up", "Nifty makes a new high of the day, once {minutes} minutes have passed"),
             ("down", "Nifty makes a new low of the day, once {minutes} minutes have passed")),
            (Field("minutes", "minutes to wait first", 30, 5, 300, 5),),
            "True only in the minute that makes the new high or low.",
            _extreme,
        ),
        Condition(
            "candles", TREND, "Candles in a row",
            (("up", "The last {count} {candle}-minute candles were all green"),
             ("down", "The last {count} {candle}-minute candles were all red")),
            (Field("count", "candles", 3, 1, 10), CANDLE),
            "A simple sign that one side keeps pushing.",
            _green,
        ),
        Condition(
            "score", TREND, "The screen’s trend score",
            (("up", "The trend score for the call is {value}% or more"),
             ("down", "The trend score for the put is {value}% or more")),
            (Field("value", "%", 60, 41, 85),),
            "The confidence of the simple trend on the signal screen: the 5 and 15 minute moves "
            "and the distance from the day’s average together.",
            _score,
        ),
        Condition(
            "averages", TOOL, "Moving averages: which is on top",
            (("up", "EMA {fast} is above EMA {slow} on {candle}-minute candles"),
             ("down", "EMA {fast} is below EMA {slow} on {candle}-minute candles")),
            (FAST, SLOW, CANDLE),
            "The fast average above the slow one means the trend is up.",
            _averages,
        ),
        Condition(
            "crossing", TOOL, "Moving averages: just crossed",
            (("up", "EMA {fast} just crossed above EMA {slow} on {candle}-minute candles"),
             ("down", "EMA {fast} just crossed below EMA {slow} on {candle}-minute candles")),
            (FAST, SLOW, CANDLE),
            "True only in the minute the candle of the crossing ends.",
            _crossing,
        ),
        Condition(
            "rsi", TOOL, "RSI",
            (("above", "RSI {length} is {value} or more on {candle}-minute candles"),
             ("below", "RSI {length} is {value} or less on {candle}-minute candles")),
            (Field("value", "level", 60, 1, 99), Field("length", "length", 14, 2, 50), CANDLE),
            "Above 70 is called overbought, below 30 oversold. For the put, 60 or more turns into "
            "40 or less.",
            _rsi, turn=lambda p: p | {"value": 100 - p["value"]},
        ),
        Condition(
            "supertrend", TOOL, "Supertrend",
            (("up", "Supertrend {length}, {times} is up on {candle}-minute candles"),
             ("down", "Supertrend {length}, {times} is down on {candle}-minute candles")),
            (Field("length", "length", 10, 2, 50), Field("times", "times", 3, 0.5, 10, 0.5),
             CANDLE),
            "Follows the price at a distance and flips when the price crosses it.",
            _supertrend,
        ),
        Condition(
            "macd", TOOL, "MACD",
            (("up", "MACD is above its signal line on {candle}-minute candles"),
             ("down", "MACD is below its signal line on {candle}-minute candles")),
            (CANDLE,),
            "The usual 12, 26 and 9. It needs 34 candles, so with 5-minute candles it only starts "
            "after 12:05.",
            _macd,
        ),
        Condition(
            "bollinger", TOOL, "Outside the Bollinger band",
            (("up", "Nifty closed above the upper Bollinger band {length}, {times} on "
                    "{candle}-minute candles"),
             ("down", "Nifty closed below the lower Bollinger band {length}, {times} on "
                      "{candle}-minute candles")),
            (Field("length", "length", 20, 5, 60), Field("times", "times", 2, 0.5, 4, 0.5), CANDLE),
            "The price is unusually far from its own average.",
            _bollinger,
        ),
        Condition(
            "straight", CALM, "Straight or choppy",
            (("least", "Nifty’s path over {minutes} minutes was at least {value}% straight"),
             ("most", "Nifty’s path over {minutes} minutes was at most {value}% straight")),
            (Field("value", "%", 30, 1, 100), Field("minutes", "minutes", 30, 5, 120)),
            "100% is a straight line and 0% ends where it began. Trend rules like straight paths.",
            _straight, directional=False,
        ),
        Condition(
            "range",
            CALM,
            "Size of the day so far",
            (
                ("least", "The day’s range is at least {value} times the usual full day"),
                ("most", "The day’s range is at most {value} times the usual full day"),
            ),
            (Field("value", "times", 1, 0.1, 5, 0.1),),
            "The high minus the low, against the average of the last 5 days. Above 1 it is already "
            "a big day.",
            _day_range,
            directional=False,
        ),
        Condition(
            "vix", CALM, "India VIX",
            (("least", "India VIX is at least {value}"), ("most", "India VIX is at most {value}")),
            (Field("value", "", 13, 5, 90, 0.5),),
            "How much movement the market expects. Options cost more when it is high.",
            _level("vix"), directional=False,
        ),
        Condition(
            "vix_change", CALM, "Change of India VIX in 15 minutes",
            (("least", "India VIX changed by {value}% or more in 15 minutes"),
             ("most", "India VIX changed by {value}% or less in 15 minutes")),
            (Field("value", "%", 1, -20, 20, 0.5),),
            "A minus number is a fall. A rising VIX helps an option you hold.",
            _level("vix_change_15m", 100), directional=False,
        ),
        Condition(
            "burst", CALM, "Sudden burst or quiet",
            (("least", "The last 10 minutes moved at least {value} times as much as the last hour"),
             ("most", "The last 10 minutes moved at most {value} times as much as the last hour")),
            (Field("value", "times", 1.3, 0.1, 5, 0.1),),
            "Above 1 the market is waking up, below 1 it is going quiet. It needs 42 minutes.",
            _level("vol_burst"), directional=False,
        ),
        Condition(
            "expiry", CALM, "Days to expiry",
            (("least", "The option has at least {value} days left"),
             ("most", "The option has at most {value} days left")),
            (Field("value", "days", 3, 0, 10, 0.5),),
            "Close to expiry an option moves faster and loses value faster.",
            _level("days_to_expiry"), directional=False,
        ),
        Condition(
            "put_call", CALM, "Put to call open interest",
            (("above", "Put open interest is at least {value} times call open interest"),
             ("below", "Put open interest is at most {value} times call open interest")),
            (Field("value", "times", 1.2, 0.1, 10, 0.1),),
            "For the 3 strikes on each side of the price. Many read a high number as support. The "
            "replay has no open interest, so a rule with this never buys there.",
            _put_call, turn=lambda p: p | {"value": round(1 / p["value"], 3)},
        ),
    )
}  # fmt: skip


def checked(part) -> dict:
    """One condition as the page sent it, with only what belongs in it."""
    condition = CONDITIONS.get(part.get("what")) if isinstance(part, dict) else None
    if condition is None or part.get("way") not in dict(condition.ways):
        raise CollectorError("One of the conditions is not known.")
    result = {"what": condition.id, "way": part["way"]}
    for field in condition.fields:
        value = part.get(field.id)
        if type(value) not in (int, float) or not field.low <= value <= field.high:
            raise CollectorError(
                f"{condition.name}: {field.unit or field.id} must be from {field.low:g} to "
                f"{field.high:g}."
            )
        if field.choices and value not in field.choices:
            raise CollectorError(f"{condition.name}: pick one of the {field.unit} in the list.")
        if field.step >= 1 and value != int(value):
            raise CollectorError(f"{condition.name}: {field.unit} must be a whole number.")
        result[field.id] = value
    if "fast" in result and result["fast"] >= result["slow"]:
        raise CollectorError(f"{condition.name}: the fast length must be below the slow one.")
    return result


def words(part: dict) -> str:
    text = dict(CONDITIONS[part["what"]].ways)[part["way"]]
    return text.format(**{k: f"{v:g}" for k, v in part.items() if k not in ("what", "way")})


def holds(market: Market, part: dict) -> np.ndarray:
    with np.errstate(all="ignore"):
        found = CONDITIONS[part["what"]].test(market, part["way"], part)
    return found & market.known


def catalogue() -> list[dict]:
    """For the page."""
    return [
        {
            "id": c.id,
            "group": c.group,
            "name": c.name,
            "help": c.help,
            "ways": [{"id": way, "text": text} for way, text in c.ways],
            "fields": [vars(field) for field in c.fields],
        }
        for c in CONDITIONS.values()
    ]
