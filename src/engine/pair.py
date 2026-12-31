"""A buy model and an exit model that work as a pair.

The buy model says how many points a call or a put should earn when the exit model decides the
sale. The exit model says how many points holding should gain over selling now. The training in
the backtest and the trial account in the app both use the functions here, so they see the same.
"""

import json
import logging
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import lightgbm as lgb
import numpy as np

from collector.files import write_text
from collector.indexes import Index
from collector.market import now

from .day import EXIT_BAR, Day, Past, empty_options
from .features import NAMES
from .features import VERSION as FEATURES
from .pricing import CALL
from .rules import fill, midday, midday_trend, steady
from .sources import MIN_SPOT_MINUTES, VIX, IndexBars

log = logging.getLogger("engine")

VERSION = 1
PATH_NAMES = (
    "gain", "best", "given_back", "since_best", "change_1", "change_3", "change_5", "change_10",
    "roughness", "minutes_held", "minutes_left", "gain_share", "worst",
)  # fmt: skip
RULE_NAMES = ("steady_rule", "midday_rule", "midday_trend_rule")
SELL_BELOW = -0.1  # share of the stop
POINTS_PER_STEP = 20  # one point of confidence in the daily rules is worth 0.2 option points


def path_inputs(prices: np.ndarray, paid: float, first: int, slippage: float) -> np.ndarray:
    """The trade's own story at the end of every minute since it was bought in minute `first`."""
    prices = np.asarray(prices, float)
    place = np.maximum.accumulate(np.where(np.isfinite(prices), np.arange(len(prices)), 0))
    prices = np.where(np.isfinite(prices[place]), prices[place], paid)
    gain = np.r_[-slippage, prices - paid]
    best, worst = np.maximum.accumulate(gain), np.minimum.accumulate(gain)
    n = np.arange(len(gain))
    since = n - np.maximum.accumulate(np.where(gain >= best, n, 0))

    def change(minutes):
        return gain - gain[np.maximum(n - minutes, 0)]

    walked = np.cumsum(np.r_[0, np.abs(np.diff(gain))])
    rough = (walked - walked[np.maximum(n - 10, 0)]) / np.minimum(np.maximum(n, 1), 10)
    left = EXIT_BAR - (first + n - 1)
    changes = [change(minutes) for minutes in (1, 3, 5, 10)]
    table = [gain, best, best - gain, since, *changes, rough, n, left, gain / paid, worst]
    return np.column_stack(table)[1:].astype(np.float32)


def rule_inputs(x: np.ndarray, closes: np.ndarray) -> np.ndarray:
    """(side, minute, rule): 1 where a fixed rule points this option's way, -1 the other way.

    `x` has the usual inputs of (side, minute), and both arguments start at 9:15.
    """
    minutes = {name: x[CALL, :, place] for place, name in enumerate(NAMES)}
    vol = fill(minutes["implied_vol"].astype(float))
    minutes |= {"close": fill(np.asarray(closes, float)), "vol": vol}
    way = np.column_stack([rule(minutes)[0] for rule in (steady, midday, midday_trend)])
    return np.stack([way, -way]).astype(np.float32)


@dataclass
class Line:
    """A weighted sum of the inputs."""

    center: np.ndarray
    scale: np.ndarray
    weights: np.ndarray

    def predict(self, x: np.ndarray, **_) -> np.ndarray:
        table = np.nan_to_num(np.clip((x - self.center) / self.scale, -4, 4))
        return table @ self.weights[:-1] + self.weights[-1]


@dataclass
class Points:
    """A model's opinion in option points, shrunk to what such opinions were worth later on."""

    model: Line | lgb.Booster
    slope: float
    shift: float

    def __call__(self, x: np.ndarray) -> np.ndarray:
        return self.slope * self.model.predict(x, num_threads=1) + self.shift

    def state(self) -> dict:
        if isinstance(self.model, Line):
            model = {k: v.tolist() for k, v in vars(self.model).items()}
        else:
            model = {"trees": self.model.model_to_string()}
        return model | {"slope": self.slope, "shift": self.shift}

    @classmethod
    def from_state(cls, state: dict) -> "Points":
        if "trees" in state:
            model = lgb.Booster(model_str=state["trees"])
        else:
            model = Line(*(np.array(state[k]) for k in ("center", "scale", "weights")))
        return cls(model, state["slope"], state["shift"])


@dataclass
class Pair:
    name: str
    buy: Points
    exit: Points | None  # None holds until the stop or the end of the day
    rules: bool  # whether the buy model also sees the fixed rules
    margin: float  # points a trade must promise
    stop: float
    slippage: float
    trained: str  # the last day it learned from
    made: str = ""  # when it was trained, in India's time. Set when it is first saved

    @property
    def stamp(self) -> str:
        """Such as 31 Dec 2026 3:42 pm. Empty for a pair from before this was kept."""
        if not self.made:
            return ""
        made = datetime.fromisoformat(self.made)
        half = "am" if made.hour < 12 else "pm"
        return f"{made.day} {made:%b %Y} {made.hour % 12 or 12}:{made:%M} {half}"

    def promise(self, x: np.ndarray, closes: np.ndarray) -> np.ndarray:
        """Points each side should earn when bought after each minute: (side, minute)."""
        if self.rules:
            x = np.concatenate([x, rule_inputs(x, closes)], axis=2)
        said = self.buy(x.reshape(-1, x.shape[2])).reshape(x.shape[:2])
        return np.where(np.isfinite(x[:, :, 1 : len(NAMES)]).any(2), said, np.nan)

    @property
    def sells_at(self) -> float:
        return SELL_BELOW * self.stop

    def holding(self, x: np.ndarray, prices: np.ndarray, paid: float, first: int) -> np.ndarray:
        """Points that holding on is worth over selling, after each minute from `first` on."""
        if self.exit is None or not len(prices):
            return np.empty(0)
        return self.exit(np.hstack([x, path_inputs(prices, paid, first, self.slippage)]))

    def leaves(self, x: np.ndarray, prices: np.ndarray, paid: float, first: int) -> bool:
        """Whether to sell now. `x` and `prices` have a row for each minute from `first` on.

        Like buying, it takes two minutes in a row.
        """
        worth = self.holding(x, prices, paid, first)[-2:]
        return len(worth) == 2 and bool((worth <= self.sells_at).all())

    def save(self, path: Path) -> None:
        self.made = self.made or now().isoformat(timespec="minutes")
        plain = {k: v for k, v in vars(self).items() if k not in ("buy", "exit")}
        models = {"buy": self.buy.state(), "exit": self.exit and self.exit.state()}
        versions = {"version": VERSION, "features": FEATURES, "inputs": list(NAMES)}
        write_text(path, json.dumps(versions | plain | models))

    @classmethod
    def load(cls, path: Path) -> "Pair":
        state = json.loads(path.read_text(encoding="utf-8"))
        wanted = {"version": VERSION, "features": FEATURES, "inputs": list(NAMES)}
        if any(state.pop(name) != value for name, value in wanted.items()):
            raise ValueError("This pair was trained on different inputs.")
        datetime.fromisoformat(state.get("made") or "2026-01-01")  # a damaged time is an error
        state["buy"] = Points.from_state(state["buy"])
        state["exit"] = state["exit"] and Points.from_state(state["exit"])
        return cls(**state)


def past_days(history: Path, index: Index, today: date) -> Past:
    """What the engine knows about the days before `today`."""
    bars, past = IndexBars(history), Past()
    days, vix = bars.days(index.id), bars.days(VIX)
    for day in sorted(d for d in days if d < today)[-3 * Past.KEEP :]:
        spot = days[day]
        if np.isfinite(spot[:, 3]).sum() < MIN_SPOT_MINUTES:
            continue
        fear = vix[day][:, 3] if day in vix else np.full(len(spot), np.nan)
        none = np.zeros(1)
        past = past.after(Day(day, day, spot, fear, none, empty_options(1), step=index.step))
    return past
