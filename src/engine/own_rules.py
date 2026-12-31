"""Rules you make yourself on the rules page: what one is, how it reads, and where it is kept.

A saved rule never changes. A change makes a new rule, so that its results stay its own.
"""

import hashlib
import json
import logging
import re
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

from collector.config import CollectorError
from collector.files import write_text

from .conditions import CONDITIONS, Market, before, checked, day_average, holds, words
from .day import OPEN_MINUTE

log = logging.getLogger("engine")

FIRST_BAR, LAST_BAR = 4, 370  # minutes that end at 9:20 am and 3:26 pm
SELL_BAR = 374  # whatever is still held is sold at 3:29 pm
MOST_CONDITIONS = 8
# What the page may leave empty, with the lowest and highest number it takes.
CHOICES = {
    "target": ("The profit target", 1, 1000),
    "trail": ("The trailing stop", 1, 500),
    "hold": ("The longest time to hold", 1, 370),
    "most": ("The most trades in a day", 1, 100),
}


@dataclass(frozen=True)
class OwnRule:
    name: str
    side: str  # call, put, or both: the put when everything is the other way round
    when: tuple[dict, ...]
    first: int  # the first and last minute that can lead to a purchase
    last: int
    confirm: int  # minutes in a row
    stop: float
    target: float | None = None
    trail: float | None = None
    hold: int | None = None
    flip: bool = False  # sell when the rule points the other way
    average: bool = False  # sell when the index crosses the day's average
    most: int | None = None
    id: str = ""

    @property
    def mark(self) -> str:
        """The same for two rules that trade the same, whatever they are called."""
        plain = asdict(self)
        plain["when"] = sorted(json.dumps(part, sort_keys=True) for part in self.when)
        del plain["name"], plain["id"]
        return hashlib.sha256(json.dumps(plain, sort_keys=True).encode()).hexdigest()[:16]

    def signals(self, market: Market) -> np.ndarray:
        """1 to buy a call, -1 for a put and 0 for nothing, at the end of every minute."""
        turned = [CONDITIONS[part["what"]].mirrored(part) for part in self.when]
        call = put = np.zeros(market.close.shape, bool)
        if self.side in ("call", "both"):
            call = np.logical_and.reduce([holds(market, part) for part in self.when])
        if self.side in ("put", "both"):
            parts = self.when if self.side == "put" else turned
            put = np.logical_and.reduce([holds(market, part) for part in parts])
        way = call.astype(int) - put
        steady = np.logical_and.reduce([before(way, n) == way for n in range(1, self.confirm)])
        bar = np.arange(way.shape[-1])
        return np.where(steady & (bar >= self.first) & (bar <= self.last), way, 0)

    def leaves(self, market: Market, way: np.ndarray, side: int, first: int) -> np.ndarray:
        """Minutes whose end says to sell an option bought in minute `first`. Side 0 is a call."""
        out = np.zeros(way.shape, bool)
        if self.flip:
            out |= way == (-1 if side == 0 else 1)
        if self.average:
            above = market.close > day_average(market)
            out |= above != above[..., first - 1, None]
        out[..., :first] = False
        return out

    def text(self) -> dict[str, str]:
        """The whole rule in words."""
        parts = {"call": self.when, "put": self.when}
        if self.side == "both":
            parts["put"] = [CONDITIONS[part["what"]].mirrored(part) for part in self.when]
        result = {}
        for side in ("call", "put") if self.side == "both" else (self.side,):
            result[side] = "; and ".join(words(part) for part in parts[side])
        time = f"Between {clock(self.first)} and {clock(self.last)}"
        if self.confirm > 1:
            time += f", when it stays true for {self.confirm} minutes in a row"
        if self.most:
            time += f". At most {self.most} trade{'s' if self.most > 1 else ''} a day"
        sells = [f"{self.stop:g} points below the price paid"]
        if self.trail:
            sells.append(f"{self.trail:g} points below the best price since")
        if self.target:
            sells.append(f"{self.target:g} points above the price paid")
        if self.hold:
            sells.append(f"after {self.hold} minutes")
        if self.flip:
            sells.append("when the rule says the opposite")
        if self.average:
            sells.append("when Nifty crosses the day’s average")
        return result | {"time": f"{time}.", "sell": f"{', or '.join(sells)}, or at 3:29 pm."}


def clock(bar: int) -> str:
    """The time a minute ends."""
    hour, minute = divmod(OPEN_MINUTE + bar + 1, 60)
    return f"{(hour - 1) % 12 + 1}:{minute:02d}"


def read(values, name: str | None = None) -> OwnRule:
    """A rule as the page or a file gives it. Anything odd is refused with a reason."""
    if not isinstance(values, dict):
        raise CollectorError("That is not a rule.")
    name = str(values.get("name") or "" if name is None else name).strip()
    if len(name) > 40:
        raise CollectorError("Keep the name to 40 letters or fewer.")
    if values.get("side") not in ("call", "put", "both"):
        raise CollectorError("Choose whether the rule buys calls, puts or both.")
    parts = values.get("when")
    if not isinstance(parts, list | tuple) or not parts:
        raise CollectorError("Add at least one condition.")
    if len(parts) > MOST_CONDITIONS:
        raise CollectorError(f"Use at most {MOST_CONDITIONS} conditions.")
    when = tuple(checked(part) for part in parts)
    if values["side"] == "both" and not any(CONDITIONS[p["what"]].directional for p in when):
        raise CollectorError(
            "Nothing here says up or down, so the rule can’t choose between a call and a put. "
            "Add a condition from Price and trend, or buy only calls or only puts."
        )
    first = _whole(values.get("first"), "The first time", FIRST_BAR, LAST_BAR)
    last = _whole(values.get("last"), "The last time", FIRST_BAR, LAST_BAR)
    if first > last:
        raise CollectorError("The first time must be before the last time.")
    confirm = _whole(values.get("confirm", 1), "Minutes in a row", 1, 15)
    stop = _number(values.get("stop"), "The stop", 1, 250)
    more = {}
    for key, (label, low, high) in CHOICES.items():
        given = values.get(key)
        check = _whole if key in ("hold", "most") else _number
        more[key] = None if given is None else check(given, label, low, high)
    for key in ("flip", "average"):
        more[key] = values.get(key) is True
    return OwnRule(name, values["side"], when, first, last, confirm, stop, **more)


def _number(value, label: str, low: float, high: float) -> float:
    if type(value) not in (int, float) or not low <= value <= high:
        raise CollectorError(f"{label} must be a number from {low} to {high}.")
    return value


def _whole(value, label: str, low: int, high: int) -> int:
    if _number(value, label, low, high) != int(value):
        raise CollectorError(f"{label} must be a whole number.")
    return int(value)


class Shelf:
    """Your saved rules, one small file each, and how many different ones you have tested."""

    def __init__(self, home: Path, index: str = "NIFTY"):
        self.folder = home / "data" / "engine" / index / "own-rules"
        self._tries = self.folder / "tested" / "tested.json"

    def names(self) -> list[str]:
        return sorted(file.stem for file in self.folder.glob("own-*.json"))

    def rules(self) -> list[OwnRule]:
        found = []
        for name in self.names():
            try:
                values = json.loads((self.folder / f"{name}.json").read_text(encoding="utf-8"))
                found.append(OwnRule(**(vars(read(values)) | {"id": name})))
            except (OSError, ValueError, CollectorError) as error:
                log.warning("Your rule in %s.json could not be used: %s", name, error)
        return found

    def save(self, rule: OwnRule) -> OwnRule:
        if not rule.name:
            raise CollectorError("Give the rule a name first.")
        for old in self.rules():
            if old.name.lower() == rule.name.lower():
                raise CollectorError(
                    "You already have a rule with that name. Saved rules never change, so give "
                    "this one another name."
                )
        short = re.sub(r"[^a-z0-9]+", "-", rule.name.lower()).strip("-") or "rule"
        made = OwnRule(**(vars(rule) | {"id": f"own-{short[:30]}-{rule.mark[:6]}"}))
        write_text(self.folder / f"{made.id}.json", json.dumps(asdict(made), indent=1))
        return made

    def remove(self, id: str) -> None:
        """Take it out of the lists. The file is kept in the folder `removed`."""
        if id not in self.names():
            raise CollectorError("That rule is not here any more.")
        kept = self.folder / "removed"
        kept.mkdir(exist_ok=True)
        (self.folder / f"{id}.json").replace(kept / f"{id}.json")

    def tested(self) -> dict[str, list[str]]:
        """The marks of every rule tested on the older days and on the newest ones."""
        try:
            saved = json.loads(self._tries.read_text(encoding="utf-8"))
            return {kind: list(saved[kind]) for kind in ("older", "newest")}
        except (OSError, ValueError, KeyError, TypeError):
            return {"older": [], "newest": []}

    def count(self, rule: OwnRule, kind: str) -> dict[str, list[str]]:
        tested = self.tested()
        if rule.mark not in tested[kind]:
            tested[kind].append(rule.mark)
            write_text(self._tries, json.dumps(tested))
        return tested
