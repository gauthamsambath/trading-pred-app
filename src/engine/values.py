"""What a comparison on the rules page can look at: prices, chart indicators and plain numbers.

Every value has a kind, which says what it becomes on a chart turned upside down. That is how a rule
for a call is turned into the same rule for a put.

PRICE   a level of the index. High becomes low, and the rest moves with the chart.
PLAIN   the same either way, like the average range.
number  `x` becomes `number - x`: 100 for RSI, where 70 becomes 30, and 0 for MACD.
"""

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from collector.config import CollectorError

from . import formulas as f
from .day import MINUTES
from .track import DAY, HEIKIN, SIZES, USUAL, Track

PRICE, PLAIN = "price", "plain"
BACK = 50  # the most candles to look back
NUMBER = "number"
LARGEST = 1_000_000


@dataclass(frozen=True)
class Setting:
    id: str
    name: str
    usual: float
    low: float = 2
    high: float = 200
    whole: bool = True


@dataclass(frozen=True)
class Value:
    id: str
    group: str
    name: str
    kind: str | float
    make: Callable  # of candles and settings, or of a Track and settings when `daily`
    settings: tuple[Setting, ...] = ()
    lines: tuple[tuple[str, str, str], ...] = ()  # id, name, and the line it becomes upside down
    daily: bool = False  # made from whole days, so it has no candle size
    start: tuple[str, dict] = ("above", {"id": NUMBER, "value": 0})  # a usual comparison
    help: str = ""
    shares: bool = False  # only for the scanner, because the index has no volume


def _n(usual, low=2, high=200, name="candles", id="length") -> Setting:
    return Setting(id, name, usual, low, high)


def _times(usual) -> Setting:
    return Setting("times", "times", usual, 0.1, 10, whole=False)


def _close(what) -> Callable:
    """An indicator of the closes alone."""
    return lambda k, p: what(k[3], *p)


def _high_low(what) -> Callable:
    return lambda k, p: what(k[1], k[2], *p)


def _three(what) -> Callable:
    return lambda k, p: what(k[1], k[2], k[3], *p)


def _average_of(what) -> Callable:
    """The last setting is the length of an average over the rest."""
    return lambda k, p: f.sma(what(k, p[:-1]), p[-1])


# Made from whole days


def _today(track: Track, _) -> dict[str, np.ndarray]:
    days = track.days()
    return {
        "open": np.where(np.isfinite(days[:, :, 3]), days[:, :1, 0], np.nan),
        "high": np.maximum.accumulate(days[:, :, 1], axis=1),
        "low": np.minimum.accumulate(days[:, :, 2], axis=1),
    }


def _opening(track: Track, p) -> dict[str, np.ndarray]:
    days, n = track.days(), p[0]
    out = {"high": days[:, :n, 1].max(1), "low": days[:, :n, 2].min(1)}
    late = np.arange(MINUTES) >= n
    return {k: np.where(late, v[:, None], np.nan) for k, v in out.items()}


def _nth(track: Track, p) -> dict[str, np.ndarray]:
    """One candle of today, from the moment it ended."""
    size, which = p
    first, end = (which - 1) * size, which * size
    days = track.days()
    out = {name: np.full((len(days), MINUTES), np.nan) for name in ("open", "high", "low", "close")}
    if end <= MINUTES:
        part = days[:, first:end]
        ends = part[:, 0, 0], part[:, :, 1].max(1), part[:, :, 2].min(1), part[:, -1, 3]
        late = np.arange(MINUTES) >= end - 1
        out = {k: np.where(late, v[:, None], np.nan) for k, v in zip(out, ends, strict=True)}
    return out


def _by_day(track: Track, made: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    """Values of whole days, seen on the day after."""
    shape = (len(track), MINUTES)
    full = {k: np.r_[v, np.full(len(track) - len(v), np.nan)] for k, v in made.items()}
    return {k: np.broadcast_to(f.shift(v)[:, None], shape) for k, v in full.items()}


def _pivots(track: Track, _) -> dict[str, np.ndarray]:
    _o, h, low, c = track.candles(DAY)
    p, size = (h + low + c) / 3, h - low
    middle = (h + low) / 2
    other = 2 * p - middle
    return _by_day(track, {
        "p": p, "r1": 2 * p - low, "s1": 2 * p - h, "r2": p + size, "s2": p - size,
        "r3": h + 2 * (p - low), "s3": low - 2 * (h - p),
        "top": np.maximum(middle, other), "bottom": np.minimum(middle, other),
        "h3": c + 1.1 * size / 4, "l3": c - 1.1 * size / 4,
        "h4": c + 1.1 * size / 2, "l4": c - 1.1 * size / 2,
    })  # fmt: skip


def _narrow(track: Track, p) -> np.ndarray:
    _o, h, low, _c = track.candles(DAY)
    with np.errstate(all="ignore"):
        share = (h - low) / f.lowest(h - low, p[0])
    return _by_day(track, {"": share})[""]


PRICES, AVERAGES, BANDS = "Price", "Averages", "Bands and trend lines"
LEVELS, MOMENTUM, SIZE = "Levels of the day", "Momentum", "Size and choppiness"

CLOSE = {"id": "price", "line": "close"}
OHLC = (("close", "close", "close"), ("open", "open", "open"), ("high", "high", "low"),
        ("low", "low", "high"))  # fmt: skip
EDGES = (("upper", "upper band", "lower"), ("middle", "middle", "middle"),
         ("lower", "lower band", "upper"))  # fmt: skip
SIGNAL = (("line", "line", "line"), ("signal", "signal line", "signal"))
K_D = (("k", "%K", "k"), ("d", "%D", "d"))


def _average(id: str, name: str, what, usual=20) -> Value:
    return Value(id, AVERAGES, name, PRICE, _close(what), (_n(usual),), start=("below", CLOSE))


def _over(signal: str) -> tuple[str, dict]:
    """The usual comparison of an indicator with its own signal line."""
    return "crosses_above", {"line": signal}


def _number(way: str, value: float) -> tuple[str, dict]:
    return way, {"id": NUMBER, "value": value}


VALUES = {v.id: v for v in (
    Value("price", PRICES, "Nifty’s price", PRICE,
          lambda k, p: dict(zip(("open", "high", "low", "close"), k[:4], strict=True))
          | {"middle": (k[1] + k[2]) / 2, "typical": (k[1] + k[2] + k[3]) / 3},
          lines=(*OHLC, ("middle", "middle of high and low", "middle"),
                 ("typical", "average of high, low and close", "typical")),
          start=("above", {"id": "ema"})),
    Value("body", PRICES, "Candle body", 0, lambda k, p: k[3] - k[0],
          help="Close minus open, in points. Below zero for a red candle."),
    Value("move", PRICES, "Move in points", 0, _close(lambda c, n: c - f.shift(c, n)),
          (_n(10, 1),)),

    _average("sma", "Simple average", f.sma),
    _average("ema", "Exponential average", f.ema),
    _average("wma", "Weighted average", f.wma),
    _average("dema", "Double exponential average", f.dema),
    _average("tema", "Triple exponential average", f.tema),
    _average("tma", "Triangular average", f.tma),
    _average("hma", "Hull average", f.hma),
    _average("kama", "Kaufman average", f.kama, 10),
    _average("mcginley", "McGinley average", f.mcginley, 14),
    _average("linreg", "Linear regression", f.linreg, 14),
    Value("away", AVERAGES, "Distance from the simple average", 0,
          _close(lambda c, n: c - f.sma(c, n)), (_n(20),), help="In points."),

    Value("bollinger", BANDS, "Bollinger Bands", PRICE, _close(f.bollinger), (_n(20), _times(2)),
          EDGES, start=("below", CLOSE)),
    Value("donchian", BANDS, "Donchian channel", PRICE, _high_low(f.donchian), (_n(20, high=250),),
          EDGES, start=("below", CLOSE),
          help="The highest high and lowest low of the candles before."),
    Value("fractal", BANDS, "Fractal bands", PRICE, _high_low(f.fractal_bands), (),
          (("upper", "upper band", "lower"), ("lower", "lower band", "upper")),
          start=("below", CLOSE)),
    Value("supertrend", BANDS, "Supertrend line", PRICE,
          _three(lambda h, low, c, n, t: f.supertrend(h, low, c, n, t)["line"]),
          (_n(10), _times(3)), start=("below", CLOSE)),
    Value("sar", BANDS, "Parabolic SAR", PRICE, _high_low(f.sar),
          (Setting("step", "step", 0.02, 0.001, 0.5, False),
           Setting("most", "most", 0.2, 0.01, 1, False)), start=("below", CLOSE)),
    Value("atr_stop", BANDS, "ATR trailing stop", PRICE, _three(f.atr_stop), (_n(14), _times(3)),
          start=("below", CLOSE)),
    Value("ichimoku", BANDS, "Ichimoku cloud", PRICE, _high_low(f.ichimoku),
          (_n(9, name="fast", id="fast"), _n(26, name="slow", id="slow"),
           _n(52, name="far", id="far")),
          (("top", "top of the cloud", "bottom"), ("bottom", "bottom of the cloud", "top"),
           ("fast", "conversion line", "fast"), ("base", "base line", "base")),
          start=("below", CLOSE)),
    Value("alligator", BANDS, "Alligator", PRICE, _high_low(f.alligator), (),
          (("lips", "lips", "lips"), ("teeth", "teeth", "teeth"), ("jaw", "jaw", "jaw")),
          start=("above", {"line": "teeth"})),

    Value("today", LEVELS, "Today so far", PRICE, _today, (),
          (("open", "open", "open"), ("high", "high", "low"), ("low", "low", "high")), True,
          ("below", CLOSE)),
    Value("opening", LEVELS, "Opening range", PRICE, _opening, (_n(15, 1, 180, "minutes"),),
          (("high", "high", "low"), ("low", "low", "high")), True, ("below", CLOSE)),
    Value("nth", LEVELS, "One candle of today", PRICE, _nth,
          (_n(5, 1, 180, "minutes long", "size"), _n(1, 1, 100, "th candle", "which")), OHLC, True,
          ("below", CLOSE)),
    Value("pivots", LEVELS, "Pivot points", PRICE, _pivots, (),
          (("p", "pivot", "p"), ("r1", "resistance 1", "s1"), ("s1", "support 1", "r1"),
           ("r2", "resistance 2", "s2"), ("s2", "support 2", "r2"), ("r3", "resistance 3", "s3"),
           ("s3", "support 3", "r3"), ("top", "top of the central range", "bottom"),
           ("bottom", "bottom of the central range", "top"), ("h3", "Camarilla H3", "l3"),
           ("l3", "Camarilla L3", "h3"), ("h4", "Camarilla H4", "l4"),
           ("l4", "Camarilla L4", "h4")), True, ("below", CLOSE),
          "From yesterday’s high, low and close."),
    Value("narrow", LEVELS, "Narrow range", PLAIN, _narrow, (_n(7, 2, 60, "days"),), (), True,
          _number("below", 1.05),
          "Yesterday’s range against the smallest of the last days. 1 is the narrowest (NR7)."),

    Value("rsi", MOMENTUM, "RSI", 100, _close(f.rsi), (_n(14),),
          start=_number("crosses_above", 60)),
    Value("rsi_average", MOMENTUM, "Average of RSI", 100, _average_of(_close(f.rsi)),
          (_n(14), _n(9, name="average", id="average")), start=("below", {"id": "rsi"})),
    Value("macd", MOMENTUM, "MACD", 0, _close(f.macd),
          (_n(12, name="fast", id="fast"), _n(26, name="slow", id="slow"),
           _n(9, name="signal", id="signal")),
          (*SIGNAL, ("gap", "histogram", "gap")), start=_over("signal")),
    Value("stochastic", MOMENTUM, "Stochastic", 100, _three(f.stochastic),
          (_n(14), _n(3, 1, name="smoothing", id="smooth"), _n(3, 1, name="signal", id="signal")),
          K_D, start=_over("d")),
    Value("stochastic_rsi", MOMENTUM, "Stochastic RSI", 100, _close(f.stochastic_rsi),
          (_n(14), _n(3, 1, name="smoothing", id="smooth"), _n(3, 1, name="signal", id="signal")),
          K_D, start=_over("d")),
    Value("stochastic_momentum", MOMENTUM, "Stochastic momentum", 0, _three(f.stochastic_momentum),
          (_n(10), _n(3, 1, name="smoothing", id="smooth"), _n(10, name="signal", id="signal")),
          SIGNAL, start=_over("signal")),
    Value("adx", MOMENTUM, "ADX, strength of the trend", PLAIN,
          _three(lambda h, low, c, n: f.adx(h, low, c, n)["adx"]), (_n(14),),
          start=_number("above", 25), help="Above 25 many call it a trend, up or down."),
    Value("di", MOMENTUM, "Directional index", PLAIN, _three(f.adx), (_n(14),),
          (("plus", "+DI", "minus"), ("minus", "−DI", "plus")), start=("above", {"line": "minus"})),
    Value("cci", MOMENTUM, "CCI", 0, _three(f.cci), (_n(20),), start=_number("crosses_above", 100)),
    Value("williams", MOMENTUM, "Williams %R", -100, _three(f.williams), (_n(14),),
          start=_number("crosses_above", -50), help="From −100 at the lows to 0 at the highs."),
    Value("roc", MOMENTUM, "Rate of change, %", 0, _close(f.change), (_n(10, 1),)),
    Value("trix", MOMENTUM, "TRIX, %", 0, _close(f.trix), (_n(15),)),
    Value("aroon", MOMENTUM, "Aroon", PLAIN, _high_low(f.aroon), (_n(25),),
          (("up", "up", "down"), ("down", "down", "up")), start=("above", {"line": "down"})),
    Value("aroon_gap", MOMENTUM, "Aroon oscillator", 0,
          _high_low(lambda h, low, n: f.aroon(h, low, n)["gap"]), (_n(25),)),
    Value("awesome", MOMENTUM, "Awesome oscillator", 0, _high_low(f.awesome)),
    Value("chande", MOMENTUM, "Chande momentum", 0, _close(f.chande), (_n(14),)),
    Value("kst", MOMENTUM, "Know Sure Thing", 0, _close(f.know_sure_thing), (), SIGNAL,
          start=_over("signal")),
    Value("ultimate", MOMENTUM, "Ultimate oscillator", 100, _three(f.ultimate),
          (_n(7, name="short", id="short"), _n(14, name="middle", id="middle"),
           _n(28, name="long", id="long")), start=_number("above", 50)),
    Value("intensity", MOMENTUM, "Trend intensity", 100, _close(f.trend_intensity), (_n(30),),
          start=_number("above", 80)),
    Value("bollinger_place", MOMENTUM, "Bollinger %B", 1,
          _close(lambda c, n, t: f.bollinger(c, n, t)["place"]), (_n(20), _times(2)),
          start=_number("above", 1), help="0 at the lower band and 1 at the upper one."),

    Value("range", SIZE, "Candle range", PLAIN, lambda k, p: k[1] - k[2],
          start=("above", {"id": "atr"}), help="High minus low, in points."),
    Value("true_range", SIZE, "True range", PLAIN, lambda k, p: f.true_range(*k[1:4]),
          start=("above", {"id": "atr"})),
    Value("atr", SIZE, "Average true range", PLAIN, _three(f.atr), (_n(14),),
          start=_number("above", 10), help="In points."),
    Value("natr", SIZE, "Average true range, %", PLAIN,
          _three(lambda h, low, c, n: 100 * f.atr(h, low, c, n) / c), (_n(14),),
          start=_number("above", 0.05)),
    Value("bollinger_width", SIZE, "Bollinger width, %", PLAIN,
          _close(lambda c, n, t: f.bollinger(c, n, t)["width"]), (_n(20), _times(2)),
          start=_number("below", 0.3), help="Small when the price is quiet."),
    Value("vortex", SIZE, "Vortex", PLAIN, _three(f.vortex), (_n(14),),
          (("plus", "VI+", "minus"), ("minus", "VI−", "plus")), start=("above", {"line": "minus"})),
    Value("choppiness", SIZE, "Choppiness", PLAIN, _three(f.choppiness), (_n(14),),
          start=_number("below", 38.2), help="Low in a trend, high when the price goes nowhere."),
    Value("choppiness_average", SIZE, "Average of choppiness", PLAIN,
          _average_of(_three(f.choppiness)), (_n(14), _n(9, name="average", id="average")),
          start=_number("below", 50)),

    Value("volume", SIZE, "Volume", PLAIN, lambda k, p: k[4], shares=True,
          start=("above", {"id": "volume_average"}), help="Shares traded in the candle."),
    Value("volume_average", SIZE, "Average volume of the candles before", PLAIN,
          lambda k, p: f.shift(f.sma(k[4], *p)), (_n(20),), shares=True,
          start=("below", {"id": "volume"})),
)}  # fmt: skip


def size_name(size: int) -> str:
    if size == DAY:
        return "day"
    return f"{size}-minute" if size < 60 else "1-hour"


def checked(value) -> dict:
    """One value as the page sent it, with only what belongs in it."""
    if not isinstance(value, dict):
        raise CollectorError("Pick what to compare.")
    if value.get("id") == NUMBER:
        number = value.get("value")
        if type(number) not in (int, float) or not abs(number) <= LARGEST:
            raise CollectorError("Type a number to compare with.")
        return {"id": NUMBER, "value": number}
    kind = VALUES.get(value.get("id"))
    if kind is None:
        raise CollectorError("One of the values to compare is not known.")
    result = {"id": kind.id}
    if kind.lines:
        if value.get("line") not in {line[0] for line in kind.lines}:
            raise CollectorError(f"{kind.name}: pick one of its lines.")
        result["line"] = value["line"]
    for setting in kind.settings:
        given = value.get(setting.id)
        if type(given) not in (int, float) or not setting.low <= given <= setting.high:
            raise CollectorError(
                f"{kind.name}: {setting.name} must be from {setting.low:g} to {setting.high:g}."
            )
        if setting.whole and given != int(given):
            raise CollectorError(f"{kind.name}: {setting.name} must be a whole number.")
        result[setting.id] = int(given) if setting.whole else given
    if "fast" in result and result["fast"] >= result["slow"]:
        raise CollectorError(f"{kind.name}: the fast length must be below the slow one.")
    if kind.id == "nth" and result["size"] * result["which"] > MINUTES:
        raise CollectorError("There are not that many candles in a day.")
    if not kind.daily:
        if value.get("candle") not in SIZES:
            raise CollectorError(f"{kind.name}: pick one of the candle sizes in the list.")
        if value.get("style", USUAL) not in (USUAL, HEIKIN):
            raise CollectorError(f"{kind.name}: pick one of the kinds of candle in the list.")
        back = value.get("back", 0)
        if type(back) is not int or not 0 <= back <= BACK:
            raise CollectorError(f"Look back from 0 to {BACK} candles.")
        result |= {"candle": value["candle"], "style": value.get("style", USUAL), "back": back}
    return result


def read(track: Track, value: dict) -> np.ndarray:
    """(day, minute) for a checked value."""
    if value["id"] == NUMBER:
        return np.full((len(track), MINUTES), float(value["value"]))
    kind = VALUES[value["id"]]
    numbers = [value[setting.id] for setting in kind.settings]
    with np.errstate(all="ignore"):
        if kind.daily:
            made = kind.make(track, numbers)
            return made[value["line"]] if kind.lines else made
        made = kind.make(track.candles(value["candle"], value["style"]), numbers)
        made = made[value["line"]] if kind.lines else made
    return track.by_minute(made, value["candle"], value["back"])


def upside_down(value: dict) -> dict:
    """The value that takes this one's place on a chart turned upside down."""
    if value["id"] == NUMBER or "line" not in value:
        return value
    turned = {line: other for line, _, other in VALUES[value["id"]].lines}
    return value | {"line": turned[value["line"]]}


def words(value: dict) -> str:
    if value["id"] == NUMBER:
        return f"{value['value']:g}".replace("-", "−")
    kind = VALUES[value["id"]]
    if kind.id == "price":
        text = f"Nifty’s {dict((i, n) for i, n, _ in kind.lines)[value['line']]}"
    else:
        text = kind.name
        if kind.id == "nth":
            text = f"today’s {value['size']}-minute candle number {value['which']}"
        elif kind.settings:
            text += f" ({', '.join(f'{value[s.id]:g}' for s in kind.settings)})"
        if kind.lines:
            text += f" {dict((i, n) for i, n, _ in kind.lines)[value['line']]}"
    if kind.daily:
        return text
    heikin = "Heikin Ashi " if value["style"] == HEIKIN else ""
    text += f" on {heikin}{size_name(value['candle'])} candles"
    if value["back"]:
        text += f", {value['back']} candle{'s' if value['back'] > 1 else ''} earlier"
    return text


def catalogue(shares: bool = False) -> list[dict]:
    """For the page. With `shares`, also what only the scanner can use."""
    return [
        {
            "id": v.id, "group": v.group, "name": v.name, "help": v.help, "daily": v.daily,
            "lines": [{"id": line, "name": name} for line, name, _ in v.lines],
            "settings": [vars(setting) for setting in v.settings],
            "start": {"is": v.start[0], "with": {"id": v.id} | v.start[1]},
        }
        for v in VALUES.values()
        if shares or not v.shares
    ]  # fmt: skip
