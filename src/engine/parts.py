"""The parts of a rule. There are four kinds, and every one is a small piece of JSON.

ready        one of the conditions in `conditions`
compare      any value against any other, with a little arithmetic on both sides
candlestick  a candlestick pattern that has just formed
any          a group of the others, of which one is enough
"""

import json
from functools import reduce

import numpy as np

from collector.config import CollectorError

from . import candlesticks, conditions, values
from .conditions import CONDITIONS, Market
from .day import MINUTES
from .track import HEIKIN, SIZES, USUAL, Track
from .values import NUMBER, PLAIN, PRICE, VALUES, size_name

MOST_VALUES = 4  # on one side of a comparison
MOST_ALTERNATIVES = 6
COMPARE, CANDLESTICK, ANY = "compare", "candlestick", "any"
IS = {
    "above": "is above",
    "below": "is below",
    "crosses_above": "crosses above",
    "crosses_below": "crosses below",
}
OTHER = {"above": "below", "below": "above",
         "crosses_above": "crosses_below", "crosses_below": "crosses_above"}  # fmt: skip
SIGNS = {"+": "plus", "-": "minus", "*": "times", "/": "divided by"}
TURNED = {"+": "-", "-": "+"}
NO_MIRROR = (
    "This comparison can’t be turned round for the put by itself: {}. Make one rule for calls and "
    "one for puts."
)


# Checking


def checked(part) -> dict:
    """A part as the page sent it, with only what belongs in it."""
    what = part.get("what") if isinstance(part, dict) else None
    if what == COMPARE:
        return _checked_comparison(part)
    if what == CANDLESTICK:
        return _checked_candlestick(part)
    if what == ANY:
        inside = part.get("of")
        if not isinstance(inside, list | tuple) or not 1 <= len(inside) <= MOST_ALTERNATIVES:
            raise CollectorError(f"Put 1 to {MOST_ALTERNATIVES} conditions in a group.")
        if any(isinstance(p, dict) and p.get("what") == ANY for p in inside):
            raise CollectorError("A group can’t be inside another group.")
        return {"what": ANY, "of": [checked(p) for p in inside]}
    return conditions.checked(part)


def _checked_side(side) -> dict:
    found = side.get("of") if isinstance(side, dict) else None
    signs = side.get("signs", []) if isinstance(side, dict) else None
    if not isinstance(found, list | tuple) or not 1 <= len(found) <= MOST_VALUES:
        raise CollectorError(f"Use 1 to {MOST_VALUES} values on each side of a comparison.")
    if not isinstance(signs, list | tuple) or len(signs) != len(found) - 1:
        raise CollectorError("A sum in a comparison is not complete.")
    if any(sign not in SIGNS for sign in signs):
        raise CollectorError("Use +, −, × or ÷ in a comparison.")
    return {"of": [values.checked(v) for v in found], "signs": list(signs)}


def _checked_comparison(part: dict) -> dict:
    if part.get("is") not in IS:
        raise CollectorError("Choose above, below or crosses.")
    result = {"what": COMPARE, "left": _checked_side(part.get("left")), "is": part["is"],
              "right": _checked_side(part.get("right"))}  # fmt: skip
    left, right = result["left"], result["right"]
    if _is_number(left) and _is_number(right):
        raise CollectorError("A comparison needs something that changes, not only numbers.")
    if left == right:
        raise CollectorError("Both sides of a comparison are the same.")
    kinds = [None if _is_number(side) else _kind(side) for side in (left, right)]
    if PRICE in kinds and any(k not in (PRICE, None) for k in kinds):
        raise CollectorError(
            "One side of a comparison is a price and the other is not, so it means nothing. "
            "Take the distance between two prices first, with a minus."
        )
    return result


def _checked_candlestick(part: dict) -> dict:
    kind = candlesticks.PATTERNS.get(part.get("pattern"))
    if kind is None or part.get("way") not in ("up", "down"):
        raise CollectorError("That candlestick pattern is not known.")
    if part.get("candle") not in SIZES or part.get("style", USUAL) not in (USUAL, HEIKIN):
        raise CollectorError("Pick one of the candle sizes in the list.")
    way = part["way"] if kind.down else "up"
    return {"what": CANDLESTICK, "pattern": part["pattern"], "way": way,
            "candle": part["candle"], "style": part.get("style", USUAL)}  # fmt: skip


# Turning a part round for the put. See `values` for what a kind is.


def _is_number(side: dict) -> bool:
    return len(side["of"]) == 1 and side["of"][0]["id"] == NUMBER


def _no(why: str) -> CollectorError:
    return CollectorError(NO_MIRROR.format(why))


def _turned(side: dict) -> tuple[dict, str | float]:
    """The same side on a chart turned upside down, and its kind. Worked out from left to right."""
    first, *rest = side["of"]
    kind = PLAIN if first["id"] == NUMBER else VALUES[first["id"]].kind
    made, signs = [values.upside_down(first)], []
    for sign, value in zip(side["signs"], rest, strict=True):
        number = value["id"] == NUMBER
        other = PLAIN if number else VALUES[value["id"]].kind
        turned = values.upside_down(value)
        if sign in "+-":
            if kind == PRICE and other == PRICE:
                if sign == "+":
                    raise _no("it adds two prices")
                kind = 0
            elif other == PLAIN:
                if kind != PLAIN:
                    sign = TURNED[sign]
            elif kind == PLAIN or other == PRICE:
                raise _no("it adds things that turn round in different ways")
            elif kind != PRICE:
                kind = kind + other if sign == "+" else kind - other
            elif other != 0:
                raise _no("it adds an indicator to a price")
        elif other == PLAIN:
            if kind == PRICE:
                if not number or not 0.5 <= value["value"] <= 1.5:
                    raise _no("it multiplies or divides a price")
                turned = value | {"value": round(2 - value["value"], 10)}
            elif kind not in (PLAIN, 0):
                raise _no("it multiplies or divides an indicator that is not centred on zero")
        elif other == PRICE and sign == "/" and kind in (PRICE, 0):
            kind = 2 if kind == PRICE else 0
        elif other == 0 and kind in (PLAIN, 0) and (kind == 0 or sign == "*"):
            kind = PLAIN if kind == 0 else 0
        else:
            raise _no("its arithmetic has no opposite")
        made.append(turned)
        signs.append(sign)
    return {"of": made, "signs": signs}, kind


def _kind(side: dict) -> str | float | None:
    """None when that can't be said."""
    try:
        return _turned(side)[1]
    except CollectorError:
        return None


def _negative(side: dict) -> dict:
    """The side times −1."""
    if _is_number(side):
        return {"of": [side["of"][0] | {"value": -side["of"][0]["value"] + 0}], "signs": []}
    if len(side["of"]) >= MOST_VALUES:
        raise _no("it has too many values")
    return {"of": [*side["of"], {"id": NUMBER, "value": -1}], "signs": [*side["signs"], "*"]}


def _mirrored_comparison(part: dict) -> dict:
    (left, one), (right, two) = _turned(part["left"]), _turned(part["right"])
    sides = {"left": left, "right": right}
    if one == PLAIN and two == PLAIN:
        return part | sides
    for plain, kind, name in ((one, two, "left"), (two, one, "right")):
        if plain != PLAIN:
            continue
        if kind == PRICE:
            raise _no("it compares the price with a fixed number")
        if _is_number(sides[name]):
            number = sides[name]["of"][0]
            value = round(kind - number["value"], 10)
            sides[name] = {"of": [number | {"value": value}], "signs": []}
        elif kind == 0:
            sides[name] = _negative(sides[name])
        else:
            raise _no("its two sides turn round in different ways")
        break
    else:
        if one != two:
            raise _no("its two sides turn round in different ways")
    return part | sides | {"is": OTHER[part["is"]]}


def mirrored(part: dict) -> dict:
    """What the put wants when the call wants `part`. The same part when it has no direction."""
    what = part["what"]
    if what == ANY:
        return part | {"of": [mirrored(p) for p in part["of"]]}
    if what == COMPARE:
        return _mirrored_comparison(part)
    if what == CANDLESTICK:
        return part | {"way": "down" if directional(part) and part["way"] == "up" else "up"}
    return CONDITIONS[what].mirrored(part)


def directional(part: dict) -> bool:
    """Whether it says up or down."""
    what = part["what"]
    if what == ANY:
        return any(directional(p) for p in part["of"])
    if what == COMPARE:
        return mirrored(part) != part
    if what == CANDLESTICK:
        return bool(candlesticks.PATTERNS[part["pattern"]].down)
    return CONDITIONS[what].directional


def momentary(part: dict) -> bool:
    """Whether it is true for one minute only, when a candle ends."""
    what = part["what"]
    if what == ANY:
        return all(momentary(p) for p in part["of"])
    return what in (CANDLESTICK, "crossing") or part.get("is", "").startswith("crosses")


def candles_in(part: dict) -> set[int]:
    """The candle sizes it takes from the line of all days. Empty when it does not use that line."""
    if part["what"] == ANY:
        return set().union(*map(candles_in, part["of"]))
    if part["what"] == CANDLESTICK:
        return {part["candle"]}
    if part["what"] == COMPARE:
        found = [v for side in ("left", "right") for v in part[side]["of"] if v["id"] != NUMBER]
        return {v.get("candle", SIZES[-1]) for v in found}
    return set()


def values_in(part: dict) -> list[dict]:
    """Everything it compares, except plain numbers."""
    if part["what"] == ANY:
        return [v for p in part["of"] for v in values_in(p)]
    if part["what"] != COMPARE:
        return []
    return [v for side in ("left", "right") for v in part[side]["of"] if v["id"] != NUMBER]


# Words


def _side_words(side: dict) -> str:
    text = values.words(side["of"][0])
    for n, (sign, value) in enumerate(zip(side["signs"], side["of"][1:], strict=True)):
        before = f"({text})" if n else text
        text = f"{before} {SIGNS[sign]} {values.words(value)}"
    return text


def words(part: dict) -> str:
    what = part["what"]
    if what == ANY:
        if len(part["of"]) == 1:
            return words(part["of"][0])
        return f"either {' or '.join(f'({words(p)})' for p in part['of'])}"
    if what == COMPARE:
        return f"{_side_words(part['left'])} {IS[part['is']]} {_side_words(part['right'])}"
    if what == CANDLESTICK:
        kind = candlesticks.PATTERNS[part["pattern"]]
        heikin = "Heikin Ashi " if part["style"] == HEIKIN else ""
        name = kind.up if part["way"] == "up" else kind.down
        return f"a {name.lower()} has just formed on {heikin}{size_name(part['candle'])} candles"
    return conditions.words(part)


# Working it out


def _side(track: Track, side: dict) -> np.ndarray:
    def apply(total: np.ndarray, step: tuple[str, dict]) -> np.ndarray:
        sign, value = step
        number = values.read(track, value)
        if sign == "+":
            return total + number
        if sign == "-":
            return total - number
        if sign == "*":
            return total * number
        return np.where(number == 0, np.nan, total / number)

    first, *rest = side["of"]
    return reduce(apply, zip(side["signs"], rest, strict=True), values.read(track, first))


def _comparison(track: Track, part: dict) -> np.ndarray:
    with np.errstate(all="ignore"):
        gap = _side(track, part["left"]) - _side(track, part["right"])
        if part["is"] in ("below", "crosses_below"):
            gap = -gap
        now = gap > 0
        if not part["is"].startswith("crosses"):
            return now
        line = gap.ravel()  # the last minute of a day comes just before the first of the next
        return now & np.r_[False, line[:-1] <= 0].reshape(gap.shape)


def _candlestick(track: Track, part: dict) -> np.ndarray:
    size = part["candle"]
    found = candlesticks.find(part["pattern"], part["way"], track.candles(size, part["style"]))
    ends = (np.arange(MINUTES) + 1) % size == 0
    ends[-1] = True
    return (track.by_minute(found, size) == 1) & ends


def holds(market: Market, part: dict) -> np.ndarray:
    """Whether it is true at the end of every minute."""
    what = part["what"]
    if what == ANY:
        return np.logical_or.reduce([holds(market, p) for p in part["of"]])
    if what not in (COMPARE, CANDLESTICK):
        return conditions.holds(market, part)
    track = market.track
    if track is None or not len(track):
        return np.zeros(market.close.shape, bool)
    work = _comparison if what == COMPARE else _candlestick
    table = track.remember(json.dumps(part, sort_keys=True), lambda: work(track, part))
    return market.of_these_days(table) & market.known


def catalogue(shares: bool = False) -> dict:
    """For the page. With `shares`, for the page of the scanner."""
    return {
        "values": values.catalogue(shares),
        "is": [{"id": i, "name": name} for i, name in IS.items()],
        "signs": [{"id": "+", "name": "+"}, {"id": "-", "name": "−"},
                  {"id": "*", "name": "×"}, {"id": "/", "name": "÷"}],
        "sizes": [{"id": s, "name": size_name(s)} for s in SIZES],
        "styles": [{"id": USUAL, "name": "Usual candles"}, {"id": HEIKIN, "name": "Heikin Ashi"}],
        "patterns": [{"id": i, "up": p.up, "down": p.down}
                     for i, p in candlesticks.PATTERNS.items()],
        "most_values": MOST_VALUES,
        "most_alternatives": MOST_ALTERNATIVES,
    }  # fmt: skip
