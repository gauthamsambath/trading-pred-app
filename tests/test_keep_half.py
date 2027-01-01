"""Keep Half: a stop that risks half of today's profit, or 2% of the money while there is none."""

import json

import pytest
from test_auto import Hands
from test_display import SPOT
from test_guide import STOP, Guided
from test_models import hand_buy, replay
from test_replay import run

from collector.config import CollectorError
from display.models import HALF, POINTS, Models
from display.record import Exits
from display.server import PAPER, SIGNALS, Screen, Unsure
from replay.player import ReplayScreen

STRIKE = 63_300.0


def finished(rupees, bought_ms=0, **more):
    return {
        "index": "BANKNIFTY", "side": "put", "strike": STRIKE, "lots": 1, "entry": 800.0,
        "exit": 800.0, "bought_ms": bought_ms, "sold_ms": bought_ms, "bars": [0, 1],
        "rupees": rupees, "why": None, "best": None, "buyer": "you", "seller": "you",
    } | more  # fmt: skip


def made(desk, *rupees):
    """Finished trades of today with these results."""
    desk.books["paper"].trades[:] = [finished(r, n) for n, r in enumerate(rupees)]


def keeping(folder, cls=Guided, **options):
    m = cls(folder, **options)
    m.desk.choose_model("stop", HALF)
    return m


@pytest.mark.parametrize(
    ("before", "most"),
    [
        ((), 1_000),  # 2% of 50,000
        ((300,), 150),  # Gautham's own example, trade by trade
        ((300, 150), 225),
        ((300, 150, -225), 112.5),
        ((-1_000,), 980),  # no profit, so 2% of what is left
        ((0.3,), 1_000),
    ],
)
def test_the_next_trade_may_lose_half_of_the_profit(tmp_path, before, most):
    m = keeping(tmp_path)
    made(m.desk, *before)
    assert m.desk._may_lose()[0] == pytest.approx(most, abs=0.01)


@pytest.mark.parametrize("before", [(), (4_000,)])
def test_selling_at_the_stop_loses_that_much_after_charges(tmp_path, before):
    m = keeping(tmp_path)
    made(m.desk, *before)
    state = m.hold()["position"]
    held = m.desk.position
    most = sum(before) / 2 or 1_000
    assert m.desk._rupees(held, state["stop"]) == pytest.approx(-most, abs=0.01)
    assert state["target"] is None
    (said,) = m.desk.model_choices(m.now)["stop"]["says"]
    assert said["name"] == "This trade" and f"₹{most:,.0f}" in said["text"]


def test_it_sells_at_once_and_keeps_half(tmp_path):
    m = keeping(tmp_path)  # there is no stop in points for this index, so it was sold by hand
    made(m.desk, 4_000)
    m.hold()
    m.step(-20)
    assert m.account.holding
    m.step(-80)
    m.step(-80)
    assert m.account.holding is None
    assert m.desk.trades[-1]["why"] == "stop" and m.desk.trades[-1]["rupees"] < -1_900


def test_a_sale_of_a_part_counts_towards_the_same_trade(tmp_path):
    m = keeping(tmp_path)
    made(m.desk, 4_000)
    m.hold()
    held = m.desk.position
    first = m.desk.levels(held)[0]
    m.desk.trades.append(finished(-500.0, held.bought_ms))
    assert m.desk._may_lose(held) == (2_000, 4_000)
    assert m.desk.levels(held)[0] == pytest.approx(first + 500 / 30, abs=0.1)


def test_it_replaces_the_points_and_the_change_counts_for_the_open_trade(tmp_path):
    m = Guided(tmp_path)
    m.desk._exits = {"BANKNIFTY": Exits(6, 18)}
    state = m.hold()["position"]
    assert (state["stop"], state["target"]) == (state["entry"] - 6, state["entry"] + 18)
    m.desk.choose_model("stop", HALF)
    assert m.desk.levels(m.desk.position)[1] is None
    m.step(-8)
    m.step(-8)
    assert m.account.holding
    m.desk.choose_model("stop", POINTS)
    m.step(-8)
    m.step(-8)
    assert m.account.holding is None


def test_auto_mode_waits_when_half_is_less_than_the_charges(tmp_path):
    m = keeping(tmp_path, Hands)
    made(m.desk, 120)
    m.walk(10, 0, SPOT)
    m.walk(24, 15, SPOT)
    assert m.desk.snapshot(m.now)["sides"]["call"]["status"] == "BUY"
    assert not m.account.orders and "does not cover the charges" in m.text()
    (said,) = m.desk.model_choices(m.now)["stop"]["says"]
    assert said["name"] == "Next trade" and "sold at once" in said["text"]
    m.order("buy")  # by hand it is still allowed
    assert m.account.orders
    m.tick(m.time + 0.1, m.spot)
    m.tick(m.time + 0.1, m.spot)
    assert m.account.holding is None and m.desk.trades[-1]["why"] == "stop"


def test_a_buy_by_hand_is_held_back_until_it_is_sure(tmp_path):
    m = keeping(tmp_path, Hands)
    screen = Screen(m.desk, m.paper, clock=lambda: m.now)
    m.walk(10, 0, SPOT)
    buy = {"type": "buy", "side": "call", "strike": STRIKE, "lots": 1, "limit": None}
    made(m.desk, 120)
    with pytest.raises(Unsure, match="Half of today’s ₹120 profit does not cover"):
        screen._act(PAPER, buy)
    assert not m.account.orders
    screen._act(PAPER, buy | {"sure": True})
    assert len(m.account.orders) == 1


@pytest.mark.parametrize(("profit", "stop"), [(4_000, HALF), (120, POINTS)])
def test_there_is_no_warning_with_room_or_with_the_other_stop(tmp_path, profit, stop):
    m = keeping(tmp_path, Hands)
    m.desk.choose_model("stop", stop)
    screen = Screen(m.desk, m.paper, clock=lambda: m.now)
    m.walk(10, 0, SPOT)
    made(m.desk, profit)
    buy = {"type": "buy", "side": "call", "strike": STRIKE, "lots": 1, "limit": None}
    screen._act(PAPER, buy)
    assert len(m.account.orders) == 1


def test_a_replay_warns_too(tmp_path):
    player = replay(tmp_path, by_hand=True)
    screen = ReplayScreen(player)
    screen._act(PAPER, {"type": "model", "kind": "stop", "value": HALF})
    run(player, 12 * 60, 30)
    made(player.desk, 20)
    state = json.loads(screen._state(PAPER))
    row = next(row for row in state["chain"] if row["middle"])
    buy = {"type": "buy", "side": "put", "strike": row["strike"], "lots": 1, "limit": None}
    with pytest.raises(Unsure):
        screen._act(PAPER, buy)
    assert not player.window.account.orders
    made(player.desk)  # the notebook looks up the fills of finished trades
    screen._act(PAPER, buy | {"sure": True})
    assert len(player.window.account.orders) == 1


def test_auto_mode_buys_when_there_is_room(tmp_path):
    m = keeping(tmp_path, Hands)
    made(m.desk, 4_000)
    assert m.bought().account.holding


def test_zerodha_trades_keep_their_own_stop(tmp_path):
    m = keeping(tmp_path)
    m.act(type="follow", value="zerodha")
    m.walk(20, 0, SPOT)
    m.act(type="buy", side="call", strike=STRIKE, price=825.0, lots=1)
    stop, target = m.desk.levels(m.desk.position)
    assert stop == 825 - STOP and target is not None


def test_the_choice_is_kept_and_an_older_file_still_works(tmp_path):
    file = tmp_path / "models.json"
    file.write_text(json.dumps({"buy": "mixed", "sell": "mixed"}))
    models = Models(file=file)
    assert models.chosen == {"buy": "mixed", "sell": "mixed", "stop": POINTS}
    models.choose("stop", HALF)
    assert Models(file=file).chosen["stop"] == HALF
    with pytest.raises(CollectorError):
        models.choose("stop", "mixed")


def test_it_works_for_trades_by_hand_in_a_replay(tmp_path):
    made = replay(tmp_path, by_hand=True)
    screen = ReplayScreen(made)
    for path in (SIGNALS, PAPER):
        assert json.loads(screen._state(path))["models"]["stop"]["chosen"] == POINTS
    screen._act(PAPER, {"type": "model", "kind": "stop", "value": HALF})
    made.start(made.past)  # the choice stays when a day is opened again
    assert made.desk.models.chosen["stop"] == HALF and not made.auto.on
    run(made, 12 * 60, 30)
    hand_buy(made)
    held = made.desk.position
    stop, target = made.desk.levels(held)
    assert target is None
    assert made.desk._rupees(held, stop) == pytest.approx(-400, abs=0.01)
    held.entry += 50  # far below the stop
    made.move(10)
    assert made.window.account.holding is None
    assert made.desk.trades[-1]["why"] == "stop" and made.desk.trades[-1]["buyer"] == "you"


def test_a_stop_inside_five_seconds_is_not_missed_in_a_replay(tmp_path):
    made = replay(tmp_path, by_hand=True)
    run(made, 12 * 60, 30)
    hand_buy(made)
    made.desk.choose_model("stop", HALF)
    board, seen = made.boards[0], []
    real = board.update

    def update(rows, now):
        seen.append(now.second % 5)
        real(rows, now)

    board.update = update
    made.move(10)
    assert {1, 2, 3, 4, 0} <= {*seen}
    made.desk.position.entry += 50  # far below the stop
    began = made._second
    made.move(5)
    trade = made.desk.trades[-1]
    sold = trade["sold_ms"] / 1000 - made.past.session.start.timestamp()
    assert sold - began <= 3  # seen after one second, and the order takes two
    assert trade["stop_rule"] == HALF and trade["stop_price"] > 0
