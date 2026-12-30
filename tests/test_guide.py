"""The after-buy guide: when it says sell, and what it may do about it."""

import json

import numpy as np
import pytest
from test_auto import Hands
from test_display import SPOT
from test_replay import player

from collector.config import CollectorError
from display.guide import Choice, Guide, candle_signs, reach, trend_words, turned
from display.server import SIGNALS, Screen
from engine.journal import read_trades
from paper.account import Account

STOP, TARGET = 30, 45


class Guided(Hands):
    """A paper call is held, winners may run, and the guide is on."""

    def __init__(self, folder, auto=False, **choice):
        super().__init__(folder, on=auto)
        self.guide_file = folder / "paper" / "guide.json"
        self.desk._ride = True
        self.guide = Guide(self.desk, self.paper, self.guide_file, Choice(**{"on": True} | choice))

    def tick(self, minutes, spot, spread=1.0):
        state = super().tick(minutes, spot, spread)
        if hasattr(self, "guide"):
            self.guide.update(self.now)
        self.spot = spot
        return state

    def hold(self):
        self.walk(20, 0, SPOT)
        self.order("buy")
        self.start = self.spot
        return self.desk.snapshot(self.now)

    def step(self, points):
        """Move the option to this far from where it was bought."""
        return self.tick(self.time + 0.05, self.start + 2 * points)


def call(state):
    return state["sides"]["call"]["status"], state["position"]["guide"]


def test_a_gain_moves_the_stop_up_to_the_price_paid_and_it_stays(tmp_path):
    m = Guided(tmp_path)
    position = m.hold()["position"]
    assert position["stop"] == position["entry"] - STOP
    state = m.step(TARGET - 5)
    assert not state["position"]["guide"]["protected"]
    state = m.step(TARGET + 5)
    assert state["position"]["guide"]["protected"]
    assert state["position"]["stop"] == position["entry"]
    status, guide = call(m.step(10))
    assert (status, guide["action"]) == ("HOLD", "hold") and guide["given_back"] > 0
    status, guide = call(m.step(-1))
    assert (status, guide["action"]) == ("SELL", "sell") and "back to what you paid" in guide[
        "text"
    ]
    assert call(m.step(20))[0] == "SELL"  # like a stop, it stays until you sell
    assert m.account.holding and len(m.account.orders) == 1  # it only suggests


def test_full_control_sells_and_the_trade_says_why(tmp_path):
    m = Guided(tmp_path, full=True)
    entry = m.hold()["position"]["entry"]
    m.step(TARGET + 5)
    m.step(-1)
    m.step(-1)
    assert m.account.holding is None and m.account.orders[-1].by == "the after-buy guide"
    (trade,) = m.desk.trades
    assert trade["why"] == "protect" and trade["best"] >= entry + TARGET
    assert m.paper.snapshot(m.now)["orders"][0]["note"] == "By the after-buy guide"
    assert Account(tmp_path / "paper", m.now.date(), 1, lambda c: None).orders[-1].by
    m.file.with_name(f"{m.file.stem}-paper.json").rename(tmp_path / f"{m.now.date()}-paper.json")
    assert len(read_trades(tmp_path, "BANKNIFTY")) == 1


def test_full_control_also_sells_at_the_first_stop_and_never_buys(tmp_path):
    m = Guided(tmp_path, full=True)
    m.hold()
    m.step(-STOP - 5)
    m.step(-STOP - 5)
    assert m.account.holding is None and m.desk.trades[0]["why"] == "stop"
    m.walk(60, 15, m.spot)
    assert len(m.account.orders) == 2


def test_a_turned_trend_only_sells_when_you_ask_for_it(tmp_path):
    m = Guided(tmp_path, full=True)
    m.hold()
    m.walk(26, 8, m.spot)
    assert call(m.desk.snapshot(m.now))[1]["trend"]["way"] == 1
    m.walk(34, -9, m.spot)
    status, guide = call(m.desk.snapshot(m.now))
    assert (status, guide["action"], guide["trend"]["way"]) == ("HOLD", "could", -1)
    assert m.account.holding
    m.guide.switch("early", True)
    assert call(m.desk.snapshot(m.now))[0] == "SELL"
    m.tick(m.time + 0.05, m.spot)
    m.tick(m.time + 0.05, m.spot)
    assert m.account.holding is None and m.desk.trades[0]["why"] == "trend"


def test_the_advice_to_leave_ends_when_the_trend_returns(tmp_path):
    m = Guided(tmp_path)
    m.hold()
    m.walk(25, 8, m.spot)
    m.walk(32, -9, m.spot)
    assert m.desk.position.advice == "trend"
    m.walk(40, 12, m.spot)
    assert m.desk.position.advice is None


def test_off_changes_nothing(tmp_path):
    m = Guided(tmp_path, on=False, full=True, early=True)
    entry = m.hold()["position"]["entry"]
    m.step(TARGET + 5)
    state = m.step(-1)
    assert state["sides"]["call"]["status"] == "HOLD" and state["position"]["guide"] is None
    assert state["position"]["stop"] == entry - STOP and m.account.holding
    m.guide.switch("on", True)
    assert call(m.step(-1))[0] == "SELL"


def test_auto_mode_leaves_suggestions_to_you(tmp_path):
    m = Guided(tmp_path, auto=True)
    m.hold()
    assert "only suggests" in m.text()
    m.step(TARGET + 5)
    m.step(-1)
    m.step(-1)
    assert m.account.holding
    m.guide.switch("full", True)
    assert "or when the after-buy guide says so" in m.text()
    m.step(-1)
    m.step(-1)
    assert m.account.holding is None


def test_zerodha_trades_are_left_alone(tmp_path):
    m = Guided(tmp_path, full=True, early=True)
    m.act(type="follow", value="zerodha")
    m.walk(20, 0, SPOT)
    m.act(type="buy", side="call", strike=63_300.0, price=825.0, lots=1)
    m.tick(m.time + 0.1, SPOT + 2 * TARGET + 60)
    held = m.desk.position
    assert m.desk.levels(held)[0] == 825 - STOP
    assert m.desk.snapshot(m.now)["position"]["guide"] is None


def test_the_switches_and_the_best_price_survive_a_restart(tmp_path):
    m = Guided(tmp_path)
    m.hold()
    m.step(TARGET + 5)
    m.guide.switch("full", True)
    m.step(-1)  # saves the day, because the advice changed
    held = m.desk._load(m.desk._path("paper")).position
    assert held.best == m.desk.position.best and held.advice == "protect"
    assert Guide(m.desk, m.paper, m.guide_file).choice == Choice(True, True, False)
    m.guide_file.write_text("broken")
    assert Guide(m.desk, m.paper, m.guide_file).choice == Choice()
    for wrong in (("on", "yes"), ("other", True), (None, True)):
        with pytest.raises(CollectorError):
            m.guide.switch(*wrong)


def test_buying_more_starts_the_count_again(tmp_path):
    m = Guided(tmp_path)
    m.hold()
    m.step(TARGET + 5)
    assert m.desk._protected("paper", m.desk.position)
    m.account.cash = 80_000
    m.order("buy")
    assert not m.desk._protected("paper", m.desk.position)


def test_every_minute_of_a_held_option_is_recorded(tmp_path):
    m = Guided(tmp_path, on=False)
    m.hold()
    m.walk(26, 8, m.spot)
    rows = m.rows("held")
    assert len(rows) >= 5 and rows[-1]["trend"] > 0
    assert rows[-1]["best"] >= rows[-1]["bid"] > rows[-1]["entry"]


def test_the_screen_shows_and_switches_the_guide(tmp_path):
    m = Guided(tmp_path)
    m.hold()
    screen = Screen(m.desk, m.paper, clock=lambda: m.now, auto=m.auto, guide=m.guide)
    state = json.loads(screen._state(SIGNALS))
    assert state["guide"]["on"] and not state["guide"]["full"]
    near, far = (state["position"]["guide"]["reach"][k]["price"] for k in ("usual", "good"))
    assert state["position"]["bid"] < near < far
    screen._act(SIGNALS, {"type": "guide", "name": "full", "value": True})
    assert m.guide.choice.full


def test_a_replay_keeps_the_switches_when_a_day_starts_again(tmp_path):
    made = player(tmp_path)
    assert made.guide.choice == Choice(on=True)
    made.guide.switch("full", True)
    made.act({"do": "restart"})
    assert made.guide.choice.full and made.desk.guide.full


def test_the_reach_grows_with_the_trend_and_time():
    near, far = reach(0, 25_000, 0.12, 30)
    assert 5 < near < far < 30
    assert reach(2, 25_000, 0.12, 30) > (near, far) > reach(0, 25_000, 0.12, 10)
    assert reach(0, 25_000, 0.12, 300) == (near, far)
    assert reach(0, 25_000, 0.12, 0.5) is None and reach(0, 25_000, float("nan"), 30) is None


def test_two_finished_minutes_against_you_are_a_turn():
    assert turned([-0.3, -0.25])
    for calm in ([-0.3], [-0.3, -0.2], [None, -1], [0.3, 0.3]):
        assert not turned(calm)
    assert (
        trend_words(None) == (0, "Not known yet") and trend_words(-1.5)[1] == "Strongly against you"
    )


def test_candle_patterns_mirror_for_puts():
    def minutes(*candles):
        rows = [np.linspace(first, last, 6) for first, last in candles]
        return np.array(
            [[a, max(a, b), min(a, b), b] for r in rows for a, b in zip(r, r[1:], strict=False)]
        )

    falling = minutes((100, 95), (95, 99), (100, 90))
    (sign,) = candle_signs(falling, 1)
    assert sign["way"] == -1 and "swallowed" in sign["text"]
    assert candle_signs(falling, -1)[0]["way"] == 1
    steady = candle_signs(minutes((100, 90), (90, 80), (80, 70)), 1)
    assert steady == [{"way": -1, "text": "Each candle made lower highs"}]
    assert "lower highs" in candle_signs(minutes((100, 90), (90, 80), (80, 70)), -1)[0]["text"]
    assert candle_signs(falling[:12], 1) == []
