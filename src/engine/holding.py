"""The early SELL signal: is holding still worth its risk?

Without skill, an option that can still reach its target is worth exactly what it sells for
now, so waiting and selling are equal. This model looks for moments when waiting loses. It
estimates how many points holding to the stop, the target or 15:10 should gain over selling
now. The meters may use it only after it has improved trades on days it had never seen.
"""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

import lightgbm as lgb
import numpy as np

from .costs import round_trip
from .day import EXIT_BAR, FIRST_SIGNAL
from .features import NAMES
from .features import VERSION as FEATURES
from .samples import DaySamples
from .settings import Settings

VERSION = 1
SELL_BELOW = -0.1  # share of the stop; smaller differences are not worth acting on
INPUTS = (*NAMES, "progress", "gain_so_far", "minutes_held")
ENTRY_EVERY = 15  # learn from one possible purchase in fifteen minutes on each side
STATE_EVERY = 3  # and look at every third minute while it is held
INNER_FOLDS, GAP_DAYS = 3, 2
MIN_PROOF = 1.645  # one-sided 95%
SHAPE = {
    "objective": "regression",
    "num_leaves": 6,
    "learning_rate": 0.04,
    "feature_fraction": 0.5,
    "bagging_fraction": 0.7,
    "bagging_freq": 1,
    "lambda_l2": 50.0,
    "max_bin": 63,
    "seed": 7,
    "deterministic": True,
    "force_row_wise": True,
    "verbosity": -1,
}
ROUNDS = 150


def held_inputs(x: np.ndarray, price, paid: float, minutes_held, settings: Settings) -> np.ndarray:
    """Model inputs while holding. `x` has the usual features of each minute for this side.

    The live screen calls this with one row, and the backtest with a whole trade.
    """
    price = np.asarray(price, float)
    stop = max(paid - settings.stop_points, 0.05)
    progress = (price - stop) / (paid + settings.target_points - stop)
    extra = np.column_stack([progress, price - paid, minutes_held])
    return np.concatenate([x, extra], axis=1).astype(np.float32)


@dataclass
class Held:
    """The minutes of one trade in which it could have been sold early."""

    bars: np.ndarray  # a decision is made when each of these bars ends
    inputs: np.ndarray
    net_now: np.ndarray  # net points if SELL is shown at the end of the bar
    net_now_wide: np.ndarray
    sold_bar: np.ndarray


def held_minutes(day: DaySamples, side: int, at: int, settings: Settings) -> Held | None:
    """`at` is the signal bar, counted like the samples. None if there is nothing to decide."""
    place = day.contract[side, at]
    first = at + FIRST_SIGNAL + 1 + settings.delay_minutes
    bars = np.arange(first, min(int(day.touch[side, at]), EXIT_BAR))
    if place < 0 or not len(bars):
        return None
    # Selling early must really be earlier than the sale that is coming anyway.
    sold = day.now_bar[side, bars, place]
    price = day.price[side, bars, place].astype(float)
    bars = bars[(sold >= 0) & (sold < day.exit_bar[side, at]) & np.isfinite(price)]
    if not len(bars):
        return None
    paid = float(day.paid[side, at])
    paid_wide = 2 * paid - float(day.price_at_entry[side, at])
    size = settings.lot_size

    def net(cost, got):
        return got - cost - round_trip(cost, got, size) / size

    return Held(
        bars,
        held_inputs(
            day.x_all[side, bars - FIRST_SIGNAL],
            day.price[side, bars, place],
            paid,
            bars - first + 1,
            settings,
        ),
        net(paid, day.now_price[side, bars, place].astype(float)),
        net(paid_wide, day.now_price_wide[side, bars, place].astype(float)),
        day.now_bar[side, bars, place],
    )


def first_sell(gains: np.ndarray, bars: np.ndarray, stop_points: float) -> int:
    """Position of the first minute that confirms the one before it, or -1.

    Like BUY, SELL needs a full minute, so one odd reading does nothing.
    """
    low = gains <= SELL_BELOW * stop_points
    confirmed = low[1:] & low[:-1] & (np.diff(bars) == 1)
    return int(confirmed.argmax()) + 1 if confirmed.any() else -1


def sampled_trades(day: DaySamples, settings: Settings):
    """Possible trades spread over the day: (side, signal bar, held minutes)."""
    usable = day.usable
    for at in range(day.date.toordinal() % ENTRY_EVERY, day.net.shape[1], ENTRY_EVERY):
        for side in (0, 1):
            if usable[side, at]:
                held = held_minutes(day, side, at, settings)
                if held is not None:
                    yield side, at, held


class Lessons:
    """What each day teaches about holding. Worked out once, because every block reuses it."""

    def __init__(self, settings: Settings):
        self._settings = settings
        self._known: dict = {}

    def rows(self, days: list[DaySamples]) -> tuple[np.ndarray, np.ndarray]:
        pairs = [self._day(day) for day in days]
        return np.concatenate([x for x, _ in pairs]), np.concatenate([g for _, g in pairs])

    def _day(self, day: DaySamples) -> tuple[np.ndarray, np.ndarray]:
        if day.date not in self._known:
            inputs, gains = [np.empty((0, len(INPUTS)), np.float32)], [np.empty(0)]
            rows = slice(day.date.toordinal() % STATE_EVERY, None, STATE_EVERY)
            for side, at, held in sampled_trades(day, self._settings):
                inputs.append(held.inputs[rows])
                gains.append(float(day.net[side, at]) - held.net_now[rows])
            self._known[day.date] = np.concatenate(inputs), np.concatenate(gains)
        return self._known[day.date]


def _fit(x: np.ndarray, gain: np.ndarray) -> lgb.Booster:
    options = SHAPE | {"min_data_in_leaf": max(20, min(1000, len(gain) // 50))}
    data = lgb.Dataset(x, label=gain, feature_name=list(INPUTS))
    return lgb.train(options, data, num_boost_round=ROUNDS)


@dataclass
class HoldModel:
    booster: lgb.Booster
    slope: float
    shift: float

    def gain(self, inputs: np.ndarray) -> np.ndarray:
        """Points that holding should gain over selling now. Below zero favours selling."""
        if self.slope == 0:
            return np.full(len(inputs), self.shift)
        return self.slope * self.booster.predict(inputs) + self.shift

    def state(self) -> dict:
        return {
            "version": VERSION,
            "inputs": list(INPUTS),
            "trees": self.booster.model_to_string(),
            "slope": self.slope,
            "shift": self.shift,
        }

    @classmethod
    def from_state(cls, state: dict) -> "HoldModel":
        if state["version"] != VERSION or state["inputs"] != list(INPUTS):
            raise ValueError("This early-sell model was trained on different inputs.")
        return cls(lgb.Booster(model_str=state["trees"]), state["slope"], state["shift"])


def train_hold(days: list[DaySamples], lessons: Lessons) -> HoldModel:
    """Learn from `days`, then shrink the estimates to what held up on later days."""
    guesses, truths = [], []
    size = len(days) // (INNER_FOLDS + 2)
    for fold in range(INNER_FOLDS):
        start = len(days) - (INNER_FOLDS - fold) * size
        stop = start + size if fold < INNER_FOLDS - 1 else len(days)
        booster = _fit(*lessons.rows(days[: start - GAP_DAYS]))
        x, gain = lessons.rows(days[start:stop])
        guesses.append(booster.predict(x))
        truths.append(gain)
    guess, truth = np.concatenate(guesses), np.concatenate(truths)
    centred = guess - guess.mean()
    spread = float((centred**2).sum())
    slope = float((centred * truth).sum() / spread) if spread > 0 else 0.0
    slope = min(max(slope, 0.0), 1.0)  # no skill on later days means no opinion
    shift = float(truth.mean() - slope * guess.mean())
    return HoldModel(_fit(*lessons.rows(days)), slope, shift)


def cached_hold(
    folder: Path,
    days: list[DaySamples],
    digests: list[str],
    settings: Settings,
    lessons: Lessons,
):
    """Train, or read back the same training from an earlier evening. Returns (model, file)."""
    text = "|".join([str(VERSION), str(FEATURES), settings.trade_key, *digests])
    path = folder / f"hold-{hashlib.sha256(text.encode()).hexdigest()[:20]}.json"
    if path.exists():
        return HoldModel.from_state(json.loads(path.read_text(encoding="utf-8"))), path
    model = train_hold(days, lessons)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(model.state()), encoding="utf-8")
    temporary.replace(path)
    return model, path


@dataclass(frozen=True)
class HoldProof:
    """Early SELL against simply waiting, on possible trades from unseen days."""

    trades: int
    sold_early: int
    waiting: float  # average net points of all trades without early SELL
    selling: float  # and with it
    certainty: float  # improvement divided by its uncertainty, judged day by day

    @property
    def proven(self) -> bool:
        return self.certainty > MIN_PROOF


def prove(blocks: list[tuple[HoldModel, list[DaySamples]]], settings: Settings) -> HoldProof:
    """Each block has a model and the later days it had not seen."""
    improvement, waiting, early = [], [], 0
    for model, days in blocks:
        trades = [
            (n, *trade) for n, day in enumerate(days) for trade in sampled_trades(day, settings)
        ]
        if not trades:
            continue
        values = model.gain(np.concatenate([held.inputs for *_, held in trades]))
        ends = np.cumsum([len(held.bars) for *_, held in trades])
        per_day = np.zeros(len(days))
        for (number, side, at, held), part in zip(trades, np.split(values, ends[:-1]), strict=True):
            wait = float(days[number].net[side, at])
            waiting.append(wait)
            sell = first_sell(part, held.bars, settings.stop_points)
            if sell >= 0:
                early += 1
                per_day[number] += float(held.net_now[sell]) - wait
        improvement.append(per_day)
    daily = np.concatenate(improvement) if improvement else np.zeros(0)
    count = len(waiting)
    if not count:
        return HoldProof(0, 0, 0.0, 0.0, 0.0)
    # Trades on one day overlap, so a day counts as one piece of evidence.
    noise = float(daily.std(ddof=1) * np.sqrt(len(daily))) if len(daily) > 1 else 0.0
    average = float(np.mean(waiting))
    return HoldProof(
        count,
        early,
        average,
        average + float(daily.sum()) / count,
        float(daily.sum()) / noise if noise > 0 else 0.0,
    )
