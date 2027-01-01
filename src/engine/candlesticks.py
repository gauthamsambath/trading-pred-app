"""Japanese candlestick patterns, by TA-Lib's definitions of long, short, near and so on.

Only the rising version of each is written down. The falling one is the same picture turned upside
down, so it is looked for on the candles turned upside down.
"""

from dataclasses import dataclass

import numpy as np

from .formulas import shift, sma

Line = np.ndarray


class Shapes:
    """One line of candles. `x.at(n)` is what every candle had `n` candles ago."""

    def __init__(self, o: Line, h: Line, low: Line, c: Line):
        self.o, self.h, self.low, self.c = o, h, low, c
        self.body, self.size = np.abs(c - o), h - low
        self.head, self.foot = np.maximum(o, c), np.minimum(o, c)  # the ends of the body
        self.up, self.down = h - self.head, self.foot - low  # the shadows
        self.white = c >= o
        # What is usual, from the candles before this one.
        self.usual_body = shift(sma(self.body, 10))
        self.usual_size = shift(sma(self.size, 10))
        self.short_size = shift(sma(self.size, 5))
        self.long = self.body > self.usual_body
        self.short = self.body < self.usual_body
        self.doji = self.body <= 0.1 * self.usual_size
        self.no_up = self.up < 0.1 * self.usual_size
        self.no_down = self.down < 0.1 * self.usual_size

    def at(self, n: int) -> "Before":
        return Before(self, n)


class Before:
    def __init__(self, shapes: Shapes, n: int):
        self._shapes, self._n = shapes, n

    def __getattr__(self, name: str) -> Line:
        values = getattr(self._shapes, name)
        moved = shift(values.astype(float), self._n) if self._n else values
        return moved == 1 if values.dtype == bool else moved


def _black(x: Before) -> Line:
    return ~x.white & np.isfinite(x.c)


def engulfing(s: Shapes) -> Line:
    a, b = s.at(1), s.at(0)
    wraps = (b.c >= a.o) & (b.o <= a.c) & ((b.c > a.o) | (b.o < a.c))
    return _black(a) & b.white & wraps


def harami(s: Shapes) -> Line:
    a, b = s.at(1), s.at(0)
    inside = (b.head <= a.head) & (b.foot >= a.foot) & (b.body < a.body)
    return _black(a) & a.long & ~b.long & inside


def hammer(s: Shapes) -> Line:
    a, b = s.at(1), s.at(0)
    low = b.foot <= a.low + 0.2 * a.short_size
    return b.short & (b.down > b.body) & b.no_up & low


def _star(s: Shapes, middle: Line) -> Line:
    a, b, c = s.at(2), s.at(1), s.at(0)
    return (_black(a) & a.long & middle & (b.head < a.foot)
            & c.white & c.long & (c.c > a.c + 0.3 * a.body))  # fmt: skip


def star(s: Shapes) -> Line:
    b = s.at(1)
    return _star(s, ~b.long & np.isfinite(b.usual_body))


def doji_star(s: Shapes) -> Line:
    return _star(s, s.at(1).doji)


def abandoned(s: Shapes) -> Line:
    a, b, c = s.at(2), s.at(1), s.at(0)
    return doji_star(s) & (b.h < a.low) & (b.h < c.low)


def soldiers(s: Shapes) -> Line:
    a, b, c = s.at(2), s.at(1), s.at(0)
    found = a.white & b.white & c.white & a.no_up & b.no_up & c.no_up & c.long
    for first, second in ((a, b), (b, c)):
        found &= (second.c > first.c) & (second.o > first.o)
        found &= second.o <= first.c + 0.2 * first.short_size
        found &= second.body > first.body - 0.6 * first.short_size
    return found


def kicking(s: Shapes) -> Line:
    a, b = s.at(1), s.at(0)
    bare = a.long & a.no_up & a.no_down & b.long & b.no_up & b.no_down
    return bare & _black(a) & b.white & (b.low > a.h)


def pigeon(s: Shapes) -> Line:
    a, b = s.at(1), s.at(0)
    return _black(a) & _black(b) & a.long & ~b.long & (b.o < a.o) & (b.c > a.c)


def sandwich(s: Shapes) -> Line:
    a, b, c = s.at(2), s.at(1), s.at(0)
    same = np.abs(c.c - a.c) <= 0.05 * a.short_size
    return _black(a) & b.white & _black(c) & (b.low > a.c) & same


def tristar(s: Shapes) -> Line:
    a, b, c = s.at(2), s.at(1), s.at(0)
    flat = 0.1 * a.usual_size
    three = (a.body <= flat) & (b.body <= flat) & (c.body <= flat)
    return three & (b.head < a.foot) & (c.foot > b.foot)


def swallow(s: Shapes) -> Line:
    a, b, c, d = (s.at(n) for n in (3, 2, 1, 0))
    blacks = _black(a) & _black(b) & _black(c) & _black(d)
    bare = a.no_up & a.no_down & b.no_up & b.no_down
    third = (c.head < b.foot) & ~c.no_up & (c.h > b.c)
    return blacks & bare & third & (d.h > c.h) & (d.low < c.low)


def doji(s: Shapes) -> Line:
    return s.doji


def spinning(s: Shapes) -> Line:
    return s.short & (s.up > s.body) & (s.down > s.body)


@dataclass(frozen=True)
class Pattern:
    up: str  # its name when it points up
    down: str  # and when it points down. Empty when it says nothing about the direction
    find: object


PATTERNS = {
    "engulfing": Pattern("Bullish engulfing", "Bearish engulfing", engulfing),
    "harami": Pattern("Bullish harami", "Bearish harami", harami),
    "hammer": Pattern("Hammer", "Shooting star", hammer),
    "star": Pattern("Morning star", "Evening star", star),
    "doji_star": Pattern("Morning doji star", "Evening doji star", doji_star),
    "soldiers": Pattern("Three white soldiers", "Three black crows", soldiers),
    "pigeon": Pattern("Homing pigeon", "Falling homing pigeon", pigeon),
    "sandwich": Pattern("Stick sandwich", "Falling stick sandwich", sandwich),
    "kicking": Pattern("Bullish kicking", "Bearish kicking", kicking),
    "abandoned": Pattern("Bullish abandoned baby", "Bearish abandoned baby", abandoned),
    "tristar": Pattern("Bullish tri star", "Bearish tri star", tristar),
    "swallow": Pattern("Concealing baby swallow", "Rising baby swallow", swallow),
    "doji": Pattern("Doji", "", doji),
    "spinning": Pattern("Spinning top", "", spinning),
}


def find(name: str, way: str, candles: tuple[Line, ...]) -> Line:
    """1 at every candle that completes the pattern, otherwise 0."""
    o, h, low, c = candles
    shapes = Shapes(-o, -low, -h, -c) if way == "down" else Shapes(o, h, low, c)
    with np.errstate(all="ignore"):
        return PATTERNS[name].find(shapes).astype(float)
