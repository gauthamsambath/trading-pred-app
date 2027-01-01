"""How a strategy of several options would have done on past days, opened and closed the same day.

One set is opened at the same time every day, at the prices of the next minute. The stop and the
target look at the whole strategy at the end of each minute, and it is closed in the next one.
"""

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import numpy as np

from collector.config import CollectorError
from collector.files import swap

from .conditions import carried
from .day import Day, fill_forward
from .features import read_chain
from .legs import Scene, Strategy, charges, clock
from .rule_days import _read
from .rule_test import (
    BEST,
    NEWEST,
    POINTS,
    SLIP,
    WIDE,
    _longest,
    checks,
    needed,
    verdict,
)  # fmt: skip
from .settings import Settings

LAYOUT = 1
OLD = 5  # minutes. An older price is not one to open at


@dataclass
class OptionDay:
    date: date
    expires: bool  # on this day
    step: int
    spot: np.ndarray  # (minute,): the last price
    strikes: np.ndarray
    opens: np.ndarray  # (side, minute, strike)
    closes: np.ndarray
    fresh: np.ndarray  # as `opens`, but without prices that are too old
    vols: np.ndarray  # (minute,)
    ahead: np.ndarray
    years: np.ndarray

    def places(self, strikes: list[float]) -> np.ndarray | None:
        places = np.searchsorted(self.strikes, strikes)
        inside = places < len(self.strikes)
        if not inside.all() or (self.strikes[places] != strikes).any():
            return None
        return places


def _pack(day: Day) -> dict[str, np.ndarray]:
    used = np.isfinite(day.options["close"]).any((0, 1))
    chain = read_chain(day)
    return {
        "expires": np.array(day.expiry == day.date),
        "spot": day.spot[:, 3].astype(np.float32),
        "strikes": day.strikes[used],
        "opens": day.options["open"][:, :, used].astype(np.float32),
        "closes": day.options["close"][:, :, used].astype(np.float32),
        "vols": chain.vol.astype(np.float32),
        "ahead": (chain.forward - chain.spot).astype(np.float32),
        "years": day.years_left(),
    }


def load(source, folder: Path, tell: Callable[[int, int], None] = lambda *_: None):
    """Every day with real option prices, oldest first. Worked out once and kept on disk."""
    folder.mkdir(parents=True, exist_ok=True)
    items, found = source.items(), []
    for count, item in enumerate(items):
        if count % 10 == 0:
            tell(count, len(items))
        key = hashlib.sha256(f"strategy|{LAYOUT}|{item.stamp}".encode()).hexdigest()
        file = folder / f"{item.date}.npz"
        packed = _read(file, key)
        if packed is None:
            day = source.load(item)
            packed = _pack(day) if day else {}
            temporary = file.with_suffix(".tmp")
            with temporary.open("wb") as out:
                np.savez_compressed(out, key=np.array(key), **packed)
            swap(temporary, file)
        if packed:
            found.append(_day(item.date, source.index.step, packed))
    return found


def _day(day: date, step: int, packed: dict[str, np.ndarray]) -> OptionDay:
    closes, opens = packed["closes"], packed["opens"]

    def before(filled: np.ndarray) -> np.ndarray:
        """A minute in which nobody traded opens at the last price."""
        moved = np.full_like(filled, np.nan)
        moved[:, 1:] = filled[:, :-1]
        return np.where(np.isfinite(opens), opens, moved)

    kept = np.stack([carried(side.T).T for side in closes])
    return OptionDay(
        day,
        bool(packed["expires"]),
        step,
        carried(packed["spot"]),
        packed["strikes"],
        before(kept),
        kept,
        before(fill_forward(closes, OLD, axis=1)),
        carried(packed["vols"]),
        carried(packed["ahead"]),
        packed["years"],
    )


@dataclass
class Trade:
    day: date
    strikes: list[float]
    opened: int
    closed: int
    first: np.ndarray  # the price of each leg, before slippage
    last: np.ndarray
    why: str
    blocked: float


def scene(strategy: Strategy, day: OptionDay, lot: int) -> tuple[Scene, np.ndarray] | None:
    """The market when the strategy opens, and where its options are. None without prices."""
    minute = strategy.start
    spot = float(day.spot[minute - 1])
    if not np.isfinite(spot):
        return None
    strikes = strategy.strikes(spot, day.step)
    places = day.places(strikes)
    if places is None:
        return None
    sides = [leg.side for leg in strategy.legs]
    prices = day.fresh[sides, minute, places].astype(float)
    vol, ahead = float(day.vols[minute - 1]), float(day.ahead[minute - 1])
    if not np.isfinite(prices).all() or not np.isfinite([vol, ahead]).all():
        return None
    vols = np.full(len(prices), vol)
    years = float(day.years[minute - 1])
    market = Scene(
        strategy.legs, np.array(strikes), prices, vols, spot, ahead, years, lot, day.expires
    )
    return market, places


def trade(strategy: Strategy, day: OptionDay, lot: int) -> Trade | None:
    """None when one of its options has no price at the opening time."""
    found = scene(strategy, day, lot)
    if found is None:
        return None
    market, places = found
    start, end = strategy.start, strategy.end
    sides = [leg.side for leg in strategy.legs]
    first = market.prices
    closes = day.closes[sides, :, places].astype(float)  # (leg, minute)
    out, why = end, "time"
    if strategy.stop or strategy.target:
        gains = rupees(strategy, first, closes[:, start:end], lot)
        lost = gains <= -strategy.stop if strategy.stop else np.zeros(len(gains), bool)
        made = gains >= strategy.target if strategy.target else np.zeros(len(gains), bool)
        hit = np.flatnonzero(lost | made)
        if len(hit) and start + hit[0] + 1 < end:
            out, why = start + int(hit[0]) + 1, "stop" if lost[hit[0]] else "target"
    last = day.opens[sides, out, places].astype(float)
    return Trade(day.date, market.strikes.tolist(), start, out, first, last, why, market.blocked())


def rupees(strategy: Strategy, first, last, lot: int, slip: float = SLIP):
    """What one set made after charges. Every price is `slip` points worse than the market's."""
    first, last = np.asarray(first, float), np.asarray(last, float)
    ways = np.array([leg.way for leg in strategy.legs])
    units = ways * np.array([leg.lots for leg in strategy.legs]) * lot
    across = ways.reshape((-1,) + (1,) * (last.ndim - 1))
    opened = np.maximum(first + ways * slip, 0.05)
    closed = np.maximum(last - across * slip, 0.05)
    made = np.tensordot(units, closed, 1) - units @ opened
    return made - charges(strategy.legs, opened, closed, lot)


def run(
    strategy: Strategy,
    days: list[OptionDay],
    settings: Settings,
    newest: bool,
    tried: int,
    period: tuple[date | None, date | None] | None = None,
) -> dict:
    """The page's report, in the shape of the one for rules."""
    if period:
        first, last = period[0] or date.min, period[1] or date.max
        wanted = [day for day in days if first <= day.date <= last]
        if not wanted:
            raise CollectorError(
                "There are no option prices between those dates. They run from "
                f"{days[0].date:%d %b %Y} to {days[-1].date:%d %b %Y}."
            )
    else:
        wanted = [day for day in days if (day.date >= NEWEST) == newest]
    if strategy.days != "any":
        wanted = [day for day in wanted if day.expires == (strategy.days == "expiry")]
    lot = settings.lot_size
    tries = [trade(strategy, day, lot) for day in wanted]
    found = [t for t in tries if t]
    each, wide = (
        np.array([float(rupees(strategy, t.first, t.last, lot, slip)) for t in found])
        for slip in (SLIP, WIDE)
    )
    years = []
    for year in sorted({day.date.year for day in wanted}):
        mine = np.array([t.day.year == year for t in found], bool)
        days_in = sum(day.date.year == year for day in wanted)
        total = float(each[mine].sum()) if len(found) else 0.0
        fall = _fall(each[mine]) if mine.any() else 0.0
        years.append(
            {
                "year": year, "days": days_in, "trades": int(mine.sum()), "one_lot": total,
                "won": float((each[mine] > 0).mean()) if mine.any() else 0.0, "fall": fall,
            }
        )  # fmt: skip
    spread = each.std(ddof=1) if len(each) > 1 else 0
    numbers = {
        "trades": len(found),
        "won": float((each > 0).mean()) if len(found) else 0.0,
        "one_lot": float(each.sum()),
        "wide": float(wide.sum()),
        "without_best": float(np.sort(each)[:-BEST].sum()) if len(found) > BEST else 0.0,
        "skill": float(each.mean() / spread * np.sqrt(len(each))) if spread > 0 else 0.0,
        "needs": needed(tried),
    }
    says = verdict(numbers, years, newest, bool(period))
    if not found:
        says = {
            "title": "It never traded",
            "text": "On none of these days did all of its options have a price at that time. Try "
            "strikes closer to the index.",
        }
    total = np.cumsum(each)
    keep = np.unique(np.linspace(0, len(found) - 1, min(POINTS, len(found))).astype(int))
    return {
        "newest": newest,
        "own_dates": bool(period),
        "tried": tried,
        "from": str(wanted[0].date) if wanted else "",
        "to": str(wanted[-1].date) if wanted else "",
        "skipped": len(wanted) - len(found),
        "years": years,
        **numbers,
        "checks": checks(numbers, years),
        "verdict": says,
        "blocked": float(np.median([t.blocked for t in found])) if found else 0.0,
        "trade": _usual(found, each),
        "line": [[str(found[n].day), round(float(total[n]))] for n in keep] if found else [],
        "all": [_shown(t, r) for t, r in zip(found, each, strict=True)],
        "example": _example(strategy, wanted, lot),
    }


def _fall(each: np.ndarray) -> float:
    total = np.cumsum(each)
    return float((np.maximum.accumulate(np.r_[0, total])[1:] - total).max())


def _usual(found: list[Trade], each: np.ndarray) -> dict:
    if not found:
        return {}
    won = each > 0
    return {
        "usual": float(each.mean()),
        "win": float(each[won].mean()) if won.any() else None,
        "loss": float(each[~won].mean()) if not won.all() else None,
        "best": float(each.max()) if won.any() else None,
        "worst": float(each.min()) if not won.all() else None,
        "wins_in_a_row": _longest(won),
        "losses_in_a_row": _longest(~won),
        "fall": _fall(each),
        "why": {
            why: [int(mine.sum()), float(each[mine].sum())]
            for why in ("stop", "target", "time")
            if (mine := np.array([t.why == why for t in found])).any()
        },
    }


def _shown(t: Trade, made: float) -> dict:
    return {
        "day": str(t.day),
        "from": clock(t.opened),
        "to": clock(t.closed),
        "strikes": t.strikes,
        "first": t.first.round(2).tolist(),
        "last": t.last.round(2).tolist(),
        "why": t.why,
        "blocked": round(t.blocked),
        "rupees": made,
    }


def _example(strategy: Strategy, wanted: list[OptionDay], lot: int) -> dict | None:
    """The graph on the newest of these days, for when there are no live prices to draw it with."""
    for day in reversed(wanted):
        if found := scene(strategy, day, lot):
            market = found[0]
            held = (strategy.end - strategy.start) / (60 * 24 * 365)
            return market.picture(market.years - held) | {"day": str(day.date)}
    return None
