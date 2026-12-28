"""What buying the call or the put at each minute would have earned.

A signal belongs to a finished bar. You then get `delay_minutes` to act, so the order is
filled at the first price of a later bar. The same delay applies to selling at the stop or
the target. This is stricter than assuming a perfect fill at the stop.
"""

from dataclasses import dataclass

import numpy as np

from .costs import round_trip
from .day import EXIT_BAR, FIRST_SIGNAL, LAST_SIGNAL, MINUTES, Day
from .features import column, itm_strike
from .settings import Settings

TARGET, STOP, TIME = 1, 2, 3


@dataclass
class Outcomes:
    """Arrays of (side, minute). `net` is premium points for each unit, after every cost."""

    net: np.ndarray  # NaN where the option could not be bought
    won: np.ndarray  # the target came before the stop
    exit_bar: np.ndarray
    reason: np.ndarray
    paid: np.ndarray  # premium paid for each unit, with slippage
    lost_sight: np.ndarray  # price history ended early, so the last known price was used


def outcomes(day: Day, settings: Settings, slippage_times: float = 1.0) -> Outcomes:
    shape = (2, MINUTES)
    result = Outcomes(
        np.full(shape, np.nan, np.float32),
        np.zeros(shape, bool),
        np.zeros(shape, np.int16),
        np.zeros(shape, np.int8),
        np.full(shape, np.nan, np.float32),
        np.zeros(shape, bool),
    )
    wait = 1 + settings.delay_minutes
    spot = day.spot[:, 3]
    for side in (0, 1):
        columns = column(day.strikes, itm_strike(side, spot))
        paths: dict[int, tuple] = {}
        for bar in range(FIRST_SIGNAL, LAST_SIGNAL + 1):
            place = columns[bar]
            if place < 0:
                continue
            if place not in paths:
                paths[place] = _path(day, side, place, settings, slippage_times)
            opens, highs, lows, next_known, last_known, slip = paths[place]
            entry = bar + wait
            if not np.isfinite(opens[entry]):
                continue  # nobody traded at that moment, so do not pretend to have bought
            paid = opens[entry] + slip[entry]
            window = slice(entry, EXIT_BAR)
            stopped = lows[window] <= paid - settings.stop_points
            reached = highs[window] >= paid + settings.target_points
            touched = stopped | reached
            first = int(touched.argmax()) if touched.any() else -1
            if first < 0:
                reason, leave = TIME, EXIT_BAR
            else:
                # If one bar touches both, assume the stop came first.
                reason = STOP if stopped[first] else TARGET
                leave = min(entry + first + wait, EXIT_BAR)
            sell_bar = next_known[leave]
            if sell_bar < 0:
                sell_bar = last_known
                got = day.options["close"][side, sell_bar, place]
                result.lost_sight[side, bar] = True
            else:
                got = opens[sell_bar]
            got = max(got - slip[sell_bar], 0.05)
            charges = round_trip(paid, got, settings.lot_size) / settings.lot_size
            result.net[side, bar] = got - paid - charges
            result.paid[side, bar] = paid
            result.won[side, bar] = reason == TARGET
            result.exit_bar[side, bar] = max(sell_bar, entry)
            result.reason[side, bar] = reason
    return result


def _path(day: Day, side: int, place: int, settings: Settings, slippage_times: float):
    opens = day.options["open"][side, :, place].astype(float)
    # Comparisons with NaN are false, so a minute without trades triggers nothing.
    highs, lows = day.options["high"][side, :, place], day.options["low"][side, :, place]
    known = np.flatnonzero(np.isfinite(opens))
    following = np.full(MINUTES, -1)
    if len(known):
        spots = np.searchsorted(known, np.arange(MINUTES))
        inside = spots < len(known)
        following[inside] = known[spots[inside]]
    slip = np.full(MINUTES, settings.slippage_points)
    if day.half_spread is not None:
        # Real quotes can only make the assumption stricter.
        slip = np.fmax(slip, day.half_spread[side, :, place])
    last = known[-1] if len(known) else -1
    return opens, highs, lows, following, last, slip * slippage_times
