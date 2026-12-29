"""What buying the call or the put at each minute would have earned.

A signal belongs to a finished bar. You then get `delay_minutes` to act, so the order is
filled at the first price of a later bar. The same delay applies to selling at the stop or
the target. This is stricter than assuming a perfect fill at the stop.
"""

from dataclasses import dataclass

import numpy as np

from .costs import round_trip
from .day import EXIT_BAR, FIRST_SIGNAL, LAST_SIGNAL, MINUTES, Day, fill_forward
from .features import column, itm_strike
from .settings import Settings

TARGET, STOP, TIME, TURNED = 1, 2, 3, 4


@dataclass
class Outcomes:
    """Arrays of (side, minute). `net` is premium points for each unit, after every cost."""

    net: np.ndarray  # NaN where the option could not be bought
    won: np.ndarray  # the target came before the stop
    exit_bar: np.ndarray
    reason: np.ndarray
    paid: np.ndarray  # premium paid for each unit, with slippage
    lost_sight: np.ndarray  # price history ended early, so the last known price was used
    price_at_entry: np.ndarray  # premium when bought, before slippage
    touch: np.ndarray  # bar that reached the stop or the target, or the 15:10 bar
    contract: np.ndarray  # position of the option bought in the held prices, or -1
    price: np.ndarray  # (side, minute, contract): last price at the end of each bar
    now_price: np.ndarray  # same shape: what selling gets if SELL is shown at the end of the bar
    now_bar: np.ndarray  # and the bar in which that sale happens, or -1


def outcomes(
    day: Day,
    settings: Settings,
    slippage_times: float = 1.0,
    strikes: np.ndarray | None = None,
) -> Outcomes:
    """`strikes` is (side, minute) and defaults to the first in-the-money ones."""
    shape = (2, MINUTES)
    result = Outcomes(
        np.full(shape, np.nan, np.float32),
        np.zeros(shape, bool),
        np.zeros(shape, np.int16),
        np.zeros(shape, np.int8),
        np.full(shape, np.nan, np.float32),
        np.zeros(shape, bool),
        np.full(shape, np.nan, np.float32),
        np.zeros(shape, np.int16),
        np.full(shape, -1, np.int16),
        *(np.empty((2, MINUTES, 0)),) * 3,
    )
    held: list[dict[int, tuple]] = []
    wait = 1 + settings.delay_minutes
    spot = day.spot[:, 3]
    for side in (0, 1):
        wanted = itm_strike(side, spot, day.step) if strikes is None else strikes[side]
        columns = column(day.strikes, wanted, day.step)
        paths: dict[int, tuple] = {}
        for bar in range(FIRST_SIGNAL, LAST_SIGNAL + 1):
            place = columns[bar]
            if place < 0:
                continue
            if place not in paths:
                paths[place] = _path(day, side, place, settings, slippage_times)
            result.contract[side, bar] = list(paths).index(place)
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
            result.price_at_entry[side, bar] = opens[entry]
            result.touch[side, bar] = EXIT_BAR if first < 0 else entry + first
            result.won[side, bar] = reason == TARGET
            result.exit_bar[side, bar] = max(sell_bar, entry)
            result.reason[side, bar] = reason
        held.append(paths)
    _held_prices(day, result, held, wait)
    return result


def _held_prices(day: Day, result: Outcomes, held: list[dict[int, tuple]], wait: int) -> None:
    """Prices of every option that could have been bought, for the early SELL signal."""
    shape = (2, MINUTES, max(len(paths) for paths in held))
    result.price = np.full(shape, np.nan, np.float32)
    result.now_price = np.full(shape, np.nan, np.float32)
    result.now_bar = np.full(shape, -1, np.int16)
    for side, paths in enumerate(held):
        for number, (place, (opens, _, _, following, _, slip)) in enumerate(paths.items()):
            closes = day.options["close"][side, :, place].astype(float)
            result.price[side, :, number] = fill_forward(closes, 5)
            sold = np.full(MINUTES, -1)
            sold[: EXIT_BAR - wait] = following[wait:EXIT_BAR]
            known = sold >= 0
            got = np.maximum(opens[sold[known]] - slip[sold[known]], 0.05)
            result.now_price[side, known, number] = got
            result.now_bar[side, :, number] = sold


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
