"""Rules on trial: they trade by themselves, each in its own paper account."""

import json
from datetime import timedelta

import numpy as np
import pytest
from test_display import DAY, SPOT, START
from test_paper import Both
from test_replay import player, run

from display.record import trial_rules
from display.server import PAPER, SIGNALS, Screen
from display.trial import RULES, Rule, Setup, Trial, Trials, midday, midday_trend, steady
from paper.window import depth_on


class Bench(Both):
    """One rule whose signals the test decides: {minute: (direction, setup)}."""

    def __init__(self, folder, plan, day=DAY):
        super().__init__(folder, capital=20_000)
        self.plan, self.folder = plan, folder / "trials"
        self.trial = self.open()

    def open(self):
        rule = Rule("test", "Test", "", self.signals, (Setup(20), Setup(20, until_opposite=True)))
        return Trial(rule, self.nifty, self.folder, lambda c: depth_on(self.boards(), c))

    def signals(self, minutes):
        way, setup = np.zeros((2, len(minutes["close"])), int)
        for bar, (direction, number) in self.plan.items():
            way[bar], setup[bar] = direction, number
        return way, setup

    def tick(self, minutes, spot, spread=1.0):
        """Only Nifty 50 and the rule, because the signal screen would do most of the work."""
        self.time, now = minutes, START + timedelta(minutes=minutes)
        self.nifty.update(self.nifty_rows(), now)
        self.trial.update(now)

    def until(self, minute, nifty=None):
        self.nifty_spot = nifty or self.nifty_spot
        while self.time < minute - 1e-6:
            self.tick(round(self.time + 0.1, 1), SPOT)
        return self.trial.account

    @property
    def bought(self):
        return [int((f.time_ms / 1000 - START.timestamp()) // 60) for f in self.fills("buy")]

    def fills(self, action):
        return [f for f in self.trial.account.fills if f.action == action]


def test_it_buys_when_the_minute_ends(tmp_path):
    m = Bench(tmp_path, {10: (1, 0)})
    assert not m.until(10.9).orders
    held = m.until(11.3).holding
    assert (held.contract.index, held.contract.side, held.lots) == ("NIFTY", "call", 1)
    assert m.trial.snapshot(START + timedelta(minutes=11.3))["holding"]["side"] == "call"


def test_the_stop_sells_and_the_next_buy_waits_for_the_minute_after(tmp_path):
    m = Bench(tmp_path, dict.fromkeys(range(10, 20), (1, 0)))
    m.until(12.5)
    m.until(12.9, m.nifty_spot - 36)
    assert m.trial.account.holding  # 18 points down
    m.until(13.5, m.nifty_spot - 10)
    assert len(m.fills("sell")) == 1 and not m.trial.account.holding
    m.until(16)
    # Stopped in minute 12 or 13, so that minute's own signal is not used.
    sold = int((m.fills("sell")[0].time_ms / 1000 - START.timestamp()) // 60)
    assert m.bought == [11, sold + 2]


@pytest.mark.parametrize(("setup", "sold"), [(1, True), (0, False)])
def test_only_the_dip_setup_sells_on_the_opposite_signal(tmp_path, setup, sold):
    m = Bench(tmp_path, {10: (-1, setup), 14: (-1, 0), 15: (1, 0)})
    m.until(15.9)
    assert m.trial.account.holding.contract.side == "put"
    m.until(16.3)
    assert bool(m.fills("sell")) == sold


def test_what_is_held_is_sold_at_3_29(tmp_path):
    m = Bench(tmp_path, {10: (1, 0), 371: (1, 0)})
    m.until(12)
    m.time = 373.0
    m.until(373.9)
    assert m.trial.account.holding
    m.until(376)
    assert not m.trial.account.holding and len(m.trial.account.fills) == 2


def test_it_buys_as_many_lots_as_the_money_can_pay_for(tmp_path):
    for money in (20_000, 45_000, 200_000):
        m = Bench(tmp_path / str(money), {10: (1, 0)})
        m.trial.account.opening = m.trial.account.cash = money
        fill = m.until(11.3).fills[0]
        one = fill.price * fill.contract.lot_size
        assert fill.lots == int(money * 0.98 // (one * 1.001))
        assert 0 <= m.trial.account.cash < one + money * 0.03


def test_a_ten_percent_loss_sells_everything_and_ends_the_day(tmp_path):
    m = Bench(tmp_path, {10: (1, 0), 14: (1, 0), 20: (1, 0)})
    m.trial.account.opening = m.trial.account.cash = 200_000
    paid = m.until(11.5).fills[0].price
    for _ in range(12):  # slowly down, about a point of premium at a time
        m.until(m.time + 0.1, m.nifty_spot - 3)
        if m.trial.snapshot(START + timedelta(minutes=m.time))["stopped"]:
            break
    m.until(m.time + 0.2)
    assert m.trial.account.fills[1].price > paid - 20  # before the rule's own stop
    assert 0.87 < m.trial.account.cash / 200_000 < 0.905
    m.until(15.5, m.nifty_spot + 60)
    m.trial = m.open()  # a restart does not start it again
    m.until(21.5)
    assert len(m.bought) == 1


def test_a_smaller_loss_does_not_end_the_day_and_gains_have_no_cap(tmp_path):
    m = Bench(tmp_path, {10: (1, 1), 14: (-1, 0), 16: (1, 0)})
    m.until(11.5)
    m.until(14.5, m.nifty_spot + 200)  # held far beyond any target
    assert m.trial.account.holding
    m.until(15.5)
    assert m.trial.account.cash > 20_000 * 1.2
    m.until(17.5)
    assert len(m.bought) == 2


def test_an_empty_account_says_what_it_needs(tmp_path):
    m = Bench(tmp_path, {10: (1, 0), 11: (1, 0)})
    m.trial.account.opening = m.trial.account.cash = 5_000
    m.until(11.3)
    assert not m.trial.account.orders
    assert "needs" in m.trial.snapshot(START + timedelta(minutes=11.3))["problem"]


def test_a_restart_keeps_the_trade_and_how_to_sell_it(tmp_path):
    m = Bench(tmp_path, {10: (1, 1), 15: (-1, 0)})
    m.until(13)
    m.trial = m.open()
    assert m.trial.account.holding
    m.until(16.3)
    assert len(m.fills("sell")) == 1


def test_the_money_is_carried_to_the_next_day(tmp_path):
    folder = tmp_path / "trials" / "test"
    folder.mkdir(parents=True)
    empty = {"holding": None, "last_bid": None, "orders": [], "fills": []}
    for day, cash in (("2026-12-23", 21_500.0), ("2026-12-24", 19_200.0)):
        opening = 20_000.0 if cash > 21_000 else 21_500.0
        text = json.dumps({"opening": opening, "cash": cash} | empty)
        (folder / f"{day}.json").write_text(text)
    m = Bench(tmp_path, {})
    m.until(1)
    assert m.trial.account.cash == m.trial.account.opening == 19_200
    state = m.trial.snapshot(START + timedelta(minutes=1))
    assert (state["days"], state["total"], state["today"]) == (3, -800, 0)
    assert (state["balance"], state["stopped"]) == (19_200, False)


def test_the_numbers_of_the_rules_have_not_changed():
    """New days are only a fair test while these stay as they were on 30 December 2026."""
    assert [(rule.id, rule.setups) for rule in RULES] == [
        ("steady-1", (Setup(20), Setup(20, until_opposite=True))),
        ("midday-1", (Setup(12),)),
        ("midday-trend-1", (Setup(8),)),
    ]
    random = np.random.default_rng(7)
    way, setup, noon = [], [], []
    for _ in range(40):
        close = 25_000 + np.cumsum(random.normal(0, 9, 375))
        minutes = {"close": close, "vol": np.full(375, 0.13)}
        for found, values in zip((way, setup), steady(minutes), strict=True):
            found.append(values)
        noon.append(midday(minutes)[0])
    way, setup, noon = np.array(way), np.array(setup), np.array(noon)
    counts = [int(((way == w) & (setup == s)).sum()) for w in (1, -1) for s in (0, 1)]
    assert (counts, int((noon == 1).sum()), int((noon == -1).sum())) == COUNTS
    assert not way[:, :30].any() and not noon[:, :135].any() and not noon[:, 286:].any()


COUNTS = ([301, 359, 502, 432], 42, 94)


def test_the_midday_trend_needs_two_strong_minutes_at_midday():
    def ways(trend):
        minutes = dict.fromkeys(("move_5m", "move_15m", "from_day_average"), trend / 1.3)
        return midday_trend(minutes)[0]

    # 65% is a trend of 1.863: (log(65/35) - log(40/60)) / 0.55
    weak, strong = np.full(375, 1.85), np.full(375, 1.88)
    assert not ways(weak).any()
    assert np.flatnonzero(ways(strong)).tolist() == list(range(135, 286))
    assert (ways(-strong) == -ways(strong)).all()
    once = np.where(np.isin(np.arange(375), [150, 200, 201]), 1.88, 0)
    assert np.flatnonzero(ways(once)).tolist() == [201]
    assert not ways(np.full(375, np.nan)).any()


def test_only_the_paper_window_shows_them(tmp_path):
    m = Bench(tmp_path, {})
    m.until(1)
    trials = Trials(m.boards(), m.folder, lambda c: None)
    screen = Screen(m.desk, m.paper, clock=lambda: START + timedelta(minutes=1), trials=trials)
    screen._update()
    shown = json.loads(screen._state(PAPER))["trials"]
    assert [row["name"] for row in shown] == [rule.name for rule in RULES]
    assert "trials" not in json.loads(screen._state(SIGNALS))


def test_the_switch_and_the_replay(tmp_path):
    assert trial_rules(tmp_path) is False
    assert player(tmp_path).trials.all == []
    (tmp_path / "config.toml").write_text("[display]\ntrial_rules_in_paper = true\n")
    made = player(tmp_path)
    run(made, 90 * 60, 30)
    folders = {file.parent.name for file in (tmp_path / "trades").rglob("trials/*/2026-12-28.json")}
    assert folders <= {rule.id for rule in RULES} and len(made.trials.all) == 3
    assert not made.window.account.orders
