"""The promotion gate. A model that fails any check stays off the meters."""

from dataclasses import dataclass

import numpy as np

from .account import Year, growth
from .replay import Trade, daily_rupees
from .samples import DaySamples
from .stats import deflated_sharpe

MIN_TRADES = 200
MIN_SKILL = 0.95
MIN_IN_CONDITION, MIN_CONDITIONS = 20, 3
# An assumption, not confirmed by Gautham. A day may lose 10%, so a good method can fall 40% in a
# bad stretch, but one that halves the account is too rough to follow.
DEEPEST_FALL = 0.50


@dataclass(frozen=True)
class Check:
    name: str
    passed: bool
    detail: str


def money(value: float) -> str:
    return f"{'-' if value < 0 else ''}₹{abs(value):,.0f}"


def conditions(days: list[DaySamples]) -> dict:
    """Label each day by whether the market was calm or nervous, and rising or falling."""
    vix = np.array([d.summary[5] for d in days])
    closes = np.array([d.summary[4] for d in days])
    middle = np.nanmedian(vix) if np.isfinite(vix).any() else np.nan
    labels = {}
    for n, day in enumerate(days):
        mood = "nervous" if vix[n] > middle else "calm"
        trend = "rising" if closes[n] >= closes[max(0, n - 20)] else "falling"
        labels[day.date] = f"{mood}, {trend}"
    return labels


def honesty(trades: list[Trade]) -> tuple[float, float, float]:
    """Average confidence, actual win rate, and the gap that chance alone could explain."""
    said = float(np.mean([t.confidence for t in trades]))
    did = float(np.mean([t.won for t in trades]))
    return said, did, max(0.05, 2 * float(np.sqrt(did * (1 - did) / len(trades))))


def backtest_checks(
    trades: list[Trade],
    days: list[DaySamples],
    tried: list[float],
    rivals: dict[str, float],
) -> list[Check]:
    """`rivals` maps the name of each thing to beat to its rupees on the same days."""
    dates = [d.date for d in days]
    daily = daily_rupees(trades, dates)
    total, wide = daily.sum(), daily_rupees(trades, dates, wide=True).sum()
    checks = [
        Check("Makes money after costs", total > 0, money(total)),
        Check("Still makes money if slippage doubles", wide > 0, money(wide)),
    ]
    for name, rupees in rivals.items():
        checks.append(
            Check(f"Beats {name}", total > rupees, f"{money(total)} against {money(rupees)}")
        )
    checks.append(
        Check(f"At least {MIN_TRADES} unseen trades", len(trades) >= MIN_TRADES, f"{len(trades)}")
    )
    labels = conditions(days)
    counts: dict[str, int] = {}
    for trade in trades:
        counts[labels[trade.date]] = counts.get(labels[trade.date], 0) + 1
    enough = sum(n >= MIN_IN_CONDITION for n in counts.values())
    checks.append(
        Check(
            "Trades in several market conditions",
            enough >= MIN_CONDITIONS,
            f"{enough} of 4 conditions have {MIN_IN_CONDITION} or more trades",
        )
    )
    skill = deflated_sharpe(daily, tried)
    checks.append(
        Check(
            "Skill rather than luck, above 95%",
            skill > MIN_SKILL,
            f"{skill:.0%}, allowing for {len(tried)} ideas tried",
        )
    )
    if trades:
        said, did, room = honesty(trades)
        checks.append(
            Check("Honest confidence", abs(said - did) <= room, f"said {said:.0%}, won {did:.0%}")
        )
    else:
        checks.append(Check("Honest confidence", False, "no trades to judge"))
    return checks


def account_checks(years: list[Year], fixed: list[Year]) -> list[Check]:
    """An account that keeps its gains and losses must grow, without a fall nobody would sit out.

    `years` buys every lot it can pay for, where even a good method falls very far at times. So
    the fall is measured in `fixed`, which always trades the lots in config.toml, as the app does.
    """
    average, start = growth(years), years[0].start
    fall = max(year.fall for year in fixed)
    return [
        Check(
            "Grows an account carried from day to day",
            average > 0,
            f"{money(start)} became {money(start * np.exp(average))} in a typical year",
        ),
        Check(
            f"Trading fixed lots, it never falls more than {DEEPEST_FALL:.0%}",
            fall <= DEEPEST_FALL,
            f"deepest fall {fall:.0%}",
        ),
    ]
