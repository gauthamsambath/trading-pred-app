"""Chart indicators on one line of candles, by the formulas most trading apps use.

Each takes arrays and gives arrays of the same length, with NaN until there are enough candles. The
value at a candle never depends on later ones. `tests/test_values.py` holds numbers from TA-Lib.
"""

import numpy as np
from scipy.signal import lfilter

Line = np.ndarray


def shift(x: Line, n: int = 1) -> Line:
    out = np.full(len(x), np.nan)
    if n < len(x):
        out[n:] = x[: len(x) - n]
    return out


def _rows(x: Line, n: int) -> np.ndarray:
    return np.lib.stride_tricks.sliding_window_view(x, n)


def _rolling(x: Line, n: int, what) -> Line:
    out = np.full(len(x), np.nan)
    if n <= len(x):
        out[n - 1 :] = what(_rows(x, n))
    return out


def sma(x: Line, n: int) -> Line:
    return _rolling(x, n, lambda rows: rows.mean(-1))


def std(x: Line, n: int) -> Line:
    return _rolling(x, n, lambda rows: rows.std(-1))


def highest(x: Line, n: int) -> Line:
    return _rolling(x, n, lambda rows: rows.max(-1))


def lowest(x: Line, n: int) -> Line:
    return _rolling(x, n, lambda rows: rows.min(-1))


def total(x: Line, n: int) -> Line:
    return _rolling(x, n, lambda rows: rows.sum(-1))


def follow(x: Line, n: int, share: float) -> Line:
    """An average that begins as the plain one of the first `n` values and then follows."""
    out = np.full(len(x), np.nan)
    known = np.flatnonzero(np.isfinite(x))
    if len(known) < n:
        return out
    first = known[0] + n - 1
    begin = x[known[0] : first + 1].mean()
    out[first] = begin
    out[first + 1 :] = lfilter([share], [1, share - 1], x[first + 1 :], zi=[(1 - share) * begin])[0]
    return out


def ema(x: Line, n: int) -> Line:
    return follow(x, n, 2 / (n + 1))


def wilder(x: Line, n: int) -> Line:
    return follow(x, n, 1 / n)


def wma(x: Line, n: int) -> Line:
    weights = np.arange(1, n + 1) / (n * (n + 1) / 2)
    return _rolling(x, n, lambda rows: rows @ weights)


def dema(x: Line, n: int) -> Line:
    one = ema(x, n)
    return 2 * one - ema(one, n)


def tema(x: Line, n: int) -> Line:
    one = ema(x, n)
    two = ema(one, n)
    return 3 * (one - two) + ema(two, n)


def tma(x: Line, n: int) -> Line:
    return sma(sma(x, (n + 1) // 2), n // 2 + 1)


def hma(x: Line, n: int) -> Line:
    return wma(2 * wma(x, n // 2) - wma(x, n), max(round(n**0.5), 1))


def _steps(x: Line, n: int, shares: Line) -> Line:
    """Like an EMA, with a share of its own for every candle."""
    out = np.full(len(x), np.nan)
    if len(x) <= n:
        return out
    last = float(x[n - 1])
    for t, (value, share) in enumerate(zip(x[n:].tolist(), shares[n:].tolist(), strict=True), n):
        last += share * (value - last)
        out[t] = last
    return out


def kama(x: Line, n: int) -> Line:
    walked = total(np.abs(x - shift(x)), n)
    with np.errstate(all="ignore"):
        straight = np.where(walked > 0, np.abs(x - shift(x, n)) / walked, 1)
    slow, fast = 2 / 31, 2 / 3
    return _steps(x, n, (np.nan_to_num(straight) * (fast - slow) + slow) ** 2)


def mcginley(x: Line, n: int) -> Line:
    out = np.full(len(x), np.nan)
    if len(x) < n:
        return out
    last = float(x[:n].mean())
    out[n - 1] = last
    for t, value in enumerate(x[n:].tolist(), n):
        last += (value - last) / (0.6 * n * (value / last) ** 4)
        out[t] = last
    return out


def linreg(x: Line, n: int) -> Line:
    """Where the best straight line through the last `n` closes ends."""
    place = np.arange(n) - (n - 1) / 2
    weights = 1 / n + place * place[-1] / (place**2).sum()
    return _rolling(x, n, lambda rows: rows @ weights)


def true_range(h: Line, low: Line, c: Line) -> Line:
    last = shift(c)
    return np.fmax(h, last) - np.fmin(low, last)


def atr(h: Line, low: Line, c: Line, n: int) -> Line:
    ranges = true_range(h, low, c)
    if len(ranges):
        ranges[0] = np.nan  # the first candle has none before it
    return wilder(ranges, n)


def rsi(x: Line, n: int) -> Line:
    change = x - shift(x)
    up, down = wilder(np.maximum(change, 0), n), wilder(np.maximum(-change, 0), n)
    with np.errstate(all="ignore"):
        return np.where(up + down == 0, 50, 100 * up / (up + down))


def _share(part: Line, whole: Line, otherwise: float) -> Line:
    """part / whole, and `otherwise` where nothing moved at all."""
    with np.errstate(all="ignore"):
        return np.where(whole == 0, otherwise, part / whole)


def raw_stochastic(h: Line, low: Line, c: Line, n: int) -> Line:
    top, bottom = highest(h, n), lowest(low, n)
    return 100 * _share(c - bottom, top - bottom, 0.5)


def stochastic(h, low, c, n: int, smooth: int, signal: int) -> dict[str, Line]:
    k = sma(raw_stochastic(h, low, c, n), smooth)
    return {"k": k, "d": sma(k, signal)}


def stochastic_rsi(c, n: int, smooth: int, signal: int) -> dict[str, Line]:
    value = rsi(c, n)
    return stochastic(value, value, value, n, smooth, signal)


def stochastic_momentum(h, low, c, n: int, smooth: int, signal: int) -> dict[str, Line]:
    top, bottom = highest(h, n), lowest(low, n)
    away = ema(ema(c - (top + bottom) / 2, smooth), smooth)
    size = ema(ema(top - bottom, smooth), smooth)
    value = 200 * _share(away, size, 0)
    return {"line": value, "signal": ema(value, signal)}


def macd(c, fast: int, slow: int, signal: int) -> dict[str, Line]:
    line = ema(c, fast) - ema(c, slow)
    follows = ema(line, signal)
    return {"line": line, "signal": follows, "gap": line - follows}


def adx(h, low, c, n: int) -> dict[str, Line]:
    up, down = h - shift(h), shift(low) - low
    known = np.isfinite(up)
    rise = np.where(known, np.where((up > down) & (up > 0), up, 0), np.nan)
    fall = np.where(known, np.where((down > up) & (down > 0), down, 0), np.nan)
    size = atr(h, low, c, n)
    plus = 100 * _share(wilder(rise, n), size, 0)
    minus = 100 * _share(wilder(fall, n), size, 0)
    return {"adx": wilder(100 * _share(np.abs(plus - minus), plus + minus, 0), n),
            "plus": plus, "minus": minus}  # fmt: skip


def cci(h, low, c, n: int) -> Line:
    typical = (h + low + c) / 3
    average = sma(typical, n)
    spread = np.full(len(c), np.nan)
    if n <= len(c):
        spread[n - 1 :] = np.abs(_rows(typical, n) - average[n - 1 :, None]).mean(-1)
    return _share(typical - average, 0.015 * spread, 0)


def williams(h, low, c, n: int) -> Line:
    return raw_stochastic(h, low, c, n) - 100


def change(x: Line, n: int) -> Line:
    """In percent."""
    return 100 * (x / shift(x, n) - 1)


def trix(c, n: int) -> Line:
    return change(ema(ema(ema(c, n), n), n), 1)


def aroon(h, low, n: int) -> dict[str, Line]:
    """How recent the highest high and the lowest low are. The newest of equals counts."""
    up = _rolling(h, n + 1, lambda rows: 100 - 100 / n * rows[:, ::-1].argmax(-1))
    down = _rolling(low, n + 1, lambda rows: 100 - 100 / n * rows[:, ::-1].argmin(-1))
    return {"up": up, "down": down, "gap": up - down}


def awesome(h, low) -> Line:
    middle = (h + low) / 2
    return sma(middle, 5) - sma(middle, 34)


def chande(c, n: int) -> Line:
    move = c - shift(c)
    up, down = total(np.maximum(move, 0), n), total(np.maximum(-move, 0), n)
    return 100 * _share(up - down, up + down, 0)


def know_sure_thing(c) -> dict[str, Line]:
    parts = ((10, 10, 1), (15, 10, 2), (20, 10, 3), (30, 15, 4))
    line = sum(weight * sma(change(c, n), m) for n, m, weight in parts)
    return {"line": line, "signal": sma(line, 9)}


def ultimate(h, low, c, short: int, middle: int, long: int) -> Line:
    last = shift(c)
    bought = c - np.fmin(low, last)
    ranges = true_range(h, low, c)
    if len(c):
        bought[0] = ranges[0] = np.nan
    parts = [_share(total(bought, n), total(ranges, n), 0) for n in (short, middle, long)]
    return 100 * (4 * parts[0] + 2 * parts[1] + parts[2]) / 7


def trend_intensity(c, n: int) -> Line:
    """Of the distances from the average in half the time, the share that is above it."""
    away = c - sma(c, n)
    half = max(n // 2, 1)
    up, down = total(np.maximum(away, 0), half), total(np.maximum(-away, 0), half)
    return 100 * _share(up, up + down, 0.5)


def bollinger(c, n: int, times: float) -> dict[str, Line]:
    middle, spread = sma(c, n), times * std(c, n)
    place = 0.5 + _share(c - middle, 2 * spread, 0)
    return {"upper": middle + spread, "middle": middle, "lower": middle - spread,
            "width": 200 * spread / middle, "place": place}  # fmt: skip


def donchian(h, low, n: int) -> dict[str, Line]:
    """Of the candles before this one, so that a close can break out of it."""
    top, bottom = shift(highest(h, n)), shift(lowest(low, n))
    return {"upper": top, "middle": (top + bottom) / 2, "lower": bottom}


def alligator(h, low) -> dict[str, Line]:
    middle = (h + low) / 2
    return {name: shift(wilder(middle, n), ahead)
            for name, n, ahead in (("jaw", 13, 8), ("teeth", 8, 5), ("lips", 5, 3))}  # fmt: skip


def ichimoku(h, low, fast: int, slow: int, far: int) -> dict[str, Line]:
    """The cloud is the one drawn at this candle, made `slow` candles ago."""

    def middle(n):
        return (highest(h, n) + lowest(low, n)) / 2

    quick, base = middle(fast), middle(slow)
    a, b = shift((quick + base) / 2, slow - 1), shift(middle(far), slow - 1)
    return {"fast": quick, "base": base, "top": np.maximum(a, b), "bottom": np.minimum(a, b)}


def fractal_bands(h, low) -> dict[str, Line]:
    """The last high with two lower ones on each side, and the last low with two higher ones."""
    out = {}
    for name, x, sign in (("upper", h, 1), ("lower", low, -1)):
        y = sign * x
        middle = shift(y, 2)
        found = np.ones(len(x), bool)
        for n in (0, 1, 3, 4):
            found &= middle > shift(y, n)
        place = np.maximum.accumulate(np.where(found, np.arange(len(x)), -1))
        out[name] = np.where(place >= 0, sign * middle[np.maximum(place, 0)], np.nan)
    return out


def supertrend(h, low, c, n: int, times: float) -> dict[str, Line]:
    """Its line, and 1 while it is up or -1 while it is down."""
    spread = times * atr(h, low, c, n)
    middle = (h + low) / 2
    line, way = np.full(len(c), np.nan), np.full(len(c), np.nan)
    first = n  # the first candle with an average range
    if len(c) <= first:
        return {"line": line, "way": way}
    highs, lows, closes = (middle + spread).tolist(), (middle - spread).tolist(), c.tolist()
    top, bottom, rising = highs[first], lows[first], closes[first] >= middle[first]
    for t in range(first, len(closes)):
        upper, lower, now, then = highs[t], lows[t], closes[t], closes[t - 1]
        if t > first:
            top = upper if upper < top or then > top else top
            bottom = lower if lower > bottom or then < bottom else bottom
            rising = now >= bottom if rising else now > top
        line[t], way[t] = (bottom, 1) if rising else (top, -1)
    return {"line": line, "way": way}


def atr_stop(h, low, c, n: int, times: float) -> Line:
    """A stop that only moves with the trend, and jumps to the other side when it is crossed."""
    gap = (times * atr(h, low, c, n)).tolist()
    out, closes = np.full(len(c), np.nan), c.tolist()
    last = None
    for t in range(n, len(closes)):
        now, then = closes[t], closes[t - 1]
        if last is None:
            last = now - gap[t]
        elif now > last and then > last:
            last = max(last, now - gap[t])
        elif now < last and then < last:
            last = min(last, now + gap[t])
        else:
            last = now - gap[t] if now > last else now + gap[t]
        out[t] = last
    return out


def sar(h, low, step: float, most: float) -> Line:
    """Parabolic SAR, as Welles Wilder wrote it."""
    out = np.full(len(h), np.nan)
    if len(h) < 2:
        return out
    highs, lows = h.tolist(), low.tolist()
    up = not (lows[0] - lows[1] > max(highs[1] - highs[0], 0))
    far, now = (highs[1], lows[0]) if up else (lows[1], highs[0])
    speed = step
    for t in range(1, len(highs)):
        top, bottom, top_before, bottom_before = highs[t], lows[t], highs[t - 1], lows[t - 1]
        if t == 1:
            top_before, bottom_before = top, bottom
        if (bottom <= now) if up else (top >= now):
            up = not up
            now = max(far, top_before, top) if not up else min(far, bottom_before, bottom)
            out[t] = now
            speed, far = step, top if up else bottom
            now += speed * (far - now)
            now = min(now, bottom_before, bottom) if up else max(now, top_before, top)
            continue
        out[t] = now
        if (top > far) if up else (bottom < far):
            far, speed = top if up else bottom, min(speed + step, most)
        now += speed * (far - now)
        now = min(now, bottom_before, bottom) if up else max(now, top_before, top)
    return out


def vortex(h, low, c, n: int) -> dict[str, Line]:
    size = total(np.where(np.isfinite(shift(c)), true_range(h, low, c), np.nan), n)
    return {"plus": _share(total(np.abs(h - shift(low)), n), size, 1),
            "minus": _share(total(np.abs(low - shift(h)), n), size, 1)}  # fmt: skip


def choppiness(h, low, c, n: int) -> Line:
    size = highest(h, n) - lowest(low, n)
    ranges = np.where(np.isfinite(shift(c)), true_range(h, low, c), np.nan)
    return 100 * np.log10(np.maximum(_share(total(ranges, n), size, n), 1e-9)) / np.log10(n)
