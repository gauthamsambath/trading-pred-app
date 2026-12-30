"""Past days in the shape the rules page tests on. Each day is worked out once and kept on disk."""

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import numpy as np

from collector.files import swap

from .conditions import INPUTS, Market, carried, earlier_days
from .day import MINUTES, Day, Past
from .features import NAMES, VERSION, choose_strikes, column, features
from .settings import Settings

LAYOUT = 1  # goes up when the saved arrays change
PRICES = ("open", "high", "low", "close")


@dataclass
class Days:
    dates: list[date]
    market: Market  # (day, minute)
    place: np.ndarray  # (day, side, minute): the option to buy in `prices`, or -1
    strikes: np.ndarray  # (day, side, minute)
    prices: list[np.ndarray]  # for each day (side, option, minute, open high low close)

    def __len__(self) -> int:
        return len(self.dates)


def _pack(day: Day, settings: Settings) -> dict[str, np.ndarray]:
    strikes, allowed = choose_strikes(day, settings)
    table = features(day, Past(), strikes)[0]
    place = np.full((2, MINUTES), -1)
    sides = []
    for side in (0, 1):
        columns = np.where(allowed[side], column(day.strikes, strikes[side], day.step), -1)
        used = np.unique(columns[columns >= 0])
        place[side] = np.where(columns >= 0, np.searchsorted(used, columns), -1)
        close = carried(day.options["close"][side][:, used].T.astype(float))
        rows = [day.options[name][side][:, used].T for name in PRICES]
        # A minute in which nobody traded keeps the last price.
        sides.append(np.stack([np.where(np.isfinite(r), r, close) for r in rows], axis=2))
    most = max(len(side) for side in sides)
    prices = np.full((2, most, MINUTES, 4), np.nan, np.float32)
    for side in (0, 1):
        prices[side, : len(sides[side])] = sides[side]
    inputs = table[:, [NAMES.index(name) for name in INPUTS]].astype(np.float32)
    return {
        "spot": day.spot.astype(np.float32),
        "inputs": inputs,
        "place": place.astype(np.int8),
        "strikes": strikes.astype(np.float32),
        "prices": prices,
    }


def load(
    source,
    bars: dict[date, np.ndarray],
    folder: Path,
    settings: Settings,
    tell: Callable[[int, int], None] = lambda *_: None,
) -> Days | None:
    """Every day with real option prices, oldest first. `bars` has the index on every day, and
    `tell` hears how far it is."""
    folder.mkdir(parents=True, exist_ok=True)
    items, found = source.items(), []
    for count, item in enumerate(items):
        if count % 10 == 0:
            tell(count, len(items))
        text = f"{LAYOUT}|{VERSION}|{settings.trade_key}|{item.stamp}"
        key = hashlib.sha256(text.encode()).hexdigest()
        file = folder / f"{item.date}.npz"
        packed = _read(file, key)
        if packed is None:
            day = source.load(item)
            packed = _pack(day, settings) if day else {}
            temporary = file.with_suffix(".tmp")
            with temporary.open("wb") as out:
                np.savez_compressed(out, key=np.array(key), **packed)
            swap(temporary, file)
        if packed:
            found.append((item.date, packed))
    if not found:
        return None
    dates = [day for day, _ in found]

    def stack(name: str) -> np.ndarray:
        return np.stack([packed[name] for _, packed in found])

    inputs = stack("inputs")
    earlier = np.array([earlier_days(bars, day) for day in dates])
    market = Market(
        stack("spot"), {name: inputs[:, :, n] for n, name in enumerate(INPUTS)}, earlier
    )
    prices = [packed["prices"] for _, packed in found]
    return Days(dates, market, stack("place"), stack("strikes"), prices)


def _read(file: Path, key: str) -> dict[str, np.ndarray] | None:
    try:
        with np.load(file, allow_pickle=False) as saved:
            if str(saved["key"]) != key:
                return None
            return {name: saved[name] for name in saved.files if name != "key"}
    except (OSError, ValueError, KeyError, EOFError):
        return None  # missing or damaged, so it is made again
