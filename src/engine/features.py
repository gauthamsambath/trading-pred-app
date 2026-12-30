"""What the model sees each minute.

The same function serves the backtest and the live meters. Row `t` uses only bars up to
and including `t`, so a day that is still running gives the same numbers as a finished one.
Values that have a direction are turned round for puts, so "positive" always means "the
market is moving the way this option needs".
"""

import warnings
from dataclasses import dataclass

import numpy as np

from .day import OPEN_MINUTE, Day, Past, fill_forward
from .pricing import CALL, PUT, delta, implied_vol, theta_per_hour
from .settings import Settings

VERSION = 2
STALE = 5  # minutes a price stays usable when nothing newer arrives
OPENING_RANGE = 15
CHEAPER_STRIKES = 15  # how far to look for an affordable option
CHAIN = 3  # strikes each side used for open interest and volume. Dhan's history has only 4
MINUTES_A_YEAR = 252 * 375

NAMES = (
    "is_call",
    # Trend
    "move_1m", "move_5m", "move_15m", "move_30m", "move_60m",
    "from_day_average", "from_day_open", "opening_range", "day_range_position",
    "overnight_gap", "room_to_yesterday_extreme", "yesterday_move", "five_day_move",
    # Volatility
    "implied_vol", "implied_vol_change_15m", "real_vs_implied_vol", "vol_burst",
    "yesterday_range", "vix", "vix_change_day", "vix_change_15m",
    # Options flow
    "put_call_oi", "own_side_oi_change", "other_side_oi_change", "own_volume_share", "skew",
    "futures_premium", "futures_premium_change_15m",
    # The option itself
    "delta", "theta_share", "premium_share", "days_to_expiry", "expiry_day",
    # Calendar
    "minute", "weekday",
)  # fmt: skip


def lag(values: np.ndarray, minutes: int) -> np.ndarray:
    out = np.full(values.shape, np.nan)
    out[minutes:] = values[:-minutes]
    return out


def rolling_sum(values: np.ndarray, minutes: int) -> np.ndarray:
    total = np.cumsum(np.nan_to_num(values), axis=0)
    out = total.copy()
    out[minutes:] -= total[:-minutes]
    return out


def itm_strike(side: int, spot: np.ndarray, step: int) -> np.ndarray:
    """The first in-the-money strike."""
    if side == CALL:
        return np.ceil(spot / step) * step - step
    return np.floor(spot / step) * step + step


def column(strikes: np.ndarray, wanted: np.ndarray, step: int) -> np.ndarray:
    """Position of each wanted strike, or -1 when it is not in the data."""
    with np.errstate(invalid="ignore"):
        place = np.where(np.isfinite(wanted), (wanted - strikes[0]) / step, -1).astype(int)
    return np.where((place >= 0) & (place < len(strikes)), place, -1)


def pick(table: np.ndarray, columns: np.ndarray) -> np.ndarray:
    """One value for each minute from a (minutes, strikes) table."""
    values = table[np.arange(len(table)), np.maximum(columns, 0)]
    return np.where(columns >= 0, values, np.nan)


@dataclass
class Chain:
    """The option chain at the end of each minute."""

    spot: np.ndarray
    close: np.ndarray  # (side, minute, strike), repeated for a few minutes when nothing trades
    middle: np.ndarray  # strike nearest to the index
    forward: np.ndarray
    vol: np.ndarray
    skew: np.ndarray
    years: np.ndarray


def read_chain(day: Day) -> Chain:
    with warnings.catch_warnings(), np.errstate(all="ignore"):
        warnings.simplefilter("ignore", RuntimeWarning)
        return _read_chain(day)


def choose_strikes(day: Day, settings: Settings) -> tuple[np.ndarray, np.ndarray]:
    """The strike to buy at each minute, and whether it may be bought. Both (side, minute).

    The first in-the-money strike, or the nearest cheaper one when that costs too much. Where
    no strike fits, the first in-the-money one is still returned, so the model can learn from
    those minutes without trading them.
    """
    chain = read_chain(day)
    strikes, allowed = np.empty((2, len(day.spot))), np.zeros((2, len(day.spot)), bool)
    for side in (CALL, PUT):
        first = itm_strike(side, chain.spot, day.step)
        strikes[side] = first
        waiting = np.isfinite(first)
        for away in range(CHEAPER_STRIKES + 1):
            strike = first + (1 if side == CALL else -1) * away * day.step
            premium = pick(chain.close[side], column(day.strikes, strike, day.step))
            with np.errstate(all="ignore"):
                cheap = waiting & (premium <= settings.max_premium)
                moves = np.abs(delta(side, chain.forward, strike, chain.years, chain.vol))
                fits = cheap & ((away == 0) | (moves >= settings.min_delta))
            strikes[side] = np.where(fits, strike, strikes[side])
            allowed[side] |= fits
            waiting &= ~cheap  # even cheaper strikes move less, so stop at the first
    return strikes, allowed


def features(day: Day, past: Past, strikes: np.ndarray | None = None) -> np.ndarray:
    """Array of (side, minute, feature). `strikes` defaults to the first in-the-money ones."""
    with warnings.catch_warnings(), np.errstate(all="ignore"):
        warnings.simplefilter("ignore", RuntimeWarning)  # minutes with no data become NaN
        return _features(day, past, strikes)


def _read_chain(day: Day) -> Chain:
    spot = fill_forward(day.spot[:, 3].astype(float), STALE)
    years = day.years_left()
    close = fill_forward(day.options["close"].astype(float), STALE, axis=1)

    middle = np.round(spot / day.step) * day.step
    forwards = []
    for offset in range(-2, 3):
        strike = middle + offset * day.step
        at_strike = column(day.strikes, strike, day.step)
        forwards.append(strike + pick(close[CALL], at_strike) - pick(close[PUT], at_strike))
    forward = np.nanmedian(forwards, axis=0)
    forward = np.where(np.isfinite(forward), forward, spot)

    def vol_at(side, offset):
        strike = middle + offset * day.step
        premium = pick(close[side], column(day.strikes, strike, day.step))
        return implied_vol(side, premium, forward, strike, years)

    vol = np.nanmean([vol_at(CALL, 0), vol_at(PUT, 0)], axis=0)
    skew = (vol_at(PUT, -3) - vol_at(CALL, 3)) / vol
    return Chain(spot, close, middle, forward, vol, skew, years)


def _features(day: Day, past: Past, strikes: np.ndarray | None) -> np.ndarray:
    minutes = np.arange(len(day.spot))
    known = np.isfinite(day.spot[:, 3])
    vix = fill_forward(day.vix.astype(float), 30)
    chain = _read_chain(day)
    spot, close, middle, years = chain.spot, chain.close, chain.middle, chain.years
    forward, vol, skew = chain.forward, chain.vol, chain.skew
    premium_to_spot = (forward / spot - 1) * 1e4

    # The index. Moves are divided by the size expected from implied volatility.
    sigma = np.where(np.isfinite(vol), vol, vix / 100) / np.sqrt(MINUTES_A_YEAR)
    path = np.log(spot)

    def scaled(move, span):
        return move / (sigma * np.sqrt(span))

    seen = np.cumsum(known)
    average = np.cumsum(np.where(known, day.spot[:, 3], 0)) / seen
    high = np.fmax.accumulate(day.spot[:, 1])
    low = np.fmin.accumulate(day.spot[:, 2])
    first_open = day.spot[:, 0][np.isfinite(day.spot[:, 0])][:1]
    day_open = first_open[0] if len(first_open) else np.nan
    range_high = high[OPENING_RANGE - 1]
    range_low = low[OPENING_RANGE - 1]
    beyond = np.where(
        spot > range_high,
        np.log(spot / range_high),
        np.where(spot < range_low, np.log(spot / range_low), 0.0),
    )
    beyond = np.where(np.isfinite(spot) & (minutes >= OPENING_RANGE - 1), beyond, np.nan)

    steps = path - lag(path, 1)

    def realised(span):
        sums, count = rolling_sum(steps**2, span), rolling_sum(np.isfinite(steps) * 1.0, span)
        return np.where(count >= span * 0.7, np.sqrt(sums / count), np.nan)

    day_of_minutes = 375
    days = past.days
    nan = float("nan")
    last = days[-1] if days else None
    gap = np.log(day_open / last.close) if last else nan
    yesterday = np.log(days[-1].close / days[-2].close) if len(days) > 1 else nan
    five = np.log(days[-1].close / days[-6].close) if len(days) > 5 else nan
    yesterday_range = np.log(last.high / last.low) if last else nan
    rooms = (
        np.log((last.high if last else nan) / spot),
        np.log(spot / (last.low if last else nan)),
    )

    # Positioning, on the strikes near the money right now.
    near = np.abs(day.strikes[None, :] - middle[:, None]) <= CHAIN * day.step
    oi = np.where(near, fill_forward(day.options["oi"].astype(float), 15, axis=1), np.nan)
    whole_oi = fill_forward(day.options["oi"].astype(float), 15, axis=1)
    # A strike far away half an hour ago is in live prices but not in the history, so leave it out.
    whole_oi = np.where(near, whole_oi, np.nan)
    earlier = np.stack([lag(whole_oi[side], 30) for side in (CALL, PUT)])
    both = np.isfinite(oi) & np.isfinite(earlier)
    oi_change = np.where(both, oi - earlier, 0).sum(2) / np.where(both, earlier, 0).sum(2)
    oi_total = np.nansum(oi, axis=2)
    put_call = np.log(oi_total[PUT] / oi_total[CALL])
    volume = np.where(near, day.options["volume"], np.nan)
    traded = np.stack([rolling_sum(np.nansum(volume[s], axis=1), 15) for s in (CALL, PUT)])
    share = traded / traded.sum(0)

    ones = np.ones(len(minutes))
    rows = []
    for side in (CALL, PUT):
        way = 1.0 if side == CALL else -1.0
        strike = itm_strike(side, spot, day.step) if strikes is None else strikes[side]
        premium = pick(close[side], column(day.strikes, strike, day.step))
        values = {
            "is_call": ones * (side == CALL),
            **{f"move_{n}m": way * scaled(path - lag(path, n), n) for n in (1, 5, 15, 30, 60)},
            "from_day_average": way * scaled(np.log(spot / average), 60),
            "from_day_open": way * scaled(np.log(spot / day_open), minutes + 1),
            "opening_range": way * scaled(beyond, 60),
            "day_range_position": way * ((spot - low) / (high - low) - 0.5),
            "overnight_gap": way * scaled(gap, day_of_minutes),
            "room_to_yesterday_extreme": scaled(rooms[side], day_of_minutes),
            "yesterday_move": way * scaled(yesterday, day_of_minutes),
            "five_day_move": way * scaled(five, 5 * day_of_minutes),
            "implied_vol": vol,
            "implied_vol_change_15m": vol / lag(vol, 15) - 1,
            "real_vs_implied_vol": realised(60) / sigma,
            "vol_burst": realised(10) / realised(60),
            "yesterday_range": scaled(yesterday_range, day_of_minutes),
            "vix": vix,
            "vix_change_day": vix / (last.vix if last else nan) - 1,
            "vix_change_15m": vix / lag(vix, 15) - 1,
            "put_call_oi": way * np.where(np.isfinite(put_call), put_call, np.nan),
            "own_side_oi_change": oi_change[side],
            "other_side_oi_change": oi_change[1 - side],
            "own_volume_share": share[side],
            "skew": way * skew,
            "futures_premium": way * premium_to_spot,
            "futures_premium_change_15m": way * (premium_to_spot - lag(premium_to_spot, 15)),
            "delta": np.abs(delta(side, forward, strike, years, vol)),
            "theta_share": theta_per_hour(forward, strike, years, vol) / premium,
            "premium_share": premium / spot * 1e4,
            "days_to_expiry": years * 365,
            "expiry_day": ones * (day.date == day.expiry),
            "minute": OPEN_MINUTE + minutes + 1.0,
            "weekday": ones * day.date.weekday(),
        }
        rows.append(np.stack([np.broadcast_to(values[n], len(minutes)) for n in NAMES], axis=1))
    table = np.stack(rows)
    table = np.where(np.isfinite(table), table, np.nan)
    table[:, ~np.isfinite(spot)] = np.nan  # no index price, so no opinion
    return table.astype(np.float32)
