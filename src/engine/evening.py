"""The evening run: test every recipe on unseen days, then apply the promotion gate."""

import hashlib
import json
import logging
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import numpy as np

from collector.config import CollectorError
from collector.files import write_text

from . import gate
from .account import Year, carry, growth
from .features import NAMES
from .holding import HoldModel, HoldProof, Lessons, cached_hold, prove, train_hold
from .journal import Lived, OwnTrade
from .models import GAP_DAYS, RECIPES, Model, Recipe, train
from .replay import Trade, daily_rupees, opening_range_trades, random_trades, replay_day
from .samples import DaySamples, SampleStore
from .settings import Settings
from .stats import sharpe

log = logging.getLogger("engine")

MIN_TRAIN_DAYS = 250
MAX_TRAIN_DAYS = 750
TEST_BLOCK = 20
MIN_TEST_DAYS = 60
PAPER_DAYS, PAPER_TRADES, PAPER_LIMIT = 20, 10, 60
LIVE_REVIEW_TRADES = 40


@dataclass
class RecipeResult:
    recipe: Recipe
    trades: list[Trade]
    checks: list[gate.Check] = field(default_factory=list)
    peak: float = 0.0  # highest confidence seen on unseen days
    ranking: list[tuple[float, float, int]] = field(default_factory=list)
    years: list[Year] = field(default_factory=list)  # one account carried from day to day
    fixed_years: list[Year] = field(default_factory=list)  # the same, without buying more lots

    @property
    def passed(self) -> bool:
        return bool(self.checks) and all(c.passed for c in self.checks)


@dataclass
class Evening:
    source: str
    can_go_live: bool
    settings: Settings
    days: list[DaySamples]
    tested: list[DaySamples]
    results: list[RecipeResult]
    simple: dict[str, list[Trade]]
    importance: dict[str, float]
    news: list[str]
    live: dict | None
    trial: dict | None
    early_sell: HoldProof
    own: list[OwnTrade] = field(default_factory=list)  # trades you made yourself
    simple_years: dict[str, list[Year]] = field(default_factory=dict)

    @property
    def best(self) -> RecipeResult:
        """The one that passed and grows a carried account most. Steadiness settles a tie."""
        dates = [d.date for d in self.tested]
        return max(
            self.results,
            key=lambda r: (r.passed, growth(r.years), sharpe(daily_rupees(r.trades, dates))),
        )


class Registry:
    """Which model is live, which one is on trial, and every idea tried so far."""

    def __init__(self, folder: Path):
        self.folder = folder
        self._path = folder / "registry.json"
        self.live: dict | None = None
        self.trial: dict | None = None
        self.retired: list[dict] = []
        self.tried: dict[str, dict] = {}
        if self._path.exists():
            saved = json.loads(self._path.read_text(encoding="utf-8"))
            self.live, self.trial = saved["live"], saved["trial"]
            self.retired, self.tried = saved["retired"], saved["tried"]

    def save(self) -> None:
        values = {n: getattr(self, n) for n in ("live", "trial", "retired", "tried")}
        write_text(self._path, json.dumps(values, indent=1))

    def model(self, entry: dict) -> Model:
        return Model.load(self.folder / "models" / f"{entry['id']}.json")

    def retire(self, role: str, reason: str, today: date) -> None:
        entry = getattr(self, role)
        self.retired.append(entry | {"was": role, "reason": reason, "retired": today.isoformat()})
        setattr(self, role, None)


def folds(count: int) -> list[tuple[slice, slice]]:
    """Train on the past, leave a gap, test on the next month, then move forward."""
    result = []
    for start in range(MIN_TRAIN_DAYS + GAP_DAYS, count, TEST_BLOCK):
        end = start - GAP_DAYS
        result.append(
            (slice(max(0, end - MAX_TRAIN_DAYS), end), slice(start, min(start + TEST_BLOCK, count)))
        )
    return result


class Engine:
    def __init__(self, source, folder: Path, settings: Settings, today: date, recipes=None, own=()):
        self.source, self.folder, self.settings, self.today = source, folder, settings, today
        self.recipes = recipes or RECIPES
        self.registry = Registry(folder)
        self.own = list(own)
        self._lived = Lived(self.own, settings)

    def run(self) -> Evening:
        samples = SampleStore(self.folder / "samples", self.settings).build(self.source)
        need = MIN_TRAIN_DAYS + GAP_DAYS + MIN_TEST_DAYS
        if len(samples) < need:
            raise CollectorError(
                f"There are {len(samples)} usable days of {self.source.name} data. Training "
                f"needs at least {need}, so that enough days are left for an unseen test."
            )
        plan = folds(len(samples))
        tested = samples[plan[0][1].start :]
        digests = [s.digest for s in samples]
        lessons = Lessons(self.settings)
        holds = self._walk_holds(samples, digests, plan, lessons)
        blocks = [(h, samples[future]) for h, (_, future) in zip(holds, plan, strict=True)]
        proof = prove(blocks, self.settings)
        usable = holds if proof.proven else [None] * len(plan)
        results = [self._walk(recipe, samples, digests, plan, usable) for recipe in self.recipes]

        dates = [d.date for d in tested]
        for result in results:
            self.registry.tried[f"{result.recipe.key}-{self.settings.trade_key}"] = {
                "name": result.recipe.name,
                "sharpe": sharpe(daily_rupees(result.trades, dates)),
            }
        range_column = NAMES.index("opening_range")
        simple = {
            "the opening-range rule": [
                t for d in tested for t in opening_range_trades(d, self.settings, range_column)
            ],
            "random trades": [t for d in tested for t in random_trades(d, self.settings)],
        }
        simple_years = {
            "the opening-range rule": carry(
                tested, self.settings, lambda d, s: opening_range_trades(d, s, range_column)
            ),
            "random trades": carry(tested, self.settings, random_trades),
        }
        rivals = {name: sum(t.rupees for t in trades) for name, trades in simple.items()}
        tried = [entry["sharpe"] for entry in self.registry.tried.values()]
        for result in results:
            against = dict(rivals)
            live = self.registry.live
            if live and live["recipe"] != result.recipe.key:
                rival = next((r for r in results if r.recipe.key == live["recipe"]), None)
                if rival:
                    against["the live model's method"] = sum(t.rupees for t in rival.trades)
            result.checks = gate.backtest_checks(result.trades, tested, tried, against)
            result.checks += gate.account_checks(result.years, result.fixed_years)

        evening = Evening(
            self.source.name, self.source.can_go_live, self.settings, samples, tested, results,
            simple, {}, [], None, None, proof, self.own, simple_years,
        )  # fmt: skip
        recent = samples[-MAX_TRAIN_DAYS:]
        newest = train(evening.best.recipe, recent, self.settings.trade_key, self._lived)
        if proof.proven:
            newest.hold = train_hold(recent, lessons)
        evening.importance = newest.scorer.importance()
        newest.save(self.folder / "newest.json")
        if self.source.can_go_live:
            evening.news = self._promote(evening, newest)
        evening.live, evening.trial = self.registry.live, self.registry.trial
        self.registry.save()
        return evening

    def _walk_holds(self, samples, digests, plan, lessons) -> list[HoldModel]:
        """The early SELL model for every test block, trained only on earlier days."""
        folder = self.folder / "folds"
        folder.mkdir(parents=True, exist_ok=True)
        found, used = [], set()
        for number, (past, _) in enumerate(plan, 1):
            model, path = cached_hold(folder, samples[past], digests[past], self.settings, lessons)
            found.append(model)
            used.add(path)
            log.info("Early SELL: trained block %s of %s", number, len(plan))
        for old in set(folder.glob("hold-*.json")) - used:
            old.unlink()
        return found

    def _walk(self, recipe: Recipe, samples, digests, plan, holds) -> RecipeResult:
        """Confidence for every unseen day, each from a model trained only on earlier days."""
        cache = self.folder / "folds"
        cache.mkdir(parents=True, exist_ok=True)
        trades: list[Trade] = []
        said, did = [], []
        used = set()
        opinions = {}
        for number, ((past, future), hold) in enumerate(zip(plan, holds, strict=True), 1):
            # A finished block never needs training again, so only new blocks take time.
            mine = self._lived.mark(samples[past])
            text = "|".join([recipe.key, self.settings.trade_key, *digests[past], *mine])
            path = cache / f"{recipe.key}-{hashlib.sha256(text.encode()).hexdigest()[:20]}.json"
            used.add(path)
            if path.exists():
                model = Model.load(path)
            else:
                model = train(recipe, samples[past], self.settings.trade_key, self._lived)
                model.save(path)
            confidence = model.confidence(np.stack([d.x for d in samples[future]]))
            log.info("%s: tested block %s of %s", recipe.name, number, len(plan))
            for day, reading in zip(samples[future], confidence, strict=True):
                trades += replay_day(day, reading, model.break_even, self.settings, hold)
                opinions[day.date] = reading, model.break_even, hold
                usable = day.usable & np.isfinite(reading)
                said.append(reading[usable])
                did.append(day.won[usable])
        for old in cache.glob(f"{recipe.key}-*.json"):
            if old not in used:
                old.unlink()
        said, did = np.concatenate(said), np.concatenate(did)
        result = RecipeResult(recipe, trades, peak=float(said.max()))

        def play(day, settings):
            reading, break_even, hold = opinions[day.date]
            return replay_day(day, reading, break_even, settings, hold)

        unseen = samples[plan[0][1].start :]
        result.years = carry(unseen, self.settings, play)
        result.fixed_years = carry(unseen, self.settings, play, self.settings.lots)
        order = np.argsort(said, kind="stable")
        for part in np.array_split(order, 10):
            result.ranking.append((float(said[part].mean()), float(did[part].mean()), len(part)))
        return result

    # Promotion. A model that passes the backtest is frozen, then judged on days that had
    # not happened yet when it was frozen.

    def _promote(self, evening: Evening, newest: Model) -> list[str]:
        news = []
        registry = self.registry
        for role in ("live", "trial"):
            entry = getattr(registry, role)
            if entry and entry["trade_key"] != self.settings.trade_key:
                registry.retire(role, "the trade settings changed", self.today)
                news.append(f"The {role} model was retired because the trade settings changed.")
        if registry.live:
            news += self._review_live(evening.days)
        if registry.trial:
            news += self._review_trial(evening.days)
        elif evening.best.passed:
            best = evening.best
            name = f"{self.today.isoformat()}-{best.recipe.key}"
            newest.save(registry.folder / "models" / f"{name}.json")
            registry.trial = {
                "id": name,
                "recipe": best.recipe.key,
                "name": best.recipe.name,
                "trade_key": self.settings.trade_key,
                "frozen": max(self.today.isoformat(), newest.trained_through),
                "expected_per_trade": float(np.mean([t.rupees for t in best.trades])),
            }
            news.append(
                f"{best.recipe.name} passed the backtest and starts its paper trial. It needs "
                f"{PAPER_DAYS} new trading days and at least {PAPER_TRADES} trades."
            )
        return news

    def _paper(self, entry: dict, days: list[DaySamples], since: str) -> list[Trade]:
        model = self.registry.model(entry)
        trades = []
        for day in days:
            if day.date.isoformat() > since:
                reading = model.confidence(day.x)
                trades += replay_day(day, reading, model.break_even, self.settings, model.hold)
        return trades

    def _review_trial(self, days: list[DaySamples]) -> list[str]:
        registry, trial = self.registry, self.registry.trial
        since = trial["frozen"]
        trades = self._paper(trial, days, since)
        seen = sum(d.date.isoformat() > since for d in days)
        trial["paper"] = {
            "days": seen, "trades": len(trades), "rupees": sum(t.rupees for t in trades)
        }  # fmt: skip
        name = trial["name"]
        if seen < PAPER_DAYS or (len(trades) < PAPER_TRADES and seen < PAPER_LIMIT):
            return [f"{name} is on paper trial: {seen} of {PAPER_DAYS} days, {len(trades)} trades."]
        if len(trades) < PAPER_TRADES:
            registry.retire("trial", "too few paper trades", self.today)
            return [f"{name} was dropped: only {len(trades)} paper trades in {seen} days."]
        rupees = np.array([t.rupees for t in trades])
        noise = 2 * rupees.std(ddof=1) / np.sqrt(len(rupees))
        if rupees.mean() <= 0 or rupees.mean() < trial["expected_per_trade"] - noise:
            registry.retire("trial", "paper results were worse than the backtest", self.today)
            return [f"{name} failed its paper trial: {gate.money(rupees.sum())} in {seen} days."]
        if registry.live:
            rival = sum(t.rupees for t in self._paper(registry.live, days, since))
            if rupees.sum() <= rival:
                registry.retire("trial", "the live model did better", self.today)
                return [f"{name} was dropped because the live model did better on the same days."]
            registry.retire("live", "replaced by a better model", self.today)
        registry.live = trial | {"promoted": self.today.isoformat()}
        registry.trial = None
        return [f"{name} passed its paper trial and is now the live model."]

    def _review_live(self, days: list[DaySamples]) -> list[str]:
        """A live model that starts losing goes back to neutral."""
        live = self.registry.live
        recent = self._paper(live, days, live["promoted"])[-LIVE_REVIEW_TRADES:]
        total = sum(t.rupees for t in recent)
        live["recent"] = {"trades": len(recent), "rupees": total}
        if len(recent) == LIVE_REVIEW_TRADES and total < 0:
            self.registry.retire("live", "lost money on its last 40 signals", self.today)
            return [
                f"{live['name']} was switched off: its last {LIVE_REVIEW_TRADES} signals lost "
                f"{gate.money(-total)}. The meters stay neutral until another model passes."
            ]
        return []
