"""The models: how they learn, how their confidence is made honest, and how they are saved."""

import hashlib
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np
from scipy.special import expit, logit

from .features import NAMES, VERSION
from .holding import HoldModel
from .journal import TRADE_WEIGHT, Lived
from .samples import DaySamples

try:
    import lightgbm as lgb
except OSError:  # its library needs a Microsoft file that some Windows computers lack
    raise SystemExit(
        "Stopped: a Microsoft component is missing. Open a terminal, run\n"
        "  winget install Microsoft.VCRedist.2015+.x64\n"
        "and then start the training again."
    ) from None

EVERY = 3  # neighbouring minutes tell nearly the same story, so learn from one in three
INNER_FOLDS = 3
GAP_DAYS = 2


@dataclass(frozen=True)
class Recipe:
    """A way of training. Each new recipe tried makes a lucky result more likely, so the
    engine counts them. Add ideas here sparingly."""

    name: str
    kind: str  # "trees" or "linear"
    settings: dict = field(default_factory=dict)

    @property
    def key(self) -> str:
        text = json.dumps(asdict(self) | {"features": VERSION}, sort_keys=True)
        return hashlib.sha256(text.encode()).hexdigest()[:12]


RECIPES = [
    Recipe("Decision trees", "trees", {"num_leaves": 15, "rounds": 150, "learning_rate": 0.04}),
    Recipe("Small trees", "trees", {"num_leaves": 4, "rounds": 250, "learning_rate": 0.04}),
    Recipe("Weighted sum", "linear", {"shrink": 300.0}),
]


def training_rows(days: list[DaySamples], every: int = EVERY):
    """Features, wins and net points, with calls and puts pooled together."""
    x, won, net = [], [], []
    for number, day in enumerate(days):
        usable = day.usable
        # A different starting minute each day, so every minute is learned from.
        bars = np.arange(number % every, day.net.shape[1], every)
        for side in (0, 1):
            chosen = bars[usable[side, bars]]
            x.append(day.x[side, chosen])
            won.append(day.won[side, chosen])
            net.append(day.net[side, chosen])
    return np.concatenate(x), np.concatenate(won), np.concatenate(net)


def _fit_trees(x, won, weight, settings: dict) -> dict:
    options = {
        "objective": "binary",
        "num_leaves": settings["num_leaves"],
        "learning_rate": settings["learning_rate"],
        "min_data_in_leaf": max(20, min(500, len(won) // 50)),
        "feature_fraction": 0.5,
        "bagging_fraction": 0.7,
        "bagging_freq": 1,
        "lambda_l2": 20.0,
        "max_bin": 63,
        "seed": 7,
        "deterministic": True,
        "force_row_wise": True,
        "verbosity": -1,
    }
    data = lgb.Dataset(x, label=won.astype(np.int8), weight=weight, feature_name=list(NAMES))
    return {"trees": lgb.train(options, data, num_boost_round=settings["rounds"]).model_to_string()}


def _fit_linear(x, won, weight, settings: dict) -> dict:
    """Logistic regression with shrinkage, solved by Newton's method."""
    with np.errstate(all="ignore"):
        known = np.isfinite(x)
        count = np.maximum(known.sum(0), 1)
        center = np.where(known, x, 0).sum(0, dtype=float) / count
        scale = np.sqrt((np.where(known, x - center, 0) ** 2).sum(0, dtype=float) / count)
    scale = np.where(scale > 1e-9, scale, 1.0)
    table = _standard(x, center, scale)
    table = np.column_stack([table, np.ones(len(table))])
    penalty = np.full(table.shape[1], settings["shrink"])
    penalty[-1] = 1e-6
    weights = np.zeros(table.shape[1])
    for _ in range(12):
        chance = expit(table @ weights)
        slope = table.T @ (weight * (won - chance)) - penalty * weights
        curve = (table * (weight * chance * (1 - chance))[:, None]).T @ table + np.diag(penalty)
        step = np.linalg.solve(curve, slope)
        weights += step
        if np.abs(step).max() < 1e-6:
            break
    return {"center": center.tolist(), "scale": scale.tolist(), "weights": weights.tolist()}


def _standard(x, center, scale):
    table = np.clip((x - center) / scale, -4, 4)
    return np.where(np.isfinite(table), table, 0.0)


class Scorer:
    """Turns features into a raw score."""

    def __init__(self, kind: str, state: dict):
        self.kind, self.state = kind, state
        self._booster = lgb.Booster(model_str=state["trees"]) if kind == "trees" else None

    def __call__(self, x: np.ndarray) -> np.ndarray:
        if self._booster is not None:
            return logit(np.clip(self._booster.predict(x), 1e-6, 1 - 1e-6))
        weights = np.array(self.state["weights"])
        table = _standard(x, np.array(self.state["center"]), np.array(self.state["scale"]))
        return table @ weights[:-1] + weights[-1]

    def importance(self) -> dict[str, float]:
        if self._booster is not None:
            values = self._booster.feature_importance("gain").astype(float)
        else:
            values = np.abs(np.array(self.state["weights"])[:-1])
        total = values.sum() or 1.0
        return dict(sorted(zip(NAMES, (values / total).tolist(), strict=True), key=lambda p: -p[1]))


def _fit(kind: str, x, won, settings: dict, own: tuple | None = None) -> Scorer:
    """`own` is what your trades add, as features and wins."""
    weight = np.ones(len(won))
    if own is not None and len(own[1]):
        x, won = np.concatenate([x, own[0]]), np.concatenate([won, own[1]])
        weight = np.concatenate([weight, np.full(len(own[1]), float(TRADE_WEIGHT))])
    return Scorer(kind, (_fit_trees if kind == "trees" else _fit_linear)(x, won, weight, settings))


def _calibrate(scores: np.ndarray, won: np.ndarray) -> tuple[float, float]:
    """Slope and shift that turn scores into true win rates on days the model had not seen.

    When the scores say nothing about unseen days, the slope goes to zero and every
    confidence becomes the plain average win rate.
    """
    slope, shift = 1.0, 0.0
    for _ in range(25):
        chance = expit(slope * scores + shift)
        weight = chance * (1 - chance)
        first = np.array([((won - chance) * scores).sum(), (won - chance).sum()])
        cross = (weight * scores).sum()
        second = np.array(
            [[(weight * scores**2).sum() + 1e-6, cross], [cross, weight.sum() + 1e-6]]
        )
        step = np.linalg.solve(second, first)
        slope, shift = slope + step[0], shift + step[1]
        if np.abs(step).max() < 1e-8:
            break
    if slope <= 0:
        rate = np.clip(won.mean(), 1e-3, 1 - 1e-3)
        return 0.0, float(logit(rate))
    return float(slope), float(shift)


@dataclass
class Model:
    recipe: Recipe
    scorer: Scorer
    slope: float
    shift: float
    average_win: float  # net points when the target came first
    average_loss: float  # net points otherwise, as a positive number
    trained_through: str
    training_days: int
    trade_key: str
    hold: HoldModel | None = None  # the early SELL signal, only once it has proved itself

    @property
    def break_even(self) -> float:
        """The win rate at which trades like these earn nothing."""
        total = self.average_win + self.average_loss
        return self.average_loss / total if total > 0 else 1.0

    def confidence(self, x: np.ndarray) -> np.ndarray:
        """Chance that the target comes before the stop. NaN where there is no data."""
        flat = x.reshape(-1, x.shape[-1])
        known = np.isfinite(flat[:, 1:]).any(1)
        result = np.full(len(flat), np.nan)
        if known.any():
            result[known] = expit(self.slope * self.scorer(flat[known]) + self.shift)
        return result.reshape(x.shape[:-1])

    def save(self, path: Path) -> None:
        values = {
            "recipe": asdict(self.recipe),
            "kind": self.scorer.kind,
            "state": self.scorer.state,
            "features": list(NAMES),
            "feature_version": VERSION,
            **{n: getattr(self, n) for n in _PLAIN},
            "hold": self.hold.state() if self.hold else None,
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(values), encoding="utf-8")
        temporary.replace(path)

    @classmethod
    def load(cls, path: Path) -> "Model":
        values = json.loads(path.read_text(encoding="utf-8"))
        if values["feature_version"] != VERSION or values["features"] != list(NAMES):
            raise ValueError("This model was trained on different inputs.")
        return cls(
            Recipe(**values["recipe"]),
            Scorer(values["kind"], values["state"]),
            **{n: values[n] for n in _PLAIN},
            hold=HoldModel.from_state(values["hold"]) if values.get("hold") else None,
        )


_PLAIN = (
    "slope", "shift", "average_win", "average_loss", "trained_through", "training_days",
    "trade_key",
)  # fmt: skip


def train(
    recipe: Recipe, days: list[DaySamples], trade_key: str, lived: Lived | None = None
) -> Model:
    """Learn from `days`, then measure honesty on later parts the model had not seen.

    `lived` adds your own trades to what is learned, but never to what is measured.
    """

    def own(days):
        return lived.rows(days) if lived else None

    scores, truths = [], []
    size = len(days) // (INNER_FOLDS + 2)
    for fold in range(INNER_FOLDS):
        start = len(days) - (INNER_FOLDS - fold) * size
        stop = start + size if fold < INNER_FOLDS - 1 else len(days)
        x, won, _ = training_rows(days[: start - GAP_DAYS])
        scorer = _fit(recipe.kind, x, won, recipe.settings, own(days[: start - GAP_DAYS]))
        x, won, _ = training_rows(days[start:stop])
        scores.append(scorer(x))
        truths.append(won)
    slope, shift = _calibrate(np.concatenate(scores), np.concatenate(truths))
    x, won, net = training_rows(days)
    return Model(
        recipe,
        _fit(recipe.kind, x, won, recipe.settings, own(days)),
        slope,
        shift,
        float(net[won].mean()) if won.any() else 0.0,
        float(-net[~won].mean()) if (~won).any() else 0.0,
        days[-1].date.isoformat(),
        len(days),
        trade_key,
    )
