"""Find the chart patterns of the trading books in an index's five-minute candles.

Everything found at a minute uses only candles that had finished by then, so what the screen says
during the day is what a test on past days sees.

A pattern is made of turning points: a high or low from which the price came back by a set number
of usual five-minute ranges. It is `forming` while the price is still inside its lines, and complete
once a five-minute candle closes outside them on the side the books name.

Run `python -m engine.patterns` to measure again what followed each pattern on the past days on
this computer. It rewrites `pattern_records.json`.
"""

import json
import sys
from collections import defaultdict
from collections.abc import Iterable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import date, timedelta
from math import sqrt
from pathlib import Path

import numpy as np

CANDLE = 5  # minutes
SIZES = {"small": 1.5, "large": 3.0}  # usual ranges the price must come back to make a turn
CLOSE = 0.35  # turns this near to each other, as a share of that, count as the same price
LEAST = 15  # minutes a shape must take, so that it can be seen in five-minute candles
USUAL = 75  # five-minute candles in the usual range: one trading day
WARM_UP = 6  # candles needed when yesterday is not known
AHEAD = 30  # minutes after a pattern in which its record is measured
FORMS = 60  # minutes in which a forming pattern is given to break
OPENING = 6  # candles in the opening range
AIMED = ("double", "triple", "head", "triangle", "rectangle", "wedge", "channel", "flag")
RECORDS = Path(__file__).with_name("pattern_records.json")


@dataclass(frozen=True)
class Line:
    minute: float
    price: float
    slope: float = 0.0

    def at(self, minute: float) -> float:
        return self.price + self.slope * (minute - self.minute)


@dataclass(frozen=True)
class Pattern:
    kind: str
    form: str  # which version of it, such as "rising" or "top"
    size: str
    way: int  # 1 when the books expect a rise, -1 for a fall, 0 for a break either way
    minute: int  # the last minute of the candle that completed it, or that made it appear
    forming: bool
    points: tuple[tuple[int, float], ...]  # the turns it is made of, oldest first
    lower: Line
    upper: Line
    slack: float  # how far the price may come back over a broken line

    @property
    def key(self) -> str:
        first = self.points[0][0] if self.points else self.minute
        state = "forming" if self.forming else "complete"
        return f"{self.kind}-{self.form}-{self.size}-{self.way}-{first}-{self.minute}-{state}"

    @property
    def record_name(self) -> str:
        return f"{self.kind}-{self.size}" if self.points else self.kind

    @property
    def broken(self) -> Line:
        """The line a complete pattern closed beyond."""
        return self.upper if self.way > 0 else self.lower

    @property
    def aim(self) -> float | None:
        """Where the books expect the price to go: the height of the pattern, from the break."""
        if self.forming or self.kind not in AIMED:
            return None
        start = self.points[0][0]
        if self.kind == "flag":  # as far again as the fast move before it
            height = abs(self.points[1][1] - self.points[0][1])
        else:
            height = max(self.upper.at(m) - self.lower.at(m) for m in (start, self.minute))
        return self.broken.at(self.minute) + self.way * height

    def failed(self, closes: np.ndarray) -> bool:
        """Whether a five-minute candle has closed back over the broken line since."""
        later = range(self.minute + CANDLE, len(closes), CANDLE)
        return any(self.way * (closes[m] - self.broken.at(m)) < -self.slack for m in later)


@dataclass(frozen=True)
class Turn:
    known: int  # the minute from which it could be seen
    minute: int
    price: float
    way: int  # 1 for a high, -1 for a low


def filled(bars: np.ndarray) -> np.ndarray:
    """Minutes without a price repeat the last close."""
    bars = np.asarray(bars, float).copy()
    good = np.isfinite(bars[:, 3])
    if not good.any():
        return bars[:0]
    last = np.maximum.accumulate(np.where(good, np.arange(len(bars)), -1))
    close = np.where(last >= 0, bars[np.maximum(last, 0), 3], bars[good.argmax(), 0])
    return np.where(np.isfinite(bars), bars, close[:, None])


def candles(bars: np.ndarray) -> np.ndarray:
    """Finished five-minute candles, as rows of open, high, low and close."""
    count = len(bars) // CANDLE
    parts = bars[: count * CANDLE].reshape(count, CANDLE, 4)
    return np.stack(
        [parts[:, 0, 0], parts[:, :, 1].max(1), parts[:, :, 2].min(1), parts[:, -1, 3]], axis=1
    )


def _usual(fives: np.ndarray, before: np.ndarray | None) -> np.ndarray:
    """The usual range of a candle, known after each number of finished candles."""
    ranges = fives[:, 1] - fives[:, 2]
    earlier = before[:, 1] - before[:, 2] if before is not None else np.empty(0)
    total = np.concatenate([[0], np.cumsum(np.concatenate([earlier, ranges]))])
    result = np.full(len(fives) + 1, np.nan)
    for done in range(len(fives) + 1):
        end = len(earlier) + done
        used = min(USUAL, end)
        if used >= (1 if len(earlier) else WARM_UP):
            mean = (total[end] - total[end - used]) / used
            result[done] = mean if mean > 0 else np.nan  # a price that never moved has no shapes
    return result


def _turns(bars: np.ndarray, size: np.ndarray) -> list[Turn]:
    high, low = bars[:, 1], bars[:, 2]
    found, way, top, bottom = [], 0, 0, 0
    for t in range(1, len(bars)):
        if way >= 0 and high[t] > high[top]:
            top = t
        if way <= 0 and low[t] < low[bottom]:
            bottom = t
        if way >= 0 and top < t and high[top] - low[t] >= size[t]:
            found.append(Turn(t, top, high[top], 1))
            way, bottom = -1, t
        elif way <= 0 and bottom < t and high[t] - low[bottom] >= size[t]:
            found.append(Turn(t, bottom, low[bottom], -1))
            way, top = 1, t
    return found


def _shapes(turns: list[Turn], size: float):
    """What the newest turns look like: kind, form, way, turns used, lower and upper line."""
    near, last = CLOSE * size, turns[-1].way
    price = [t.price for t in turns]
    form = "top" if last > 0 else "bottom"

    def between(level: Line, count: int):
        """The line that must break, and the far side of the pattern."""
        used = turns[-count:]
        far = Line(0, (max if last > 0 else min)(t.price for t in used))
        return (kind, form, -last, used, *((level, far) if last > 0 else (far, level)))

    if len(turns) >= 3 and abs(price[-1] - price[-3]) <= near:
        kind = "double"
        yield between(Line(0, price[-2]), 3)
    if len(turns) >= 5:
        left, first, middle, second, right = price[-5:]
        if max(abs(left - middle), abs(middle - right), abs(left - right)) <= near:
            kind = "triple"
            yield between(Line(0, (min if last > 0 else max)(first, second)), 5)
        higher = min(last * (middle - left), last * (middle - right)) > near
        if higher and abs(left - right) <= size:
            kind = "head"
            minutes = turns[-2].minute - turns[-4].minute
            slope = (second - first) / max(minutes, 1)
            yield between(Line(turns[-2].minute, second, slope), 5)
    if len(turns) >= 4:
        used = turns[-4:]
        highs, lows = ([t for t in used if t.way == way] for way in (1, -1))
        up, down = highs[1].price - highs[0].price, lows[1].price - lows[0].price
        up_slope = up / max(highs[1].minute - highs[0].minute, 1)
        down_slope = down / max(lows[1].minute - lows[0].minute, 1)
        flat_top, flat_bottom = abs(up) <= near, abs(down) <= near
        found = None
        if flat_top and flat_bottom:
            found = "rectangle", "flat"
        elif flat_top and down > 0:
            found = "triangle", "ascending"
        elif flat_bottom and up < 0:
            found = "triangle", "descending"
        elif up < -near and down > near:
            found = "triangle", "symmetrical"
        elif up * down > 0 and not flat_top and not flat_bottom:
            rising = up > 0
            narrows = down_slope > 1.3 * up_slope if rising else up_slope < 1.3 * down_slope
            found = "wedge" if narrows else "channel", "rising" if rising else "falling"
        if found:
            upper = Line(highs[1].minute, highs[1].price, up_slope)
            lower = Line(lows[1].minute, lows[1].price, down_slope)
            yield (*found, 0, used, lower, upper)


def _outlines(fives, bars, usual) -> Iterable[Pattern]:
    close = fives[:, 3]
    whole = usual[np.arange(len(bars)) // CANDLE]  # changes only when a candle has finished
    for name, ranges in SIZES.items():
        turns = _turns(bars, np.where(np.isfinite(whole), ranges * whole, np.inf))
        done, levels, shown = set(), set(), 0
        for k in range(1, len(fives)):
            t = CANDLE * k + CANDLE - 1
            while shown < len(turns) and turns[shown].known <= t:
                shown += 1
            size = ranges * usual[k]
            if shown < 3 or not np.isfinite(size):
                continue
            seen, near = turns[:shown], CLOSE * size

            def crossed(line: Line, way: int, k=k, t=t) -> bool:
                now, before = close[k] - line.at(t), close[k - 1] - line.at(t - CANDLE)
                return way * now > 0 >= way * before

            for kind, form, way, used, lower, upper in _shapes(seen, size):
                if upper.at(t) <= lower.at(t) or t - used[0].minute < LEAST:
                    continue
                about = tuple((u.minute, u.price) for u in used), lower, upper, near / 2
                if (kind, shown) not in done:
                    for side in (way,) if way else (1, -1):
                        if crossed(upper if side > 0 else lower, side):
                            done |= {(kind, shown), (kind, shown, "forming")}
                            yield Pattern(kind, form, name, side, t, False, *about)
                            break
                inside = lower.at(t) <= close[k] <= upper.at(t)
                if inside and (kind, shown, "forming") not in done:
                    done.add((kind, shown, "forming"))
                    yield Pattern(kind, form, name, way, t, True, *about)
            if name == "small":
                yield from _levels(seen, near, t, crossed, levels)


def _levels(turns: list[Turn], near: float, t: int, crossed, used: set) -> Iterable[Pattern]:
    """A level is the middle of three or more turns close together."""
    for turn in turns:
        close_by = [x for x in turns if abs(x.price - turn.price) <= near]
        if len(close_by) < 3:
            continue
        level = float(np.mean([x.price for x in close_by]))
        for way in (1, -1):
            key = round(level / near), way, len(turns)
            if key not in used and crossed(Line(0, level + way * near / 2), way):
                used.add(key)
                line, points = Line(0, level), tuple((x.minute, x.price) for x in close_by)
                yield Pattern(
                    "level_break", "flat", "small", way, t, False, points, line, line, near
                )
    last = turns[-1]
    touches = [x for x in turns[:-1] if abs(x.price - last.price) <= near]
    if last.known > t - CANDLE and len(touches) >= 2:
        points = tuple((x.minute, x.price) for x in (*touches, last))
        line = Line(0, float(np.mean([p for _, p in points])))
        yield Pattern(
            "level_bounce", "flat", "small", -last.way, t, False, points, line, line, near
        )


def _breaks(fives, before: np.ndarray | None, usual) -> Iterable[Pattern]:
    """The high and low of yesterday and of the first half hour, and flags."""
    close, done = fives[:, 3], set()
    ranges = {}
    if before is not None:
        ranges["yesterday_break"] = 0, before[:, 2].min(), before[:, 1].max()
    if len(fives) > OPENING:
        first = fives[:OPENING]
        ranges["opening_break"] = OPENING, first[:, 2].min(), first[:, 1].max()
    for k in range(1, len(fives)):
        t = CANDLE * k + CANDLE - 1
        for kind, (start, low, high) in ranges.items():
            for way, level in ((1, high), (-1, low)):
                crossed = way * (close[k] - level) > 0 >= way * (close[k - 1] - level)
                if k >= start and crossed and (kind, way) not in done:
                    done.add((kind, way))
                    slack = CLOSE * SIZES["small"] * np.nan_to_num(usual[k]) / 2
                    lines = Line(0, low), Line(0, high)
                    yield Pattern(kind, "flat", "small", way, t, False, (), *lines, slack)
        if flag := _flag(fives, k, usual[k + 1]):
            yield flag


def _flag(fives: np.ndarray, k: int, usual: float) -> Pattern | None:
    """A fast move, a short rest near its end, and a close beyond the rest."""
    close = fives[:, 3]
    if not np.isfinite(usual):
        return None
    for rest in range(2, 7):
        end = k - rest - 1
        if end < 1:
            return None
        high, low = fives[k - rest : k, 1].max(), fives[k - rest : k, 2].min()
        for length in range(2, 7):
            if end < length:
                break
            pole = close[end] - close[end - length]
            way = 1 if pole > 0 else -1
            small = abs(pole) >= 4 * usual and high - low <= 0.5 * abs(pole)
            if small and (close[k] > high if way > 0 else close[k] < low):
                last = [CANDLE * n + CANDLE - 1 for n in (end - length, end, k)]
                points = (
                    (last[0], float(close[end - length])),
                    (last[1], float(close[end])),
                )
                lines = Line(0, float(low)), Line(0, float(high))
                slack = CLOSE * SIZES["small"] * usual / 2
                form = "bull" if way > 0 else "bear"
                return Pattern("flag", form, "small", way, last[2], False, points, *lines, slack)
    return None


def find(bars: np.ndarray, before: np.ndarray | None = None) -> list[Pattern]:
    """Every pattern in today's minutes, oldest first. `before` is the day before, if known."""
    bars = filled(bars)
    if len(bars) < 2 * CANDLE:
        return []
    fives, earlier = candles(bars), None
    if before is not None and len(before := filled(before)) >= CANDLE:
        earlier = candles(before)
    usual = _usual(fives, earlier)
    found = [*_outlines(fives, bars, usual), *_breaks(fives, earlier, usual)]
    return sorted(found, key=lambda p: p.minute)


# What followed on past days


def _outcome(pattern: Pattern, close: np.ndarray) -> int:
    """How a forming pattern broke within the hour: up, down, or 0 for not yet."""
    last = min(pattern.minute + FORMS, len(close) - 1)
    for m in range(pattern.minute + CANDLE, last + 1, CANDLE):
        if close[m] > pattern.upper.at(m):
            return 1
        if close[m] < pattern.lower.at(m):
            return -1
    return 0


def _day(work: tuple[date, np.ndarray, np.ndarray]) -> list[tuple]:
    day, bars, before = work
    bars, rows, flagged = filled(bars), [], -99
    for p in find(bars, before):
        if p.forming:
            rows.append((day, p.record_name, p.form, p.way, True, _outcome(p, bars[:, 3])))
            continue
        if p.minute + 1 + AHEAD > len(bars) - 1:
            continue
        if p.kind == "flag":
            if p.minute - flagged < AHEAD:
                continue  # the same flag, a candle later
            flagged = p.minute
        # From the open of the next minute, which is the first price anyone could act on.
        moved = p.way * (bars[p.minute + AHEAD, 3] - bars[p.minute + 1, 0])
        rows.append((day, p.record_name, p.form, p.way, False, float(moved)))
    return rows


def measure(days: dict[date, np.ndarray]) -> dict:
    """For each pattern: how often, how often the index went its way in half an hour, how far."""
    full = [d for d in sorted(days) if np.isfinite(days[d][:, 3]).sum() > 300]
    work = [(b, days[b], days[a]) for a, b in zip(full, full[1:], strict=False)]
    with ProcessPoolExecutor() as pool:
        rows = [row for found in pool.map(_day, work, chunksize=40) for row in found]
    complete, forming = defaultdict(list), defaultdict(list)
    for day, name, form, way, still, value in rows:
        if still:
            forming[f"{name}-{form}"].append(value)
        else:
            complete[f"{name}{'+' if way > 0 else '-'}"].append((day, value))
            complete[name].append((day, value))
    result = {"from": str(work[0][0]), "to": str(work[-1][0]), "days": len(work)}
    result["complete"] = {
        name: {
            "times": len(found),
            "right": sum(v > 0 for _, v in found),
            "points": round(sum(v for _, v in found) / len(found), 1),
        }
        for name, found in sorted(complete.items())
    }
    result["forming"] = {
        name: {"times": len(v), "up": v.count(1), "down": v.count(-1)}
        for name, v in sorted(forming.items())
    }
    return result


def sure(right: int, times: int) -> int:
    """1 if past cases went its way clearly more than half of the time, -1 if clearly less,
    and 0 if that could be chance."""
    if not times:
        return 0
    z, share = 1.96, right / times
    middle = (share + z * z / (2 * times)) / (1 + z * z / times)
    reach = z * sqrt(share * (1 - share) / times + z * z / (4 * times**2)) / (1 + z * z / times)
    return 1 if middle - reach > 0.5 else -1 if middle + reach < 0.5 else 0


def records() -> dict:
    return json.loads(RECORDS.read_text(encoding="utf-8"))


def day_before(history: Path, index: str, day: date) -> np.ndarray | None:
    """The last trading day's minutes, if they are on this computer."""
    from .sources import IndexBars, index_days

    first = day - timedelta(days=7)
    months = {f"{d:%Y-%m}" for d in (first, day)}
    files = [file for file in IndexBars(history).files(index) if file.stem in months]
    days = {}
    for file in files:
        days |= {d: bars for d, bars in index_days(file).items() if first <= d < day}
    return days[max(days)] if days else None


def main() -> None:
    from collector import config
    from collector.indexes import INDEXES

    from .sources import IndexBars

    history = Path(sys.argv[1]) if len(sys.argv) > 1 else config.load().history_dir
    bars = IndexBars(history)
    result = {name: measure(bars.days(name)) for name in INDEXES}
    RECORDS.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    for name, found in result.items():
        print(f"{name}, {found['days']} days from {found['from']} to {found['to']}")
        for kind, r in found["complete"].items():
            print(f"  {kind:24}{r['times']:6}{r['right'] / r['times']:7.0%}{r['points']:+8.1f}")
        for kind, r in found["forming"].items():
            up, down = r["up"] / r["times"], r["down"] / r["times"]
            print(f"  forming {kind:32}{r['times']:6}  up {up:4.0%}  down {down:4.0%}")


if __name__ == "__main__":
    main()
