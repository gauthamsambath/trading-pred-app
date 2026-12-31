"""Auto mode: paper trades that follow the signals by themselves."""

import json
from datetime import timedelta

import pytest
from test_display import DAY, SPOT, START
from test_paper import Both
from test_replay import player, run

from collector.config import CollectorError
from display.auto import Auto
from display.record import let_winners_run
from display.server import PAPER, SIGNALS, Screen
from engine.journal import read_trades
from paper.account import Account
from replay.player import ReplayScreen


class Hands(Both):
    """The two windows with auto mode, updated in the same order as the running app."""

    def __init__(self, folder, on=True, **options):
        super().__init__(folder, **options)
        self.switch_file = folder / "paper" / "auto.json"
        self.auto = Auto(self.desk, self.paper, self.switch_file)
        if on:
            self.auto.switch(True)

    @property
    def now(self):
        return START + timedelta(minutes=self.time)

    def tick(self, minutes, spot, spread=1.0):
        state = super().tick(minutes, spot, spread)
        if hasattr(self, "auto"):
            self.auto.update(self.now)
        return state

    def text(self):
        return self.auto.snapshot(self.now)["text"]

    def bought(self):
        self.walk(10, 0, SPOT)
        while not self.account.holding:
            assert self.time < 30
            self.walk(self.time + 0.5, 15, self.spot)
        return self


def test_it_buys_on_buy_and_sells_on_sell(tmp_path):
    m = Hands(tmp_path)
    m.walk(10, 0, SPOT)
    assert not m.account.orders and "Watching Bank Nifty" in m.text()
    m.bought()
    assert m.account.orders[0].auto and m.account.fills[0].auto
    assert m.account.holding.contract.side == "call" and m.account.holding.lots == 1
    assert "sells by itself" in m.text()
    held = len(m.account.orders)
    m.tick(m.time + 0.1, m.spot)
    assert len(m.account.orders) == held  # HOLD means do nothing
    m.tick(m.time + 0.1, m.spot - 200)
    m.tick(m.time + 0.05, m.spot - 200)
    assert m.account.holding is None
    (trade,) = m.desk.trades
    assert trade["why"] == "stop"
    assert trade["rupees"] == pytest.approx(m.account.cash - 50_000)
    # The evening training reads it like any other paper trade.
    m.file.with_name(f"{m.file.stem}-paper.json").rename(tmp_path / f"{DAY}-paper.json")
    assert len(read_trades(tmp_path, "BANKNIFTY")) == 1


def test_off_means_no_orders(tmp_path):
    m = Hands(tmp_path, on=False)
    m.walk(10, 0, SPOT)
    assert m.walk(24, 15, SPOT)["sides"]["call"]["status"] == "BUY"
    assert not m.account.orders and m.text().startswith("Off.")
    m.auto.switch(True)
    m.tick(m.time + 0.05, m.spot)
    m.auto.switch(False)
    m.tick(m.time + 0.05, m.spot)
    assert m.account.holding
    m.tick(m.time + 0.1, m.spot - 200)
    m.tick(m.time + 0.1, m.spot - 200)
    assert m.account.holding and m.desk.position.sell == "stop"


def test_it_only_trades_the_index_on_screen(tmp_path):
    m = Hands(tmp_path)
    m.act(type="index", value="NIFTY")
    m.walk(10, 0, SPOT)
    m.walk(24, 15, SPOT)
    assert any(m.desk.live["BANKNIFTY"].buy.values()) and not m.account.orders
    m.act(type="index", value="BANKNIFTY")
    m.tick(m.time + 0.05, m.spot)
    assert m.account.orders[0].contract.index == "BANKNIFTY"


def test_the_loss_limit_stops_it(tmp_path):
    m = Hands(tmp_path)
    m.bought()
    m.tick(m.time + 0.1, m.spot - 400)
    m.tick(m.time + 0.05, m.spot - 400)
    assert m.desk.trades[0]["rupees"] < -0.1 * 50_000
    assert m.desk.snapshot(m.now)["day"]["line"] is None
    m.walk(60, 15, m.spot - 400)
    assert len(m.account.orders) == 2 and "loss limit" in m.text()


def test_it_sells_what_you_bought_and_replaces_your_waiting_limit_order(tmp_path):
    m = Hands(tmp_path)
    m.walk(2, 0, SPOT)
    m.order("buy")
    assert not m.account.orders[0].auto and m.account.holding
    option = {"side": "call", "strike": 63_300.0, "lots": 1}
    m.paper.act({"type": "sell", "limit": 2_000} | option, m.now)
    m.tick(m.time + 0.1, SPOT - 200)
    m.tick(m.time + 0.05, SPOT - 200)
    assert [o.state for o in m.account.orders] == ["filled", "cancelled", "filled"]
    assert "auto mode" in m.account.orders[1].note
    assert m.account.holding is None


def test_it_does_not_repeat_a_failed_buy_all_the_time(tmp_path):
    m = Hands(tmp_path)
    m.walk(10, 0, SPOT)
    m.account.cash = 100  # the screen thinks there is more
    m.walk(24, 15, SPOT)
    m.auto._tried = -1
    m.tick(m.time + 0.01, m.spot)
    assert not m.account.orders and "not placed" in m.text()
    m.account.cash = 50_000
    m.tick(m.time + 0.01, m.spot)
    assert not m.account.orders
    m.tick(m.time + 1, m.spot + 15)
    assert m.account.orders


def test_following_zerodha_pauses_buying_but_not_selling(tmp_path):
    m = Hands(tmp_path, mock=False)
    m.walk(16, 0, SPOT)
    m.act(type="follow", value="zerodha")
    m.walk(30, 15, SPOT)
    assert not m.account.orders and "Zerodha" in m.text()
    m.auto.switch(True)  # switching on brings the screen back to Paper
    assert m.desk.following == "paper"
    m.walk(34, 15, m.spot)
    m.tick(m.time + 0.05, m.spot)
    assert m.account.holding
    m.act(type="follow", value="zerodha")
    m.tick(m.time + 0.1, m.spot - 200)
    m.tick(m.time + 0.05, m.spot - 200)
    assert m.account.holding is None
    assert m.desk.books["zerodha"].trades == [] and m.desk.books["zerodha"].position is None


def test_the_switch_and_its_marks_survive_a_restart(tmp_path):
    m = Hands(tmp_path)
    m.bought()
    again = Auto(m.desk, m.paper, m.switch_file)
    assert again.on
    account = Account(tmp_path / "paper", DAY, 50_000, lambda c: None)
    assert account.orders[0].auto and account.fills[0].auto
    again.switch(False)
    assert not Auto(m.desk, m.paper, m.switch_file).on
    m.switch_file.write_text("broken")
    assert not Auto(m.desk, m.paper, m.switch_file).on
    with pytest.raises(CollectorError):
        again.switch("yes")


def test_both_windows_have_the_same_switch(tmp_path):
    m = Hands(tmp_path, on=False)
    m.walk(2, 0, SPOT)
    screen = Screen(m.desk, m.paper, clock=lambda: m.now, auto=m.auto)
    screen._act(PAPER, {"type": "auto", "value": True})
    for path in (SIGNALS, PAPER):
        assert json.loads(screen._state(path))["auto"]["on"] is True
    screen._act(SIGNALS, {"type": "auto", "value": False})
    assert not m.auto.on


def test_the_signal_screen_sells_the_paper_option_itself(tmp_path):
    m = Hands(tmp_path, on=False)
    m.walk(2, 0, SPOT)
    screen = Screen(m.desk, m.paper, clock=lambda: m.now, auto=m.auto)
    with pytest.raises(CollectorError, match="nothing left to sell"):
        screen._act(SIGNALS, {"type": "sell_paper"})
    m.order("buy")
    assert m.desk.position and json.loads(screen._state(SIGNALS))["selling"] is False
    # A limit order of yours that is waiting makes way.
    option = {"side": "call", "strike": 63_300.0, "lots": 1}
    m.paper.act({"type": "sell", "limit": 2_000} | option, m.now)
    screen._act(SIGNALS, {"type": "sell_paper"})
    assert json.loads(screen._state(SIGNALS))["selling"] is True
    screen._act(SIGNALS, {"type": "sell_paper"})  # a second press changes nothing
    m.tick(m.time + 0.05, SPOT)
    assert [o.state for o in m.account.orders] == ["filled", "cancelled", "filled"]
    assert "by you" in m.account.orders[1].note and not m.account.orders[2].auto
    assert m.account.holding is None and m.desk.position is None and len(m.desk.trades) == 1


def test_a_replay_sells_from_the_signal_screen(tmp_path):
    made = player(tmp_path)
    screen = ReplayScreen(made)
    assert json.loads(screen._state(SIGNALS))["selling"] is False
    with pytest.raises(CollectorError, match="nothing left to sell"):
        screen._act(SIGNALS, {"type": "sell_paper"})


def test_a_replay_trades_by_itself(tmp_path, monkeypatch):
    # The invented day has no trend to follow, so the call side is made to look good.
    monkeypatch.setattr("display.practice.chance", lambda trend, base=0: 0.9 if trend > 0 else 0.1)
    made = player(tmp_path)
    made.auto.switch(True)
    run(made, 60 * 60, 30)
    fills = made.window.account.fills
    assert fills and all(fill.auto for fill in fills)
    assert [fill.action for fill in fills[:2]] == ["buy", "sell"]
    made.act({"do": "restart"})
    assert made.auto.on and not made.window.account.orders


def test_a_winner_can_run_past_the_target_until_the_stop_or_the_close(tmp_path):
    m = Hands(tmp_path)
    m.desk._ride = True
    m.bought()
    held = m.desk.position
    state = m.walk(m.time + 12, 15, m.spot)  # far above the target of 45 points
    assert state["position"]["bid"] > held.entry + 45
    assert state["position"]["target"] is None
    assert state["sides"]["call"]["status"] == "HOLD"
    assert "Letting it run" in state["sides"]["call"]["why"]
    m.tick(387, m.spot)
    m.tick(387.05, m.spot)
    assert m.account.holding is None and m.desk.trades[0]["why"] == "time"


def test_a_running_trade_still_has_its_stop(tmp_path):
    m = Hands(tmp_path)
    m.desk._ride = True
    m.bought()
    m.tick(m.time + 0.1, m.spot - 200)
    m.tick(m.time + 0.05, m.spot - 200)
    assert m.account.holding is None and m.desk.trades[0]["why"] == "stop"


def test_zerodha_trades_keep_their_target(tmp_path):
    m = Hands(tmp_path)
    m.desk._ride = True
    held = m.bought().desk.position
    assert m.desk.levels(held, "zerodha")[1] == held.entry + 45


def test_letting_winners_run_is_a_switch_in_the_settings(tmp_path):
    assert not let_winners_run(tmp_path)
    (tmp_path / "config.toml").write_text("[display]\nlet_winners_run_in_paper = true\n")
    assert let_winners_run(tmp_path)
    (tmp_path / "config.toml").write_text('[display]\nlet_winners_run_in_paper = "yes"\n')
    with pytest.raises(CollectorError, match="true or false"):
        let_winners_run(tmp_path)


def test_the_paper_window_knows_what_the_screen_says_to_buy(tmp_path):
    m = Hands(tmp_path, on=False)
    m.walk(10, 0, SPOT)
    screen = Screen(m.desk, m.paper, clock=lambda: m.now, auto=m.auto)

    def signal():
        return json.loads(screen._state(PAPER))["signal"]

    assert signal() == {"buy": None}
    call = m.walk(24, 15, SPOT)["sides"]["call"]
    assert call["status"] == "BUY"
    assert signal()["buy"] == {"index": "BANKNIFTY", "side": "call", "strike": call["strike"]}
    m.order("buy", side="put", strike=63_600.0)  # you may still buy something else
    assert m.account.holding.contract.side == "put" and signal() is None
    m.order("sell", side="put", strike=63_600.0)
    m.desk.follow_app("zerodha")
    assert signal() is None
