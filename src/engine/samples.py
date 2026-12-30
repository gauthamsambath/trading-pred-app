"""Build and cache what the model learns from: features and trade results for each day."""

import hashlib
import logging
from dataclasses import dataclass, fields
from datetime import date
from pathlib import Path

import numpy as np

from collector.files import swap

from .day import EXIT_BAR, FIRST_SIGNAL, LAST_SIGNAL, DaySummary, Past
from .features import VERSION, choose_strikes, features
from .outcomes import outcomes
from .settings import Settings
from .sources import Item

log = logging.getLogger("engine")

LAYOUT = 4  # goes up when the saved arrays change

BARS = np.arange(FIRST_SIGNAL, LAST_SIGNAL + 1)
WINDOW = slice(FIRST_SIGNAL, LAST_SIGNAL + 1)
AFTER = slice(LAST_SIGNAL + 1, EXIT_BAR)


@dataclass
class DaySamples:
    """Arrays of (side, signal bar). Bar 0 here is the first bar allowed to give a signal."""

    date: date
    x: np.ndarray  # (side, bar, feature)
    net: np.ndarray
    net_wide: np.ndarray  # the same trades with slippage doubled
    won: np.ndarray
    exit_bar: np.ndarray
    reason: np.ndarray
    paid: np.ndarray
    allowed: np.ndarray  # an option within the price limit was found
    lost_sight: np.ndarray
    summary: tuple
    half_spread: float  # typical measured half spread, NaN without quotes
    # For the early SELL signal. The three price arrays are (side, minute, contract).
    x_after: np.ndarray  # features after the last buying time, while a trade can still be open
    price_at_entry: np.ndarray
    touch: np.ndarray
    contract: np.ndarray
    price: np.ndarray
    now_price: np.ndarray
    now_price_wide: np.ndarray
    now_bar: np.ndarray

    @property
    def x_all(self) -> np.ndarray:
        """Features from the first signal bar until everything is sold."""
        return np.concatenate([self.x, self.x_after], axis=1)

    @property
    def usable(self) -> np.ndarray:
        return np.isfinite(self.net) & np.isfinite(self.x[:, :, 1:]).any(2)

    @property
    def digest(self) -> str:
        found = hashlib.sha256(self.date.isoformat().encode())
        for array in (self.x, self.net, self.net_wide, self.won, self.exit_bar):
            found.update(np.ascontiguousarray(array).tobytes())
        return found.hexdigest()[:16]


def _summary(values: tuple) -> DaySummary:
    return DaySummary(date.fromordinal(int(values[0])), *(float(v) for v in values[1:]))


class SampleStore:
    def __init__(self, folder: Path, settings: Settings):
        self._folder, self._settings = folder, settings

    def build(self, source) -> list[DaySamples]:
        """Every usable day, oldest first. Only days that changed are worked out again."""
        self._folder.mkdir(parents=True, exist_ok=True)
        items = source.items()
        past, result, fresh = Past(), [], 0
        for count, item in enumerate(items, 1):
            path = self._folder / f"{item.date}.npz"
            key = self._key(item, past)
            sample = self._read(path, key)
            if sample is None:
                sample = self._make(source, item, past)
                self._write(path, key, item, sample)
                fresh += 1
                if fresh % 100 == 0:
                    log.info("Prepared %s of %s days", count, len(items))
            if sample.x.size:
                past = Past((past.days + [_summary(sample.summary)])[-Past.KEEP :])
                result.append(sample)
        log.info("%s usable days, %s newly prepared", len(result), fresh)
        return result

    def _key(self, item: Item, past: Past) -> str:
        text = f"{LAYOUT}|{VERSION}|{self._settings.trade_key}|{item.stamp}|{past.days}"
        return hashlib.sha256(text.encode()).hexdigest()

    def _make(self, source, item: Item, past: Past) -> DaySamples:
        day = source.load(item)
        if day is None:
            # Remember that the day is unusable, so it is not loaded every evening.
            none = np.empty((2, 0))
            return DaySamples(
                item.date, np.empty((2, 0, 0)), *(none,) * 8, (), np.nan, *(none,) * 8
            )
        strikes, allowed = choose_strikes(day, self._settings)
        normal = outcomes(day, self._settings, 1, strikes)
        wide = outcomes(day, self._settings, 2, strikes)
        summary = past.after(day).days[-1]
        spread = np.nan
        if day.half_spread is not None and np.isfinite(day.half_spread).any():
            spread = float(np.nanmedian(day.half_spread))
        table = features(day, past, strikes)
        return DaySamples(
            item.date,
            table[:, WINDOW],
            normal.net[:, WINDOW],
            wide.net[:, WINDOW],
            normal.won[:, WINDOW],
            normal.exit_bar[:, WINDOW],
            normal.reason[:, WINDOW],
            normal.paid[:, WINDOW],
            allowed[:, WINDOW],
            normal.lost_sight[:, WINDOW],
            (
                summary.date.toordinal(),
                summary.open,
                summary.high,
                summary.low,
                summary.close,
                summary.vix,
            ),
            spread,
            table[:, AFTER],
            normal.price_at_entry[:, WINDOW],
            normal.touch[:, WINDOW],
            normal.contract[:, WINDOW],
            normal.price,
            normal.now_price,
            wide.now_price,
            normal.now_bar,
        )

    @staticmethod
    def _write(path: Path, key: str, item: Item, sample: DaySamples) -> None:
        values = {f.name: getattr(sample, f.name) for f in fields(sample) if f.name != "date"}
        temporary = path.with_suffix(".tmp")
        with temporary.open("wb") as file:
            np.savez(file, key=np.array(key), **values)
        swap(temporary, path)

    @staticmethod
    def _read(path: Path, key: str) -> DaySamples | None:
        if not path.exists():
            return None
        try:
            with np.load(path, allow_pickle=False) as saved:
                if str(saved["key"]) != key:
                    return None
                values = {f.name: saved[f.name] for f in fields(DaySamples) if f.name != "date"}
        except (OSError, ValueError, KeyError):
            return None  # a damaged file is simply made again
        values["summary"] = tuple(values["summary"].tolist())
        values["half_spread"] = float(values["half_spread"])
        return DaySamples(date.fromisoformat(path.stem), **values)
