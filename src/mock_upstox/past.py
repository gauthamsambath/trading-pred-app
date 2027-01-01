"""Invented one-minute prices of earlier days, so that a price chart has a past in practice."""

import math
import random
from datetime import date, timedelta

from collector import market

DAYS = {"INDEX": 400, "EQ": 400, "FUT": 60}  # for other kinds, which are options, 30
MINUTES = 375
# The usual size of a one-minute move. Options move much more than what they are about.
MOVES = {"INDEX": 0.0004, "EQ": 0.0006, "FUT": 0.0004}
OPTION_DAYS, OPTION_MOVE = 30, 0.006

Candle = tuple[int, float, float, float, float, int]  # minute of the day, prices, units


def _day(key: str, day: date, end: float, kind: str, lot: int) -> list[Candle]:
    """A day that ends at `end`. The same day of the same instrument always looks the same."""
    dice = random.Random(f"{key} {day}")
    move = MOVES.get(kind, OPTION_MOVE) * math.exp(dice.gauss(0, 0.3))
    candles, close = [], end
    for minute in reversed(range(MINUTES)):
        # Mornings and the last hour are busier than midday.
        busy = 0.7 + 0.9 * (2 * minute / MINUTES - 1) ** 2
        start = close * math.exp(-dice.gauss(0, move * busy))
        high = max(start, close) * math.exp(abs(dice.gauss(0, move * busy / 2)))
        low = min(start, close) * math.exp(-abs(dice.gauss(0, move * busy / 2)))
        units = 0 if kind == "INDEX" else lot * int(dice.expovariate(1 / (200 * busy)))
        candles.append(
            (minute, *(round(max(v, 0.05), 2) for v in (start, high, low, close)), units)
        )
        close = start
    return candles[::-1]


def candles(
    key: str, kind: str, lot: int, last_close: float, today: date, first: date, last: date,
    daily: bool, interest: int = 0,
) -> list[list]:  # fmt: skip
    """Newest first, as Upstox sends them. `last_close` is where the day before today ended."""
    result, close = [], last_close
    for back in range(1, DAYS.get(kind, OPTION_DAYS) + 1):
        day = today - timedelta(days=back)
        if day < first:
            break
        if day.weekday() > 4:
            continue
        found = _day(key, day, close, kind, lot)
        if day <= last:
            if daily:
                highs, lows = [c[2] for c in found], [c[3] for c in found]
                prices = [found[0][1], max(highs), min(lows), found[-1][4]]
                result.append(
                    [market.at(day, 0, 0).isoformat(), *prices, sum(c[5] for c in found), interest]
                )
            else:
                start = market.at(day, 9, 15)
                result += [
                    [(start + timedelta(minutes=minute)).isoformat(), *values, 0]
                    for minute, *values in reversed(found)
                ]
        gap = random.Random(f"{key} {day} gap").gauss(0, 5 * MOVES.get(kind, OPTION_MOVE))
        close = max(found[0][1] * math.exp(gap), 0.05)
    return result
