"""Replay days minute by minute, trading only when the meter would have said BUY."""

from dataclasses import dataclass
from datetime import date

import numpy as np

from .costs import extra_for_size
from .day import FIRST_SIGNAL
from .holding import HoldModel, first_sell, held_minutes
from .outcomes import TURNED
from .risk import DayRisk
from .samples import DaySamples
from .settings import Settings


@dataclass(frozen=True)
class Trade:
    date: date
    side: int
    signal_bar: int
    exit_bar: int
    confidence: float
    won: bool  # the target came before the stop, or would have after an early sale
    reason: int
    lots: int
    rupees: float
    rupees_wide: float  # with slippage doubled


def replay_day(
    day: DaySamples,
    confidence: np.ndarray,
    break_even: float,
    settings: Settings,
    hold: HoldModel | None = None,
) -> list[Trade]:
    """`confidence` is (side, bar). One position at a time. `hold` turns on early SELL."""
    risk = DayRisk(settings.capital, settings.lots)
    trades: list[Trade] = []
    # BUY needs a full minute above the line, so take the weaker of two readings in a row.
    steady = np.minimum(confidence[:, 1:], confidence[:, :-1])
    can_buy = np.isfinite(day.net[:, 1:]) & day.allowed[:, 1:]
    steady = np.where(can_buy & np.isfinite(steady), steady, -1.0)
    price_of_lot = np.nan_to_num(day.paid[:, 1:], nan=np.inf) * settings.lot_size
    bar = 0
    while bar < steady.shape[1]:
        allowed = risk.permission(break_even)
        if allowed is None:
            break
        # An option that costs more than the cash left cannot be bought, however good it looks.
        open_now = np.where(price_of_lot[:, bar:] <= risk.cash, steady[:, bar:], -1.0)
        best = open_now.max(0)
        above = np.flatnonzero(best >= allowed.line)
        if not len(above):
            break
        first = int(above[0])
        side, confident = int(open_now[:, first].argmax()), float(best[first])
        bar += first
        at = bar + 1
        lots = risk.lots_that_fit(float(day.paid[side, at]), settings.lot_size, allowed.lots)
        units = lots * settings.lot_size
        net, net_wide = float(day.net[side, at]), float(day.net_wide[side, at])
        exit_bar, reason = int(day.exit_bar[side, at]), int(day.reason[side, at])
        held = held_minutes(day, side, at, settings) if hold else None
        if (
            held is not None
            and (sell := first_sell(hold.gain(held.inputs), held.bars, settings.stop_points)) >= 0
        ):
            net, net_wide = float(held.net_now[sell]), float(held.net_now_wide[sell])
            exit_bar, reason = int(held.sold_bar[sell]), TURNED
        slip = settings.slippage_points
        rupees = net * units - extra_for_size(lots, settings.lot_size, settings.index.id, slip)
        wide = net_wide * units - extra_for_size(
            lots, settings.lot_size, settings.index.id, 2 * slip
        )
        trade = Trade(
            day.date,
            side,
            at + FIRST_SIGNAL,
            exit_bar,
            confident,
            bool(day.won[side, at]),
            reason,
            lots,
            rupees,
            wide,
        )
        trades.append(trade)
        risk.record(rupees)
        # The next signal can come from the first bar that starts after the sale.
        bar = max(bar + 1, trade.exit_bar - FIRST_SIGNAL)
    return trades


def opening_range_trades(day: DaySamples, settings: Settings, column: int) -> list[Trade]:
    """The simple rule to beat: buy once when the index leaves its first 15-minute range."""
    inside = ~(day.x[:, :, column] > 0)
    signal = np.where(inside, 0.0, 1.0)
    trades = replay_day(day, signal, 0.0, settings)
    return trades[:1]


def random_trades(day: DaySamples, settings: Settings, seed: int = 3) -> list[Trade]:
    """What guessing earns: one call or put at a random minute."""
    random = np.random.default_rng([seed, day.date.toordinal()])
    signal = np.zeros(day.net.shape)
    at = int(random.integers(1, day.net.shape[1]))
    signal[int(random.integers(2)), at - 1 : at + 1] = 1.0
    return replay_day(day, signal, 0.0, settings)[:1]


def daily_rupees(trades: list[Trade], days: list[date], wide: bool = False) -> np.ndarray:
    """Result for each day, zero when nothing was traded."""
    place = {day: n for n, day in enumerate(days)}
    result = np.zeros(len(days))
    for trade in trades:
        result[place[trade.date]] += trade.rupees_wide if wide else trade.rupees
    return result
