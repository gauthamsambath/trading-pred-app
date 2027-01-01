"""Past days in the shape the rules page tests on. Each day is worked out once and kept on disk."""

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import numpy as np

from collector.files import swap

from . import strikes as chosen
from .conditions import INPUTS, Market, carried, earlier_days
from .day import MINUTES, Day, Past
from .features import NAMES, VERSION, choose_strikes, column, features, itm_strike
from .settings import Settings
from .track import Track

LAYOUT = 1  # goes up when the saved arrays change
AROUND = 5  # strikes kept on each side of the first in-the-money one, for rules that choose
PRICES = ("open", "high", "low", "close")


@dataclass
class Days:
    dates: list[date]
    market: Market  # (day, minute)
    place: np.ndarray  # (day, side, minute): the option to buy in `prices`, or -1
    strikes: np.ndarray  # (day, side, minute)
    prices: list[np.ndarray]  # for each day (side, option, minute, open high low close)
    grids: list[np.ndarray] | None = None  # the strikes in `prices`, as (side, option)
    step: int = 50

    def __len__(self) -> int:
        return len(self.dates)

    def buying(self, strike: dict | None) -> tuple[np.ndarray, np.ndarray]:
        """`place` and `strikes` for a rule's own choice of strike."""
        if strike is None:
            return self.place, self.strikes
        place, strikes = np.full(self.place.shape, -1), np.full(self.strikes.shape, np.nan)
        for day, (grids, prices) in enumerate(zip(self.grids, self.prices, strict=True)):
            for side in (0, 1):
                known = np.isfinite(grids[side])
                grid, close = grids[side][known], prices[side, known, :, 3].T
                spot = self.market.close[day]
                found = chosen.wanted(strike, side, spot, grid, close, self.step)
                strikes[day, side] = found
                columns = column(grid, found, self.step)
                place[day, side] = columns
        return place, strikes


def _pack(day: Day, settings: Settings, wide: bool) -> dict[str, np.ndarray]:
    strikes, allowed = choose_strikes(day, settings)
    table = features(day, Past(), strikes)[0]
    place = np.full((2, MINUTES), -1)
    sides, grids = [], []
    for side in (0, 1):
        columns = np.where(allowed[side], column(day.strikes, strikes[side], day.step), -1)
        used = np.unique(columns[columns >= 0])
        if wide:
            near = itm_strike(side, day.spot[:, 3], day.step)
            low, high = np.nanmin(near) - AROUND * day.step, np.nanmax(near) + AROUND * day.step
            used = np.flatnonzero((day.strikes >= low) & (day.strikes <= high))
        grids.append(day.strikes[used])
        place[side] = np.where(columns >= 0, np.searchsorted(used, columns), -1)
        close = carried(day.options["close"][side][:, used].T.astype(float))
        rows = [day.options[name][side][:, used].T for name in PRICES]
        # A minute in which nobody traded keeps the last price.
        sides.append(np.stack([np.where(np.isfinite(r), r, close) for r in rows], axis=2))
    most = max(len(side) for side in sides)
    prices = np.full((2, most, MINUTES, 4), np.nan, np.float32)
    grid = np.full((2, most), np.nan)
    for side in (0, 1):
        prices[side, : len(sides[side])] = sides[side]
        grid[side, : len(sides[side])] = grids[side]
    inputs = table[:, [NAMES.index(name) for name in INPUTS]].astype(np.float32)
    return {
        "spot": day.spot.astype(np.float32),
        "inputs": inputs,
        "place": place.astype(np.int8),
        "strikes": strikes.astype(np.float32),
        "prices": prices,
        **({"grid": grid} if wide else {}),
    }


def load(
    source,
    bars: dict[date, np.ndarray],
    folder: Path,
    settings: Settings,
    tell: Callable[[int, int], None] = lambda *_: None,
    wide: bool = False,
) -> Days | None:
    """Every day with real option prices, oldest first. `bars` has the index on every day, and
    `tell` hears how far it is. With `wide`, more strikes are kept, for rules that choose one."""
    folder.mkdir(parents=True, exist_ok=True)
    items, found = source.items(), []
    for count, item in enumerate(items):
        if count % 10 == 0:
            tell(count, len(items))
        text = f"{LAYOUT}|{VERSION}|{settings.trade_key}|{item.stamp}{'|wide' if wide else ''}"
        key = hashlib.sha256(text.encode()).hexdigest()
        file = folder / f"{item.date}.npz"
        packed = _read(file, key)
        if packed is None:
            day = source.load(item)
            packed = _pack(day, settings, wide) if day else {}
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
    spot = stack("spot")
    track = Track(bars | dict(zip(dates, spot, strict=True)))
    rows = np.array([track.place[day] for day in dates])
    named = {name: inputs[:, :, n] for n, name in enumerate(INPUTS)}
    market = Market(spot, named, earlier, track, rows)
    prices = [packed["prices"] for _, packed in found]
    grids = [packed["grid"] for _, packed in found] if wide else None
    step = settings.index.step
    return Days(dates, market, stack("place"), stack("strikes"), prices, grids, step)


def _read(file: Path, key: str) -> dict[str, np.ndarray] | None:
    try:
        with np.load(file, allow_pickle=False) as saved:
            if str(saved["key"]) != key:
                return None
            return {name: saved[name] for name in saved.files if name != "key"}
    except (OSError, ValueError, KeyError, EOFError):
        return None  # missing or damaged, so it is made again
