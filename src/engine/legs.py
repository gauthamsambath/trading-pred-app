"""Strategies made of several options bought and sold together, such as a spread or a condor.

What they make at every price of the index, their Greeks, and about how much money a broker blocks.
`way` is 1 for a bought option and −1 for a sold one.
"""

from collections.abc import Sequence
from dataclasses import asdict, dataclass

import numpy as np

from collector.config import CollectorError

from .costs import round_trip
from .day import OPEN_MINUTE
from .pricing import CALL, delta, price, theta_per_hour

MOST_LEGS, MOST_LOTS, FARTHEST = 8, 20, 20
FIRST, LAST = 1, 15 * 60 + 29 - OPEN_MINUTE  # the minutes at which one may open and close
DAYS = {
    "any": "every day",
    "expiry": "only on expiry day",
    "before": "every day but expiry day",
}
# A broker blocks what the worst of these moves would cost, and a share of what each sold option
# stands for. NSE: 2% of it, 3% when far out of the money, and 2% more on expiry day. The size of
# the move changes daily. 9.3% gives the ₹1.6 to 1.9 lakh brokers named in 2026 for one sold lot.
MOVE, SHARE, FAR_SHARE, EXPIRY_SHARE = 0.093, 0.02, 0.03, 0.02
WIDE_STEPS = np.linspace(-1, 1, 7)


@dataclass(frozen=True)
class Leg:
    way: int
    side: int  # 0 call, 1 put
    away: int  # strikes above the one nearest to the index, or below it when negative
    lots: int = 1


@dataclass(frozen=True)
class Strategy:
    name: str
    legs: tuple[Leg, ...]
    start: int  # minutes after 9:15
    end: int
    stop: float | None = None  # rupees for one set, after charges
    target: float | None = None
    days: str = "any"
    id: str = ""

    @property
    def mark(self) -> str:
        """The same for two strategies that trade alike."""
        values = asdict(self)
        return repr([values[k] for k in ("legs", "start", "end", "stop", "target", "days")])

    def strikes(self, spot: float, step: int) -> list[float]:
        middle = round(spot / step) * step
        return [float(middle + leg.away * step) for leg in self.legs]


def clock(minute: int) -> str:
    minute += OPEN_MINUTE
    return f"{minute // 60:02d}:{minute % 60:02d}"


def read(values) -> Strategy:
    """A strategy from the page or a file, checked."""
    if not isinstance(values, dict):
        raise CollectorError("That strategy could not be read.")
    name = " ".join(str(values.get("name") or "").split())[:40]
    legs = values.get("legs")
    if not isinstance(legs, list) or not legs:
        raise CollectorError("Add at least one option.")
    if len(legs) > MOST_LEGS:
        raise CollectorError(f"A strategy can have at most {MOST_LEGS} options.")
    read_legs = tuple(_leg(leg) for leg in legs)
    places = [(leg.side, leg.away) for leg in read_legs]
    if len(set(places)) < len(places):
        raise CollectorError("The same option is in the list twice. Change its lots instead.")
    start = _whole(values.get("start"), FIRST, LAST - 1, "The opening time must be 9:16 to 3:28.")
    end = _whole(values.get("end"), FIRST + 1, LAST, "The closing time must be 9:17 to 3:29.")
    if end <= start:
        raise CollectorError("The closing time must be after the opening time.")
    days = values.get("days", "any")
    if days not in DAYS:
        raise CollectorError("Choose the days to trade.")
    stop = _rupees(values.get("stop"), "The stop")
    target = _rupees(values.get("target"), "The target")
    return Strategy(name, read_legs, start, end, stop, target, days, str(values.get("id") or ""))


def _leg(values) -> Leg:
    if not isinstance(values, dict):
        raise CollectorError("That strategy could not be read.")
    way, side = values.get("way"), values.get("side")
    if way not in (1, -1) or side not in (0, 1) or isinstance(side, bool):
        raise CollectorError("Each option is bought or sold, and a call or a put.")
    away = _whole(
        values.get("away"), -FARTHEST, FARTHEST, f"Strikes can be at most {FARTHEST} away."
    )
    lots = _whole(values.get("lots"), 1, MOST_LOTS, f"Lots must be from 1 to {MOST_LOTS}.")
    return Leg(way, side, away, lots)


def _whole(value, low: int, high: int, problem: str) -> int:
    if type(value) is not int or not low <= value <= high:
        raise CollectorError(problem)
    return value


def _rupees(value, label: str) -> float | None:
    if value is None or value == "":
        return None
    if type(value) not in (int, float) or not 1 <= value <= 1e7:
        raise CollectorError(f"{label} must be an amount in rupees, or empty.")
    return float(value)


def charges(legs: Sequence[Leg], opened, closed, lot: int):
    """Charges for opening and closing one set. `closed` may have a row for each leg and a column
    for each minute."""
    total = 0.0
    for leg, first, last in zip(legs, opened, closed, strict=True):
        buy, sell = (first, last) if leg.way > 0 else (last, first)
        total = total + round_trip(buy, sell, leg.lots * lot)
    return total


@dataclass(frozen=True)
class Scene:
    """The market at one moment, for the options of one strategy."""

    legs: tuple[Leg, ...]
    strikes: np.ndarray
    prices: np.ndarray  # what each option costs, or brings in
    vols: np.ndarray
    spot: float
    ahead: float  # the future price that options are priced from, less the index
    years: float  # to expiry
    lot: int
    expires_today: bool = False

    @property
    def units(self) -> np.ndarray:
        return np.array([leg.way * leg.lots * self.lot for leg in self.legs], float)

    @property
    def _sides(self) -> np.ndarray:
        return np.array([leg.side for leg in self.legs])

    def at_expiry(self, spots) -> np.ndarray:
        """Rupees made at expiry, before charges, for each price of the index."""
        spots = np.asarray(spots, float)[:, None]
        inside = np.where(self._sides == CALL, spots - self.strikes, self.strikes - spots)
        return (np.maximum(inside, 0) - self.prices) @ self.units

    def before_expiry(self, spots, years: float, more_vol: float = 0.0) -> np.ndarray:
        """The same while the options still have time left, when volatility stays as it is."""
        forward = np.asarray(spots, float)[:, None] + self.ahead
        vols = np.maximum(self.vols + more_vol, 0.01)
        return (price(self._sides, forward, self.strikes, years, vols) - self.prices) @ self.units

    def slopes(self) -> tuple[float, float]:
        """Rupees for each point the index falls below every strike, and rises above every one."""
        puts = self._sides != CALL
        return float(self.units[puts].sum()), float(self.units[~puts].sum())

    def edges(self) -> dict:
        """The most it can make and lose at expiry (None without a limit), and the index prices at
        which it makes nothing."""
        low, high = self.slopes()
        knots = np.unique(self.strikes)
        ends = np.r_[knots[0] - self.spot, knots, knots[-1] + self.spot]
        values = self.at_expiry(ends)
        zero = []
        for n in range(len(ends) - 1):
            a, b = values[n], values[n + 1]
            if (a < 0) != (b < 0):
                zero.append(float(ends[n] - a * (ends[n + 1] - ends[n]) / (b - a)))
        most = None if max(low, high) > 0 else float(values[1:-1].max())
        least = None if min(low, high) < 0 else float(values[1:-1].min())
        return {"most": most, "least": least, "zero": zero}

    def greeks(self) -> dict[str, float]:
        """For the whole strategy, in rupees: for each point the index rises, for each day that
        passes, and for each percent that volatility rises. `gamma` is the change of the first."""
        each = greeks(self._sides, self.spot + self.ahead, self.strikes, self.years, self.vols)
        return {name: float(values @ self.units) for name, values in each.items()}

    def blocked(self) -> float:
        """About how much money a broker blocks. Each day's real amount comes from the exchange."""
        spots = self.spot * (1 + MOVE * WIDE_STEPS)
        loss = max(
            float(-self.before_expiry(spots, max(self.years - 1 / 365, 60 / 86400 / 365), v).min())
            for v in (-0.04, 0.0, 0.04)
        )
        paid = float(self.prices @ self.units)
        away = np.where(self._sides == CALL, self.strikes - self.spot, self.spot - self.strikes)
        share = np.where(away > 0.1 * self.spot, FAR_SHARE, SHARE)
        share = share + EXPIRY_SHARE * self.expires_today
        sold = float((np.maximum(-self.units, 0) * share).sum() * self.spot)
        return max(loss, paid, 0.0) + sold

    def picture(self, until: float, points: int = 121) -> dict:
        """The graph: index prices, rupees at expiry, and rupees when it is closed `until` years
        before expiry."""
        room = max(0.03 * self.spot, 1.2 * np.abs(self.strikes - self.spot).max())
        even = np.linspace(self.spot - room, self.spot + room, points)
        spots = np.unique(np.r_[even, self.strikes, self.spot])
        return {
            "spots": spots.round(2).tolist(),
            "expiry": self.at_expiry(spots).round(0).tolist(),
            "today": self.before_expiry(spots, max(until, 60 / 86400 / 365)).round(0).tolist(),
            "spot": self.spot,
            **self.edges(),
            "greeks": self.greeks(),
            "blocked": self.blocked(),
            "paid": float(self.prices @ self.units),
            "charges": float(charges(self.legs, self.prices, self.prices, self.lot)),
            "prices": self.prices.round(2).tolist(),
            "strikes": self.strikes.tolist(),
        }


def greeks(side, forward, strike, years, vol) -> dict[str, np.ndarray]:
    """For one option, in points: delta, gamma, theta for a day, and vega for one percent."""
    spread = vol * np.sqrt(years)
    d1 = (np.log(forward / strike) + 0.5 * spread**2) / spread
    density = np.exp(-0.5 * d1**2) / np.sqrt(2 * np.pi)
    return {
        "delta": delta(side, forward, strike, years, vol),
        "gamma": density / (forward * spread),
        "theta": -24 * theta_per_hour(forward, strike, years, vol),
        "vega": forward * density * np.sqrt(years) / 100,
    }


def _ready(name: str, about: str, *legs: tuple, **more) -> dict:
    rows = [asdict(Leg(*leg)) for leg in legs]
    usual = {"start": 15, "end": 365, "stop": None, "target": None, "days": "any"}
    return {"about": about, "strategy": {"name": name, "legs": rows, **usual, **more}}


C, P, BUY, SELL = 0, 1, 1, -1
READY = [
    _ready(
        "Bull call spread",
        "For a rise. The sold call makes the bought one cheaper, and limits the gain.",
        (BUY, C, 0), (SELL, C, 4),
    ),
    _ready(
        "Bull put spread",
        "For a market that rises or stands still. You are paid at the start, and the loss is "
        "limited.",
        (SELL, P, -1), (BUY, P, -4),
    ),
    _ready(
        "Bear put spread",
        "For a fall. The sold put makes the bought one cheaper, and limits the gain.",
        (BUY, P, 0), (SELL, P, -4),
    ),
    _ready(
        "Bear call spread",
        "For a market that falls or stands still. You are paid at the start, and the loss is "
        "limited.",
        (SELL, C, 1), (BUY, C, 4),
    ),
    _ready(
        "Long straddle",
        "For a big move either way. It loses when the market stands still.",
        (BUY, C, 0), (BUY, P, 0),
    ),
    _ready(
        "Long strangle",
        "Cheaper than the straddle, and it needs a bigger move.",
        (BUY, C, 3), (BUY, P, -3),
    ),
    _ready(
        "Short straddle",
        "For a market that stands still. The loss has no limit, so it starts with a stop.",
        (SELL, C, 0), (SELL, P, 0), stop=3000,
    ),
    _ready(
        "Short strangle",
        "For a market that stays in a range. The loss has no limit, so it starts with a stop.",
        (SELL, C, 3), (SELL, P, -3), stop=3000,
    ),
    _ready(
        "Iron condor",
        "For a market that stays in a range, with a limited loss.",
        (SELL, C, 2), (BUY, C, 4), (SELL, P, -2), (BUY, P, -4),
    ),
    _ready(
        "Iron butterfly",
        "For a market that stands still, with a limited loss.",
        (SELL, C, 0), (BUY, C, 4), (SELL, P, 0), (BUY, P, -4),
    ),
    _ready(
        "Call butterfly",
        "Cheap. It makes the most when the index ends near the middle strike.",
        (BUY, C, -3), (SELL, C, 0, 2), (BUY, C, 3),
    ),
]  # fmt: skip
