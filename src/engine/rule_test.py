"""How one of your own rules would have done on past days, with your money rules.

Each year starts with the same money. Every trade buys as many whole lots as the balance pays for.
When a day's loss reaches 10%, everything is sold and the day is over. Profit has no limit.

A past day cannot prove a rule, because with enough tries some useless rule looks good. So the
newest days are kept apart for a second look, and the more rules you have tried, the more a result
has to show.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date

import numpy as np
from scipy.stats import norm

from collector.config import CollectorError

from .conditions import Market
from .costs import ORDER_LIMIT, SLIPPAGE_PER_LOT, round_trip
from .own_rules import FIRST_BAR, LAST_BAR, SELL_BAR, OwnRule, clock
from .rule_days import Days
from .settings import Settings

NEWEST = date(2026, 1, 1)  # days from here on are only for the second look
SLIP = 0.25  # points lost to the spread on each side, as in the Nifty 50 order book
WIDE = 1.0  # and when prices are worse
DAY_LOSS = 0.10
FEW_TRADES = 30
BEST = 5  # a rule that lives from this many trades is fragile
POINTS = 300  # the most points in the chart


@dataclass
class Trade:
    day: int
    side: int  # 0 call, 1 put
    option: int
    signal: int
    bought: int  # minute
    sold: int
    paid: float  # prices before slippage
    got: float
    why: str


def trades(
    rule: OwnRule, market: Market, way: np.ndarray, days: Days, day: int, sells=None, place=None
) -> Iterator[Trade]:
    """One lot after another through a day, without any money limits. `sells` and `place` are the
    day's part of what `rule.sells` and `days.buying` gave, when they were asked already."""
    if place is None:
        place = days.buying(rule.strike)[0][day]
    t, made = FIRST_BAR, 0
    signals = np.flatnonzero(way)
    while made < (rule.most or 999):
        later = signals[signals >= t]
        if not len(later) or later[0] > LAST_BAR:
            return
        t = int(later[0])
        side = 0 if way[t] > 0 else 1
        option, start = place[side, t], t + 1
        prices = days.prices[day][side, option] if option >= 0 else None
        if prices is None or not prices[start, 0] > 0:
            t += 1
            continue
        paid = float(prices[start, 0])
        leaves = rule.leaves(market, way, side, start, sells)
        sold, got, why = _sale(rule, leaves, prices, start, paid)
        yield Trade(day, side, int(option), t, start, sold, paid, got, why)
        made += 1
        # The minute of a stop or target is over before the next signal counts.
        t = sold + 1 if why in ("stop", "target") else max(sold, t + 1)


def _sale(
    rule: OwnRule, leaves: np.ndarray, prices: np.ndarray, start: int, paid: float
) -> tuple[int, float, str]:
    """Minute, price and reason. When one minute touches both the stop and the target, the stop
    counts, because nobody knows which came first."""
    cost, last, why = paid + SLIP, SELL_BAR, "close"
    if rule.hold and start + rule.hold < last:
        last, why = start + rule.hold, "time"
    signs = np.flatnonzero(leaves[start : last - 1])
    if len(signs):
        last, why = start + int(signs[0]) + 1, "rule"
    opens, highs, lows = prices[start:last, 0], prices[start:last, 1], prices[start:last, 2]
    # The buying price arrives with the seller's side of the spread still to pay.
    best = np.maximum.accumulate(np.r_[cost, highs[:-1]])
    stop, target = rule.stop_at(cost, best), rule.target_at(cost)
    hit = np.flatnonzero(lows <= stop)
    reached = np.flatnonzero(highs >= target) if target else hit[:0]
    if len(hit) and (not len(reached) or hit[0] <= reached[0]):
        n = int(hit[0])
        return start + n, float(min(opens[n], stop[n]) if n else stop[n]), "stop"
    if len(reached):
        n = int(reached[0])
        return start + n, float(max(opens[n], target) if n else target), "target"
    return last, float(prices[last, 0]), why


def one_lot(found: list[Trade], lot: int, slip: float = SLIP) -> np.ndarray:
    """Rupees after charges for one lot of every trade."""
    paid = np.array([t.paid for t in found]) + slip
    got = np.maximum(np.array([t.got for t in found]) - slip, 0.05)
    return (got - paid) * lot - round_trip(paid, got, lot) if len(found) else np.zeros(0)


@dataclass
class Money:
    """The account through one year."""

    cash: float
    peak: float = 0.0
    fall: float = 0.0  # biggest, from the peak
    lots: int = 0  # most at once
    limits: int = 0  # days that ended at the loss limit
    broke: bool = False  # could not pay for one lot

    def day(self, found: list[Trade], days: Days, settings: Settings) -> None:
        opened, limit = self.cash, DAY_LOSS * self.cash
        for trade in found:
            if not self._trade(trade, days, settings, opened - limit):
                break
        self.limits += self.cash <= opened - 0.999 * limit

    def _trade(self, trade: Trade, days: Days, settings: Settings, floor: float) -> bool:
        """False when the day is over."""
        size, most = settings.lot_size, ORDER_LIMIT[settings.index.id] // settings.lot_size

        def slip(lots):
            return SLIP + SLIPPAGE_PER_LOT * lots

        def fees(buy, sell, lots):
            orders = -(-lots // most)
            return float(round_trip(buy, sell, lots * size)) + 2 * 20 * 1.18 * (orders - 1)

        lots = int(self.cash // (trade.paid * size))
        while lots and lots * size * (trade.paid + slip(lots)) + fees(0, 0, lots) > self.cash:
            lots -= 1
        if not lots:
            self.broke = True
            return True
        self.broke = False
        buy, units, got, over = trade.paid + slip(lots), lots * size, trade.got, False
        # The price at which this trade would take the day to its loss limit.
        edge = buy - (self.cash - floor - fees(buy, buy, lots)) / units + slip(lots)
        held = days.prices[trade.day][trade.side, trade.option, trade.bought : trade.sold]
        under = np.flatnonzero(held[:, 2] <= edge)
        # In the minute of a stop, the stop above the edge comes first.
        if trade.why == "stop":
            under = under[under < trade.sold - trade.bought]
        if len(under):
            n = int(under[0])
            got, over = float(min(held[n, 0], edge) if n else edge), True
        elif got <= edge:
            over = True
            if trade.why == "stop":
                last = days.prices[trade.day][trade.side, trade.option, trade.sold, 0]
                got = min(edge, float(last)) if trade.sold > trade.bought else edge
        sell = max(got - slip(lots), 0.05)
        self.cash += (sell - buy) * units - fees(buy, sell, lots)
        self.peak, self.lots = max(self.peak, self.cash), max(self.lots, lots)
        self.fall = max(self.fall, 1 - self.cash / self.peak)
        return not over and self.cash > floor


def run(
    rule: OwnRule,
    days: Days,
    settings: Settings,
    newest: bool,
    tried: int,
    period: tuple[date | None, date | None] | None = None,
) -> dict:
    """The page's report on the older days, on the newest ones, or from one day to another."""
    if period:
        first, last = period[0] or date.min, period[1] or date.max
        wanted = [n for n, day in enumerate(days.dates) if first <= day <= last]
        if not wanted:
            raise CollectorError(
                "There are no option prices between those dates. They run from "
                f"{days.dates[0]:%d %b %Y} to {days.dates[-1]:%d %b %Y}."
            )
    else:
        wanted = [n for n, day in enumerate(days.dates) if (day >= NEWEST) == newest]
    market = _part(days.market, wanted) if wanted else None
    way = rule.signals(market) if wanted else np.zeros((0, 0))
    sells = rule.sells(market) if wanted else None
    place, strikes = days.buying(rule.strike)
    by_day = {n: [] for n in wanted}
    for i, n in enumerate(wanted):
        if way[i].any():
            sale = [side[i] for side in sells] if sells else None
            one = _part(days.market, n)
            by_day[n] = list(trades(rule, one, way[i], days, n, sale, place[n]))
    found = [trade for n in wanted for trade in by_day[n]]
    each, wide = (one_lot(found, settings.lot_size, slip) for slip in (SLIP, WIDE))
    years = []
    for year in sorted({days.dates[n].year for n in wanted}):
        inside = [n for n in wanted if days.dates[n].year == year]
        money = Money(settings.capital, settings.capital)
        for n in inside:
            money.day(by_day[n], days, settings)
        mine = np.array([days.dates[t.day].year == year for t in found], bool)
        years.append(
            {
                "year": year,
                "days": len(inside),
                "trades": int(mine.sum()),
                "one_lot": float(each[mine].sum()),
                "end": money.cash,
                "fall": money.fall,
                "lots": money.lots,
                "limits": int(money.limits),
                "broke": money.broke,
            }
        )
    daily = np.zeros(len(wanted))
    np.add.at(daily, np.searchsorted(wanted, [t.day for t in found]).astype(int), each)
    spread = daily.std(ddof=1) if len(daily) > 1 else 0
    skill = float(daily.mean() / spread * np.sqrt(len(daily))) if spread > 0 else 0.0
    numbers = {
        "trades": len(found),
        "won": float((each > 0).mean()) if len(found) else 0.0,
        "one_lot": float(each.sum()),
        "wide": float(wide.sum()),
        "without_best": float(np.sort(each)[:-BEST].sum()) if len(found) > BEST else 0.0,
        "skill": skill,
        "needs": needed(tried),
    }
    keep = np.unique(np.linspace(0, len(wanted) - 1, min(POINTS, len(wanted))).astype(int))
    total = np.cumsum(daily)
    return {
        "newest": newest,
        "own_dates": bool(period),
        "wide_strikes": rule.strike is not None,
        "tried": tried,
        "capital": settings.capital,
        "from": str(days.dates[wanted[0]]) if wanted else "",
        "to": str(days.dates[wanted[-1]]) if wanted else "",
        "years": years,
        **numbers,
        "checks": checks(numbers, years),
        "verdict": verdict(numbers, years, newest, bool(period)),
        "trade": averages(found, each),
        "line": [[str(days.dates[wanted[n]]), round(float(total[n]))] for n in keep],
        "all": [_shown(t, r, days, strikes) for t, r in zip(found, each, strict=True)],
    }


def _part(market: Market, wanted: list[int] | int) -> Market:
    rows = (market.open, market.high, market.low, market.close)
    spot = np.stack([row[wanted] for row in rows], axis=-1)
    inputs = {name: values[wanted] for name, values in market.inputs.items()}
    rows = None if market.track is None else market.rows[wanted]
    return Market(spot, inputs, market.table[wanted], market.track, rows)


def _shown(trade: Trade, rupees: float, days: Days, strikes: np.ndarray) -> dict:
    return {
        "day": str(days.dates[trade.day]),
        "from": clock(trade.signal),
        "to": clock(trade.sold - 1),
        "bought": trade.bought,  # minutes of the day, for the chart
        "sold": trade.sold,
        "option": trade.option,
        "side": "call" if trade.side == 0 else "put",
        "strike": float(strikes[trade.day, trade.side, trade.signal]),
        "paid": trade.paid + SLIP,
        "got": max(trade.got - SLIP, 0.05),
        "why": trade.why,
        "rupees": float(rupees),
    }


def averages(found: list[Trade], each: np.ndarray) -> dict:
    """What a trade is like: rupees for one lot after charges, and how trades follow each other."""
    if not found:
        return {}
    won = each > 0
    held = np.array([t.sold - t.bought for t in found])
    gained, lost = float(each[won].sum()), float(-each[~won].sum())
    total = np.cumsum(each)
    sides = np.array([t.side for t in found])
    return {
        "usual": float(each.mean()),
        "win": float(each[won].mean()) if won.any() else None,
        "loss": float(each[~won].mean()) if not won.all() else None,
        "best": float(each.max()) if won.any() else None,
        "worst": float(each.min()) if not won.all() else None,
        "wins_in_a_row": _longest(won),
        "losses_in_a_row": _longest(~won),
        "fall": float((np.maximum.accumulate(np.r_[0, total])[1:] - total).max()),
        "per_rupee_lost": gained / lost if lost else None,
        "minutes_won": float(held[won].mean()) if won.any() else None,
        "minutes_lost": float(held[~won].mean()) if not won.all() else None,
        "sides": [[int((sides == n).sum()), float(each[sides == n].sum())] for n in (0, 1)],
        "why": {
            why: [int(mine.sum()), float(each[mine].sum())]
            for why in ("stop", "target", "rule", "time", "close")
            if (mine := np.array([t.why == why for t in found])).any()
        },
    }


def _longest(flags: np.ndarray) -> int:
    """The longest row of trues."""
    ends = np.flatnonzero(~np.r_[False, flags, False])
    return int(np.diff(ends).max() - 1)


def one_day(days: Days, day: date, side: int, option: int) -> dict:
    """The minutes of Nifty and of one option, to draw a trade on. Rows of minute, open, high,
    low and close."""
    if day not in days.dates or side not in (0, 1):
        raise CollectorError("That day is not among the past days.")
    n = days.dates.index(day)
    if not 0 <= option < days.prices[n].shape[1]:
        raise CollectorError("That option is not among the past prices.")
    market = days.market
    index = np.stack([row[n] for row in (market.open, market.high, market.low, market.close)], 1)
    return {"index": _rows(index), "option": _rows(days.prices[n][side, option])}


def _rows(prices: np.ndarray) -> list[list[float]]:
    known = np.flatnonzero(np.isfinite(prices).all(1))
    return [[int(t), *(round(float(v), 2) for v in prices[t])] for t in known]


def needed(tried: int) -> float:
    """How steady a gain must be, in standard errors, so that the best of this many useless rules
    would reach it only once in twenty times."""
    return float(norm.ppf(1 - 0.05 / max(tried, 1)))


def checks(numbers: dict, years: list[dict]) -> list[dict]:
    up = sum(year["one_lot"] > 0 for year in years)
    tests = [
        (numbers["trades"] >= FEW_TRADES, f"At least {FEW_TRADES} trades"),
        (numbers["one_lot"] > 0, "Makes money after charges"),
        (numbers["wide"] > 0, "Still makes money if every price is 1 point worse"),
        (numbers["without_best"] > 0, f"Still makes money without its best {BEST} trades"),
        (numbers["skill"] >= numbers["needs"], "Better than luck, for the number of rules tried"),
    ]
    if len(years) > 1:
        tests.append((up >= len(years) - 1, "Makes money in every year, or all but one"))
    return [{"passed": bool(passed), "text": text} for passed, text in tests]


def verdict(numbers: dict, years: list[dict], newest: bool, own_dates: bool = False) -> dict:
    """One plain sentence, and what to do next. It never says that a rule is proven."""
    n = numbers
    if not n["trades"]:
        title, text = "It never bought", "Make a condition easier, or allow more time in the day."
    elif n["one_lot"] <= 0:
        title = "It lost money"
        text = "Do not trade this. Change one thing and test again, or start from another idea."
    elif n["trades"] < FEW_TRADES:
        title = "Too few trades to say anything"
        text = f"It bought {n['trades']} times. A result from so few trades is mostly luck."
    elif n["wide"] <= 0:
        title = "The gain is too thin"
        text = "If every price is 1 point worse than here, it loses. Real prices often are."
    elif n["without_best"] <= 0:
        title = f"It lives from {BEST} lucky trades"
        text = "Without them it lost money, so the next years can easily be a loss."
    elif not all(check["passed"] for check in checks(numbers, years)):
        title = "It made money, but that can still be luck"
        text = "Look at the checks it missed. More rules tried means a gain has to be steadier."
    elif own_dates:
        title = "It passed on the dates you chose"
        text = "Other dates can look very different. Leave the dates empty for the full test."
    elif newest:
        title = "It held up on the newest days too"
        text = "Worth a paper trial. Not proven: only days that are still to come can do that."
    else:
        title = "It passed the first look"
        text = "Now check it once on the newest days, which it has not seen."
    return {"title": title, "text": text}
