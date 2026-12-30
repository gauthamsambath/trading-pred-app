"""Forecasts of the Kronos model as four extra inputs for a trained pair.

Kronos (https://github.com/shiyu-coder/Kronos, MIT) reads past candles and draws possible next
ones. It runs elsewhere, beforehand, and leaves a file for each day, so nothing here needs it.
A forecast only counts from the end of the last candle it has seen.
"""

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import numpy as np

from .features import MINUTES_A_YEAR, NAMES
from .pair import Pair

FILE = "kronos.json"  # the pair, in data/engine/<index>
FOLDER = "kronos"  # beside it, a file for each day with forecasts
INPUTS = ("kronos_move_15m", "kronos_move_60m", "kronos_share_60m", "kronos_size_60m")


@dataclass(frozen=True)
class Forecast:
    """What Kronos expected after the minute `known`. Moves are logarithms of the index."""

    known: int  # the last minute it saw, counted from 9:15
    near: float  # average move over the next `near_minutes`, 15 or fewer when the day ends sooner
    near_minutes: int
    far: float  # and over 60
    far_minutes: int
    share: float  # of the drawn paths that end higher, minus a half
    spread: float  # of the ends of the drawn paths


def inputs(forecasts: list[Forecast], implied_vol: np.ndarray) -> np.ndarray:
    """(side, minute, input), where each minute has the newest forecast made by its end."""
    minute_vol = np.asarray(implied_vol, float) / np.sqrt(MINUTES_A_YEAR)
    table = np.full((2, len(minute_vol), len(INPUTS)), np.nan)
    ordered = sorted(forecasts, key=lambda f: f.known)
    for place, f in enumerate(ordered):
        until = ordered[place + 1].known if place + 1 < len(ordered) else len(minute_vol)
        for minute in range(f.known, min(until, len(minute_vol))):
            size = minute_vol[minute]
            far = size * np.sqrt(f.far_minutes)
            near = f.near / (size * np.sqrt(f.near_minutes))
            for side, way in enumerate((1, -1)):
                row = near * way, f.far / far * way, f.share * way, f.spread / far
                table[side, minute] = row
    return table.astype(np.float32)


class KronosPair(Pair):
    """A pair whose two models see `INPUTS` after the usual ones."""

    INPUTS = (*NAMES, *INPUTS)


@dataclass
class KronosFiles:
    pair: KronosPair
    forecasts: list[Forecast]
    version: str  # which Kronos made them


def load(folder: Path, day: date) -> KronosFiles | None:
    """The pair and the day's forecasts, or nothing when either is not on this computer."""
    file = folder / FOLDER / f"{day}.json"
    if not file.exists() or not (folder / FILE).exists():
        return None
    saved = json.loads(file.read_text(encoding="utf-8"))
    if saved["day"] != str(day):
        raise ValueError("These forecasts are for another day.")
    forecasts = [Forecast(**row) for row in saved["forecasts"]]
    return KronosFiles(KronosPair.load(folder / FILE), forecasts, saved["version"])
