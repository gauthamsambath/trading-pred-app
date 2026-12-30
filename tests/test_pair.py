"""The trained pair: what it sees live must be what it was trained on, and it trades by itself."""

from dataclasses import replace
from datetime import timedelta

import numpy as np
import pytest
from practice import PracticeSource
from test_display import START
from test_replay import DAY, run, shelf
from test_trial import Bench

from collector.config import CollectorError
from collector.indexes import BANKNIFTY
from collector.market import session_for
from collector.upstox.instruments import Instrument
from display.board import Board
from display.pair import PairTrial
from engine.day import MINUTES, Past
from engine.features import NAMES, choose_strikes, features
from engine.gaps import fill_gaps
from engine.pair import PATH_NAMES, RULE_NAMES, Line, Pair, Points, path_inputs, rule_inputs
from engine.pricing import CALL, PUT
from engine.settings import Settings
from paper.window import depth_on
from replay.player import Player


def line(inputs, shift=0.0, **weights):
    """A model that adds up a few inputs."""
    names = list(inputs)
    values = np.zeros(len(names) + 1)
    for name, weight in weights.items():
        values[names.index(name)] = weight
    return Points(Line(np.zeros(len(names)), np.ones(len(names)), values), 1.0, shift)


def pair(buy, leave=None, rules=False):
    return Pair("pair-test", buy, leave, rules, 1.0, 12, 1.0, "2026-12-30")


@pytest.fixture(scope="module")
def days():
    source = PracticeSource(3)
    return [source.load(item) for item in source.items()]


def rows(day, bar):
    """The live feed's rows for one finished minute: every index price, and the last of the rest."""
    base = {"previous_close": None}
    for value in day.spot[bar]:
        yield base | {"key": BANKNIFTY.key, "price": float(value)}
    yield base | {"key": "NSE_INDEX|India VIX", "price": float(day.vix[bar])}
    for side, kind in ((CALL, "CE"), (PUT, "PE")):
        for place, strike in enumerate(day.strikes):
            price = day.options["close"][side, bar, place]
            if np.isfinite(price):
                total = np.nansum(day.options["volume"][side, : bar + 1, place])
                yield base | {
                    "key": f"{kind}{strike:.0f}",
                    "price": float(price),
                    "open_interest": float(day.options["oi"][side, bar, place]),
                    "volume": int(total),
                }


def test_the_live_inputs_are_the_ones_it_was_trained_on(days):
    past = Past().after(days[0]).after(days[1])
    day, settings = days[2], Settings()
    session = session_for(day.date)
    options = [
        Instrument(f"{kind}{k:.0f}", f"{kind}{k:.0f}", kind, day.expiry, float(k), 30, "")
        for kind in ("CE", "PE")
        for k in day.strikes
    ]
    board = Board(session, options, settings)
    for bar in range(200):
        board.update(list(rows(day, bar)), session.start + timedelta(minutes=bar, seconds=59))
    strikes, _ = choose_strikes(day, settings)
    trained = features(day, past, strikes)[:, 5:200]
    np.testing.assert_allclose(board.inputs(past)[:, 5:200], trained, rtol=2e-3, atol=2e-3)
    strike = float(day.strikes[len(day.strikes) // 2])
    place = len(day.strikes) // 2
    np.testing.assert_allclose(
        board.path(PUT, strike)[:200], day.options["close"][PUT, :200, place]
    )


def test_a_trades_story_never_uses_later_minutes():
    prices = 200 + np.cumsum(np.random.default_rng(1).normal(0, 2, 60))
    prices[10:13] = np.nan
    whole = path_inputs(prices, 201, 30, 1)
    assert whole.shape == (60, len(PATH_NAMES))
    np.testing.assert_array_equal(path_inputs(prices[:25], 201, 30, 1), whole[:25])
    seen = dict(zip(PATH_NAMES, whole[-1], strict=True))
    assert seen["best"] == pytest.approx(np.nanmax(prices) - 201, abs=1e-4)
    assert seen["minutes_held"] == 60 and seen["gain"] == pytest.approx(prices[-1] - 201, abs=1e-4)


def test_rules_point_the_other_way_for_puts(days):
    x = features(days[1], Past())
    calls, puts = rule_inputs(x, days[1].spot[:, 3])
    np.testing.assert_array_equal(calls, -puts)
    assert calls.shape == (MINUTES, len(RULE_NAMES)) and set(np.unique(calls)) <= {-1, 0, 1}


def test_a_saved_pair_gives_the_same_opinions(tmp_path, days):
    x, closes = features(days[1], Past()), days[1].spot[:, 3]
    made = pair(line((*NAMES, *RULE_NAMES), move_5m=1, steady_rule=2), line(NAMES), rules=True)
    made.save(tmp_path / "pair.json")
    again = Pair.load(tmp_path / "pair.json")
    np.testing.assert_array_equal(again.promise(x, closes), made.promise(x, closes))
    assert again.exit and again.trained == "2026-12-30"
    text = (tmp_path / "pair.json").read_text().replace('"features": ', '"features": 9')
    (tmp_path / "pair.json").write_text(text)
    with pytest.raises(ValueError):
        Pair.load(tmp_path / "pair.json")


class PairBench(Bench):
    def __init__(self, folder, models):
        self.models = models
        super().__init__(folder, {})

    def open(self):
        return PairTrial(
            self.models, Past(), self.nifty, self.folder, lambda c: depth_on(self.boards(), c)
        )


def test_it_buys_the_better_side_and_leaves_when_the_exit_model_says_so(tmp_path):
    leave = line((*NAMES, *PATH_NAMES), shift=2.5, minutes_held=-1.0)  # below -1.2 from minute 4
    m = PairBench(tmp_path, pair(line(NAMES, is_call=3.0), leave))
    m.until(6.9)
    assert not m.trial.account.fills
    held = m.until(7.4).holding
    assert held.contract.side == "call"
    first = m.trial._bought_bar
    m.until(16)
    sold = m.fills("sell")[0]
    # Minutes 4 and 5 of the trade both say sell.
    assert int((sold.time_ms / 1000 - START.timestamp()) // 60) == first + 5
    assert "not proven" in m.trial.snapshot(START + timedelta(minutes=16))["text"].lower()


def test_it_asks_for_more_after_a_loss_and_buys_nothing_without_a_promise(tmp_path):
    m = PairBench(tmp_path, pair(line(NAMES, is_call=1.5)))
    m.until(7.5)
    held = m.trial.account.holding
    assert held
    m.until(8.5, m.nifty_spot - 40)  # far enough for the stop of 12 points
    assert m.fills("sell") and not m.trial.account.holding
    lost = 1 - m.trial.account.cash / m.trial.account.opening
    assert m.trial._asks() == pytest.approx(1 + 40 * lost, abs=0.01) if lost < 0.05 else True
    m.until(15)
    assert len(m.bought) == 1  # 1.5 points are no longer enough


def test_the_trained_models_trade_the_account_on_screen_and_you_can_sell(tmp_path):
    made = Player(tmp_path, tmp_path / "trades", shelf(tmp_path), models=True)
    with pytest.raises(CollectorError, match="pair.json"):
        made.start(made.shelf.load(DAY))
    file = tmp_path / "data" / "engine" / "NIFTY" / "pair.json"
    pair(line(NAMES, is_call=3.0), line((*NAMES, *PATH_NAMES), shift=0.5)).save(file)
    made.start(made.shelf.load(DAY))
    assert made.speed == 75
    run(made, 6 * 60, 30)
    assert "start after" in made.snapshot("NIFTY")["text"]
    while not made.window.account.holding:
        assert made._second < 60 * 60
        made.move(5)
    assert made.desk.snapshot(made.now)["position"]["side"] == "call"
    assert "By trained models" in [o["note"] for o in made.window.snapshot(made.now)["orders"]]
    made.move(120)
    text = made.snapshot("NIFTY")["text"]
    assert "holding on is worth +0.50" in text
    made.window.act({"type": "sell_held"}, made.now)
    made.move(5)
    assert "Buy model: call +3.00" in made.snapshot("NIFTY")["text"]
    assert not made.window.account.holding
    assert [fill.action for fill in made.window.account.fills][:2] == ["buy", "sell"]


def test_missing_far_strikes_follow_the_index(days):
    day = days[1]
    away = np.abs(day.spot[:, 3][:, None] - day.strikes[None]) > 4 * day.step
    hidden = {k: np.where(away, np.nan, v) for k, v in day.options.items()}
    filled = fill_gaps(replace(day, options=hidden)).options
    known = np.isfinite(hidden["close"])
    np.testing.assert_array_equal(filled["close"][known], day.options["close"][known])
    added = np.isfinite(filled["close"]) & ~known & np.isfinite(day.options["close"])
    assert added.any()
    off = np.abs(filled["close"] - day.options["close"])[added]
    assert np.median(off) < 3 and (filled["high"][added] >= filled["low"][added]).all()
