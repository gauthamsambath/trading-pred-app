"""The evening report: one page in plain English that opens in any browser."""

from collections import defaultdict
from html import escape

import numpy as np

from .day import EXIT_BAR, FIRST_SIGNAL, PARTS, clock
from .evening import Evening, RecipeResult
from .gate import conditions, money
from .journal import APPS, Lived
from .outcomes import STOP, TARGET, TIME, TURNED
from .replay import Trade, daily_rupees
from .stats import deepest_fall, shuffled_falls, shuffled_losing_runs

WORDS = {
    "is_call": "Call or put",
    "move_1m": "Index move, last minute",
    "move_5m": "Index move, 5 minutes",
    "move_15m": "Index move, 15 minutes",
    "move_30m": "Index move, 30 minutes",
    "move_60m": "Index move, 60 minutes",
    "from_day_average": "Distance from the day's average price",
    "from_day_open": "Distance from the day's opening price",
    "opening_range": "Break of the first 15 minutes' range",
    "vix": "India VIX",
    "put_call_oi": "Put to call open interest",
}

BANNERS = {
    "real": "Real option prices",
    "estimated": "Real index prices, but option prices worked out by formula. "
    "These results show whether the index direction was predictable. They are not proof of "
    "what real options would have earned, and no model can go live from them.",
}

STYLE = """
:root { color-scheme: light dark; --line: #8885; --soft: #8882; --good: #16794c; --bad: #b3372b; }
@media (prefers-color-scheme: dark) { :root { --good: #5cc492; --bad: #f08a7d; } }
body { font: 16px/1.5 "Segoe UI", system-ui, sans-serif; max-width: 860px; margin: 2rem auto;
       padding: 0 1rem; }
h1 { font-size: 1.6rem; margin-bottom: .2rem } h2 { font-size: 1.15rem; margin-top: 2.2rem }
.verdict { font-size: 1.2rem; border-left: 4px solid; padding: .2rem 0 .2rem 1rem }
.note { background: var(--soft); border-radius: 8px; padding: .7rem 1rem }
.table { overflow-x: auto } table { border-collapse: collapse; width: 100% }
th, td { text-align: left; padding: .35rem .8rem .35rem 0; border-bottom: 1px solid var(--line) }
td.n, th.n { text-align: right; font-variant-numeric: tabular-nums }
.good { color: var(--good) } .bad { color: var(--bad) }
"""


def _table(heads: list[str], rows: list[list], numbers: set[int] = frozenset()) -> str:
    def cell(tag, place, value):
        kind = ' class="n"' if place in numbers else ""
        text = value if isinstance(value, _Html) else escape(str(value))
        return f"<{tag}{kind}>{text}</{tag}>"

    head = "".join(cell("th", n, h) for n, h in enumerate(heads))
    body = "".join(
        "<tr>" + "".join(cell("td", n, v) for n, v in enumerate(row)) + "</tr>" for row in rows
    )
    return f'<div class="table"><table><tr>{head}</tr>{body}</table></div>'


class _Html(str):
    pass


def verdict(evening: Evening) -> str:
    if evening.live:
        return f"{evening.live['name']} is the live model."
    if evening.trial:
        return f"{evening.trial['name']} is on paper trial. The meters stay neutral until it ends."
    if evening.best.passed:
        return (
            f"{evening.best.recipe.name} passed every backtest check on estimated prices. "
            "It must pass again on real option prices before it counts."
        )
    return "No model is good enough yet, so the meters should stay neutral."


def _summary_row(name: str, trades: list[Trade], evening: Evening) -> list:
    daily = daily_rupees(trades, [d.date for d in evening.tested])
    if not trades:
        return [name, 0, "", "", "", ""]
    made = np.mean([t.rupees > 0 for t in trades])
    return [
        name,
        f"{len(trades):,}",
        f"{made:.0%}",
        money(daily.sum() / len(trades)),
        money(daily.sum()),
        money(float(deepest_fall(daily))),
    ]


def _groups(result: RecipeResult, label) -> list[list]:
    found = defaultdict(list)
    for trade in result.trades:
        found[label(trade)].append(trade)
    return [
        [name, len(t), f"{np.mean([x.rupees > 0 for x in t]):.0%}", money(sum(x.rupees for x in t))]
        for name, t in sorted(found.items())
    ]


def _capital(evening: Evening) -> str:
    """What the capital can buy, and how much of it one losing trade takes."""
    settings = evening.settings
    most = min(settings.capital / settings.lot_size, settings.max_premium)
    fits = np.concatenate([d.allowed[np.isfinite(d.net)] for d in evening.tested]).mean()
    some = np.mean([d.allowed.any() for d in evening.tested])
    lost = np.concatenate([d.net[d.reason == STOP] for d in evening.tested])
    loss = -float(lost.mean()) * settings.lot_size if len(lost) else 0.0
    return (
        f"<h2>What {money(settings.capital)} allows</h2>"
        f"<p>The engine buys the first in-the-money option up to ₹{most:,.0f} a unit, or else the "
        f"nearest cheaper strike with a delta of at least {settings.min_delta:g}. It found one in "
        f"{fits:.0%} of unseen minutes, and at some point on {some:.0%} of "
        f"days. Trades that did not fit are left out below. A trade that hits its stop loses "
        f"about {money(loss)} on one lot after costs, which is {loss / settings.capital:.1%} of "
        "the capital.</p>"
    )


def _early_sell(evening: Evening) -> str:
    proof = evening.early_sell
    if not proof.trades:
        return ""
    if proof.proven:
        answer = "Yes. It is switched on, and the results in this report include it."
    else:
        answer = (
            "Not proven, so it stays off. Trades wait for the stop, the target or the end of the "
            "day, and the results in this report do not use it."
        )
    rows = [
        ["Waiting for the stop, the target or the end of the day", f"{proof.waiting:+.2f}"],
        ["Selling early when holding looked bad", f"{proof.selling:+.2f}"],
    ]
    return (
        "<h2>Does selling early help?</h2>"
        f"<p>{answer}</p>"
        f"<p>Tested on {proof.trades:,} possible trades spread over the same unseen days, good and "
        f"bad moments alike. SELL came early in {proof.sold_early:,} of them. The certainty score "
        f"is {proof.certainty:.1f}, and it must be above 1.6 to be used.</p>"
        + _table(["Method", "Average points a trade, after costs"], rows, {1})
    )


def _years(evening: Evening) -> str:
    """What one account would have become each year, with every gain and loss kept in it."""
    best = evening.best
    rows = []
    named = [(best.recipe.name, best.years)] + [
        (name[0].upper() + name[1:], years) for name, years in evening.simple_years.items()
    ]
    for name, years in named:
        for year in years:
            rows.append(
                [
                    name,
                    f"{year.first:%d %b} to {year.last:%d %b %Y}",
                    money(year.end),
                    money(year.lowest),
                    f"{year.fall:.0%}",
                    year.trades,
                    year.most_lots,
                    year.too_poor,
                ]
            )
    heads = ["Method", "Days", "Ended with", "Lowest", "Deepest fall", "Trades", "Most lots",
             "Days too poor to buy"]  # fmt: skip
    return (
        "<h2>If each day's money was carried into the next</h2>"
        f"<p>Each year starts with {money(evening.settings.capital)}. Each trade "
        "buys as many whole lots as the account can pay for, at most 100, so gains and "
        "losses both compound. Larger orders pay more slippage. The other tables start "
        "every day with fresh money and "
        "trade the lots set in config.toml.</p>" + _table(heads, rows, set(range(2, 8)))
    )


def _parts(evening: Evening) -> str:
    """The opening, the middle and the end of the day, scored apart."""
    best, rows, start = evening.best, [], FIRST_SIGNAL
    for name, end in PARTS:
        part = slice(start - FIRST_SIGNAL, end - FIRST_SIGNAL)
        fits = [d.usable[:, part] & d.allowed[:, part] for d in evening.tested]
        pairs = list(zip(evening.tested, fits, strict=True))
        won = np.concatenate([d.won[:, part][f] for d, f in pairs])
        net = np.concatenate([d.net[:, part][f] for d, f in pairs])
        mine = [t.rupees for t in best.trades if start <= t.signal_bar < end]
        rows.append(
            [
                name,
                f"{won.mean():.1%}" if len(won) else "",
                f"{net.mean():+.2f}" if len(net) else "",
                len(mine),
                money(sum(mine)) if mine else "",
            ]
        )
        start = end
    heads = ["Bought", "Target reached first", "Points a trade", "Its trades", "Its total"]
    return (
        "<h2>Is every part of the day worth trading?</h2>"
        "<p>The first two numbers are for buying a call or put at any unseen minute, good or bad, "
        f"after costs. The last two are what {escape(best.recipe.name)} did.</p>"
        + _table(heads, rows, {1, 2, 3, 4})
    )


def _own_trades(evening: Evening) -> str:
    """What you traded yourself, and how much of it the models could learn from."""
    title = "<h2>Your own trades</h2>"
    if not evening.own:
        return title + (
            "<p>None yet. Trades you make on live prices, on paper or at Zerodha, are saved by the "
            "signal screen and will show here.</p>"
        )
    rows = []
    for app, name in APPS.items():
        made = [t.rupees for t in evening.own if t.app == app]
        if made:
            won = f"{np.mean([r > 0 for r in made]):.0%}"
            total = sum(made)
            rows.append([name, len(made), won, money(total / len(made)), money(total)])
    lived, days = Lived(evening.own, evening.settings), {d.date: d for d in evening.days}
    learned = sum(
        t.date in days and lived.lesson(days[t.date], t)[1] is not None for t in evening.own
    )
    return (
        title
        + _table(["App", "Trades", "In profit", "Per trade", "Total"], rows, {1, 2, 3, 4})
        + f"<p>After charges. The models can learn from {learned} of these {len(evening.own)}. The "
        "rest were bought outside the hours for signals, or on a day whose prices are not stored "
        "yet. These trades never count in the checks above. Automated contest trades teach "
        "less than yours: all of a day's together count for no more than one of yours.</p>"
    )


def render(evening: Evening) -> str:
    settings, best = evening.settings, evening.best
    first, last = evening.tested[0].date, evening.tested[-1].date
    parts = [
        f"<p><b>{escape(settings.index.name)}</b></p>",
        f"<p>{escape(f'{evening.days[-1].date:%d %B %Y}')}: last day of data used</p>",
        f'<p class="verdict">{escape(verdict(evening))}</p>',
        f'<p class="note"><b>Data:</b> {escape(BANNERS.get(evening.source, evening.source))}</p>',
    ]
    parts += [f"<p>{escape(line)}</p>" for line in evening.news]
    parts.append(_capital(evening))
    parts.append("<h2>How each method did on days it had never seen</h2>")
    parts.append(
        f"<p>{len(evening.tested):,} trading days, {first:%d %b %Y} to {last:%d %b %Y}, starting "
        f"each day with {money(settings.capital)} and buying {settings.lots} lot(s). All charges, "
        f"{settings.slippage_points:g} points of slippage each way and {settings.delay_minutes} "
        "minute(s) for you to act are included.</p>"
    )
    rows = [_summary_row(r.recipe.name, r.trades, evening) for r in evening.results]
    rows += [
        _summary_row(name[0].upper() + name[1:], trades, evening)
        for name, trades in evening.simple.items()
    ]
    heads = ["Method", "Trades", "In profit", "Per trade", "Total", "Deepest fall"]
    parts.append(_table(heads, rows, {1, 2, 3, 4, 5}))

    parts.append(f"<h2>Checks for the best method: {escape(best.recipe.name)}</h2>")
    marks = {
        True: _Html('<span class="good">Pass</span>'),
        False: _Html('<span class="bad">Fail</span>'),
    }
    rows = [[c.name, marks[c.passed], c.detail] for c in best.checks]
    parts.append(_table(["Check", "Result", "Detail"], rows))
    if not best.trades:
        parts.append(
            f"<p>Its confidence never got high enough to trade. The highest was {best.peak:.0%}, "
            "and a trade needs at least 55%.</p>"
        )

    parts.append(_years(evening))
    parts.append(_parts(evening))
    parts.append(_early_sell(evening))
    parts.append("<h2>Can its confidence be trusted?</h2>")
    parts.append(
        "<p>Every unseen minute, sorted from least to most confident and cut into ten equal "
        "groups. The two columns should match, and the last rows should be clearly higher than "
        "the first. If all rows are alike, the method cannot tell good moments from bad.</p>"
    )
    rows = [[f"{said:.1%}", f"{did:.1%}"] for said, did, _ in best.ranking]
    parts.append(_table(["It said", "Target reached first"], rows, {0, 1}))

    if best.trades:
        parts.append("<h2>Where it made and lost money</h2>")
        labels = conditions(evening.tested)
        reasons = {
            TARGET: "Target reached",
            STOP: "Stop hit",
            TIME: f"Sold at {clock(EXIT_BAR)}",
            TURNED: "Sold early",
        }
        rows = (
            _groups(best, lambda t: f"Year {t.date.year}")
            + _groups(best, lambda t: f"Market {labels[t.date]}")
            + _groups(best, lambda t: "Puts" if t.side else "Calls")
            + _groups(best, lambda t: f"Bought {clock(t.signal_bar + 1)[:2]}:00 hour")
            + _groups(best, lambda t: reasons[t.reason])
        )
        parts.append(_table(["Group", "Trades", "In profit", "Total"], rows, {1, 2, 3}))
        daily = daily_rupees(best.trades, [d.date for d in evening.tested])
        fall = np.percentile(shuffled_falls(daily), 95)
        run = np.percentile(shuffled_losing_runs(np.array([t.rupees > 0 for t in best.trades])), 95)
        parts.append("<h2>How bad could it get?</h2>")
        parts.append(
            f"<p>The results were shuffled 5,000 times. In 95 of 100 cases the deepest fall was "
            f"no worse than {money(fall)}, and the longest run of losing trades was no longer "
            f"than {run:.0f}.</p>"
        )

    parts.append(_own_trades(evening))
    parts.append("<h2>What the best method pays attention to</h2>")
    rows = [
        [WORDS.get(name, name.replace("_", " ").capitalize()), f"{share:.0%}"]
        for name, share in list(evening.importance.items())[:8]
    ]
    parts.append(_table(["Input", "Share"], rows, {1}))

    spreads = [d.half_spread for d in evening.days if np.isfinite(d.half_spread)]
    if spreads:
        parts.append(
            f"<p>Measured half spread on {len(spreads)} recorded days: {np.median(spreads):.2f} "
            f"points, against the {settings.slippage_points:g} points assumed.</p>"
        )
    unseen = np.concatenate([d.lost_sight[np.isfinite(d.net)] for d in evening.days])
    parts.append(
        f"<p>{unseen.mean():.2%} of possible trades lost their price history before the sale and "
        "were closed at the last known price.</p>"
    )
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>Evening training report</title><style>{STYLE}</style></head><body>"
        f"<h1>Evening training report</h1>{''.join(parts)}</body></html>"
    )
