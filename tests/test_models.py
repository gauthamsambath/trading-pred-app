"""Choosing the model that buys and the one that sells, and mixing them."""

import dataclasses
import json

import numpy as np
import pytest
from test_auto import Hands
from test_display import SPOT
from test_pair import line, pair
from test_replay import DAY, run, shelf

from collector.config import CollectorError
from display.desk import _percent
from display.models import MIXED, POINTS, STRICT, TREND, Models
from display.pair import load_brains
from display.record import Exits
from display.server import PAPER, SIGNALS
from engine.features import NAMES
from engine.pair import PATH_NAMES, Pair
from replay.player import Player, ReplayScreen

EAGER = line(NAMES, is_call=3.0)  # always wants the call
NEVER = line(NAMES, shift=-9.0)
STAYS = line((*NAMES, *PATH_NAMES), shift=0.5)
LEAVES = line((*NAMES, *PATH_NAMES), shift=-3.0)  # wants to sell once it may speak


MADE = "2026-12-31T15:42+05:30"
WHEN = "31 Dec 2026 3:42 pm"


def saved(folder, buy, leave, file="pair.json", made=MADE):
    path = folder / "data" / "engine" / "NIFTY" / file
    dataclasses.replace(pair(buy, leave), made=made).save(path)
    return path


def replay(folder, buy=EAGER, leave=STAYS, models=(), **more) -> Player:
    saved(folder, buy, leave)
    made = Player(folder, folder / "trades", shelf(folder), models=models, **more)
    made.start(made.shelf.load(DAY))
    return made


def hand_buy(made):
    order = {"type": "buy", "side": "call", "strike": 25_300.0, "lots": 1, "limit": None}
    made.window.act(order, made.now)
    made.move(5)
    assert made.window.account.holding


def orders(made):
    return [(o.action, o.by) for o in made.window.account.orders]


def test_both_lists_start_on_the_simple_trend_and_offer_the_trained_models(tmp_path):
    made = replay(tmp_path)
    choices = made.desk.model_choices(made.now)
    assert [o["id"] for o in choices["buy"]["options"]] == [
        TREND, "steady-1", "midday-1", "midday-trend-1", "buy-a", MIXED, STRICT,
    ]  # fmt: skip
    assert [o["id"] for o in choices["sell"]["options"]] == [
        TREND, "sell-rules-1", "sell-a", MIXED,
    ]  # fmt: skip
    assert choices["buy"]["chosen"] == choices["sell"]["chosen"] == TREND
    with pytest.raises(CollectorError):
        made.desk.choose_model("buy", "sell-a")
    with pytest.raises(CollectorError):
        made.desk.choose_model("other", TREND)


def test_trained_models_are_called_by_when_they_were_trained(tmp_path):
    saved(tmp_path, NEVER, STAYS, "pair-b.json", made="2027-01-04T09:05+05:30")
    made = replay(tmp_path)
    names = [o["name"] for o in made.desk.models.options("sell")]
    assert {f"model-after-buy {WHEN}", "model-after-buy 4 Jan 2027 9:05 am"} <= {*names}


def test_a_pair_from_before_times_were_kept_shows_its_letter(tmp_path):
    made = replay(tmp_path)
    path = saved(tmp_path, NEVER, STAYS)
    state = json.loads(path.read_text(encoding="utf-8"))
    del state["made"]
    path.write_text(json.dumps(state), encoding="utf-8")
    brains = load_brains(tmp_path, made.desk.live["NIFTY"].board)
    assert "model-recommend-a" in [o["name"] for o in Models(brains).options("buy")]


def test_saving_a_new_pair_writes_down_the_time(tmp_path):
    path = saved(tmp_path, NEVER, STAYS, made="")
    assert Pair.load(path).stamp


@pytest.mark.parametrize("mix", [MIXED, STRICT])
def test_a_second_pair_is_not_asked_in_mixed(tmp_path, mix):
    saved(tmp_path, NEVER, STAYS, "pair-b.json", made="2027-01-04T09:05+05:30")
    models = replay(tmp_path).desk.models
    models.choose("buy", mix)
    models.choose("sell", MIXED)
    asked = [m.id for kind in ("buy", "sell") for m in models.active(kind, "NIFTY")]
    assert "buy-a" in asked and "sell-a" in asked
    assert not {"buy-b", "sell-b"} & set(asked)
    models.choose("buy", "buy-b")
    assert [m.id for m in models.active("buy", "NIFTY")] == ["buy-b"]


def test_only_the_chosen_models_trade_the_account_on_screen(tmp_path):
    made = replay(tmp_path)
    made.auto.switch(True)
    made.desk.choose_model("buy", "midday-1")
    run(made, 30 * 60, 30)
    assert not made.window.account.orders  # the trained model wants to buy, but is not chosen
    made.desk.choose_model("buy", "buy-a")
    run(made, 33 * 60, 5)
    assert orders(made)[0] == ("buy", f"auto mode, model-recommend {WHEN}")
    state = made.desk.snapshot(made.now)
    assert state["sides"]["call"]["confidence"] is None and state["position"]["buyer"]


def test_the_trained_model_decides_the_sale_of_what_you_bought(tmp_path):
    made = replay(tmp_path, NEVER, LEAVES)
    made.desk.choose_model("sell", "sell-a")
    run(made, 1200, 30)
    hand_buy(made)
    held = made.desk.snapshot(made.now)["position"]
    assert held["target"] is None and held["guide"]["protects_at"] is None
    run(made, made._second + 150, 5)
    state = made.desk.snapshot(made.now)
    assert state["sides"]["call"]["status"] == "SELL"
    assert f"model-after-buy {WHEN} says" in state["sides"]["call"]["why"]
    assert made.window.account.holding  # auto mode is off and the guide only suggests
    made.auto.switch(True)
    made.move(10)
    assert orders(made)[-1] == ("sell", f"auto mode, model-after-buy {WHEN}")
    trade = made.desk.trades[0]
    assert (trade["buyer"], trade["seller"]) == ("you", f"model-after-buy {WHEN}")


def test_the_simple_choice_ignores_the_trained_sell_model_and_mixed_does_not(tmp_path):
    made = replay(tmp_path, NEVER, LEAVES)
    made.auto.switch(True)
    made.desk.choose_model("buy", "midday-1")
    run(made, 1200, 30)
    hand_buy(made)
    run(made, made._second + 150, 5)
    assert made.window.account.holding or made.desk.trades[0]["seller"] != f"model-after-buy {WHEN}"
    made = replay(tmp_path / "mixed", NEVER, LEAVES)
    made.auto.switch(True)
    made.desk.choose_model("buy", "midday-1")
    made.desk.choose_model("sell", MIXED)
    run(made, 1200, 30)
    hand_buy(made)
    run(made, made._second + 150, 5)
    made.move(10)
    assert made.desk.trades[0]["seller"] == f"model-after-buy {WHEN}"


def test_mixed_buys_when_the_average_reaches_the_line_and_beats_the_other_side(
    tmp_path, monkeypatch
):
    made = replay(tmp_path)
    made.desk.choose_model("buy", MIXED)
    ways = {"steady-1": 0, "midday-1": 0, "midday-trend-1": 0, "buy-a": 0}
    for model in made.desk.models.active("buy", "NIFTY"):
        monkeypatch.setattr(model, "way", lambda *_, name=model.id: ways[name])
    monkeypatch.setattr("display.practice.chance", lambda trend, base=0: 0.1)
    live = made.desk.live["NIFTY"]
    ways["midday-1"] = -1
    run(made, 20 * 60, 30)
    state = made.desk.snapshot(made.now)
    # The trend's 10%, 100 for the one that says yes and 0 for the others.
    assert state["sides"]["call"]["confidence"] == pytest.approx(0.1 / 5)
    assert state["sides"]["put"]["confidence"] == pytest.approx(1.1 / 5)
    assert state["day"]["line"] == pytest.approx(0.35) and state["day"]["follows"]
    assert not any(live.buy.values())  # one yes is not enough
    assert "is 22%. It needs 35%" in state["sides"]["put"]["why"]
    each = made.desk.model_choices(made.now)["buy"]["each"]
    assert [m["name"] for m in each if m["shares"]["put"] == 1] == ["Midday rule"]
    assert len(each) == 5 and each[0]["shares"] == {"call": 0.1, "put": 0.1}
    assert each[0]["past"] and not each[4]["past"]  # this trained model was never tested
    ways["steady-1"] = -1
    run(made, 21 * 60, 30)
    assert live.buy == {"call": False, "put": True}
    assert live.said["put"] == ["steady-1", "midday-1"]
    why = made.desk.snapshot(made.now)["sides"]["put"]["why"]
    assert why.endswith("say buy this put. The average is 42%, and it needs 35%.")
    ways |= {"midday-trend-1": 1, "buy-a": 1}
    run(made, 22 * 60, 30)
    assert not any(live.buy.values())  # as many want the call
    assert "other side" in made.desk.snapshot(made.now)["sides"]["put"]["why"]
    made.desk.choose_model("buy", TREND)
    state = made.desk.snapshot(made.now)
    assert state["day"]["asked"] == 0 and state["sides"]["put"]["confidence"] == 0.1
    assert "each" not in made.desk.model_choices(made.now)["buy"]


def test_mixed_needs_a_higher_average_after_a_loss_and_does_not_buy_back_at_once(
    tmp_path, monkeypatch
):
    made = replay(tmp_path)
    made.desk.choose_model("buy", MIXED)
    for model in made.desk.models.active("buy", "NIFTY"):
        monkeypatch.setattr(model, "way", lambda *_, on=model.id != "buy-a": int(on))
    monkeypatch.setattr("display.practice.chance", lambda trend, base=0: 0.1)
    live = made.desk.live["NIFTY"]
    run(made, 20 * 60, 30)
    assert live.buy["call"]
    hand_buy(made)
    assert not live.ways  # the yes was used, and does not count again after a sale
    made.desk.books["paper"].trades.append({"rupees": -0.05 * made.desk.capital, "why": "you"})
    assert made.desk._line(live) == pytest.approx(0.45)


def test_the_simple_sell_rules_protect_a_gain_of_20_points(tmp_path):
    made = replay(tmp_path, NEVER)
    made.desk.choose_model("sell", "sell-rules-1")
    run(made, 1200, 30)
    hand_buy(made)
    held, (rules,) = made.desk.position, made.desk.models.active("sell", "NIFTY")
    board, first = made.desk.live["NIFTY"].board, held.bar

    def after(*gains):
        path = board.path(0, held.strike)
        path[first : first + len(gains)] = [held.entry + gain for gain in gains]
        return rules.leaves(held, first + len(gains) - 1)

    assert not after(5, 19, 2)  # never 20 points up
    assert not after(5, 30, 21) and "Sells at 20.0 or less" in rules.holding_says(held, first + 2)
    assert after(5, 30, 19)
    assert not after(30) and "Just bought" in rules.holding_says(held, first - 1)


def test_every_choice_keeps_the_stop_and_the_close(tmp_path):
    made = replay(tmp_path, NEVER, STAYS)
    made.desk.choose_model("sell", "sell-a")
    run(made, 1200, 30)
    hand_buy(made)
    held = made.desk.position
    assert made.desk.levels(held) == (held.entry - 12, None)
    held.entry = 1.0  # so that no stop comes first
    made._second = 374 * 60 - 60  # straight to the end of the day
    run(made, 374 * 60 - 5, 5)
    assert made.desk.paper_seller == ""
    run(made, 374 * 60 + 5, 5)
    assert made.desk.position.sell == "time" and made.desk.paper_seller == "the end of the day"


def test_the_days_loss_limit_sells_what_is_held_and_ends_buying(tmp_path):
    m = Hands(tmp_path)
    m.bought()
    held = m.desk.position
    # Lost earlier today, so that this trade reaches 10% before its own stop.
    sold = {"rupees": -4_700.0, "why": None, "bars": [0, 1], "index": "BANKNIFTY", "side": "put"}
    sold |= {"strike": 63_300.0, "lots": 1, "entry": 800.0, "exit": 650.0, "best": None}
    m.desk.trades.append(sold | {"bought_ms": 0, "sold_ms": 0})
    m.tick(m.time + 0.1, m.spot - 25)
    assert held.sell == "loss" and m.desk.paper_seller == "the day’s loss limit"
    m.tick(m.time + 0.05, m.spot)
    assert m.account.holding is None and m.desk.trades[-1]["why"] == "loss"
    assert m.desk.permission(m.desk.live["BANKNIFTY"]) is None


def test_auto_mode_buys_all_the_lots_the_money_pays_for(tmp_path):
    m = Hands(tmp_path)
    m.account.reset(200_000, m.now)
    lots = m.bought().account.holding.lots
    cost = m.account.fills[0].price * 30
    assert lots == int(200_000 * 0.98 // cost) and lots > 1


def test_bank_nifty_says_that_a_nifty_model_does_not_know_it(tmp_path):
    made = replay(tmp_path)
    made.desk.act({"type": "index", "value": "BANKNIFTY"}, made.now)
    made.desk.choose_model("buy", "buy-a")
    run(made, 20 * 60, 30)
    assert "does not know" in made.desk.snapshot(made.now)["sides"]["call"]["why"]
    (line,) = made.desk.model_choices(made.now)["buy"]["says"]
    assert line["name"] == "Bank Nifty" and "nothing is bought" in line["text"]


def test_the_choice_stays_for_the_next_day_and_after_a_restart(tmp_path):
    made = replay(tmp_path)
    made.desk.choose_model("buy", MIXED)
    made.act({"do": "restart"})
    assert made.desk.models.chosen == {"buy": MIXED, "sell": TREND, "stop": POINTS}
    file = tmp_path / "models.json"
    Models(file=file).choose("buy", "midday-1")
    assert Models(file=file).chosen["buy"] == "midday-1"
    file.write_text(json.dumps({"buy": "buy-z", "sell": TREND}))
    assert Models(file=file).chosen["buy"] == TREND  # that model is no longer here


def test_both_windows_show_and_change_the_same_choice(tmp_path):
    made = replay(tmp_path)
    run(made, 20 * 60, 30)
    screen = ReplayScreen(made)
    # Both pages hide their link to the scanner, which shows today and is not in the replay.
    assert json.loads(screen._state(PAPER))["replay"]
    assert not screen._rules._opening()["can_scan"]
    screen._act(PAPER, {"type": "model", "kind": "buy", "value": "buy-a"})
    for path in (SIGNALS, PAPER):
        models = json.loads(screen._state(path))["models"]
        assert models["buy"]["chosen"] == "buy-a"
        assert "Call +3.00 points" in models["buy"]["says"][0]["text"]
    hand_buy(made)
    screen._act(SIGNALS, {"type": "model", "kind": "sell", "value": MIXED})
    run(made, made._second + 120, 5)
    says = json.loads(screen._state(SIGNALS))["models"]["sell"]["says"]
    assert "Holding on is worth +0.50" in says[1]["text"]


def test_watching_the_models_starts_with_them_chosen_and_auto_mode_on(tmp_path):
    with pytest.raises(CollectorError, match="pair.json"):
        made = Player(tmp_path, tmp_path / "trades", shelf(tmp_path), models=["trained"])
        made.start(made.shelf.load(DAY))
    (tmp_path / "config.toml").write_text("[display]\ntrial_rules_in_paper = true\n")
    made = replay(tmp_path, models=["trained"])
    assert made.speed == 75 and made.auto.on
    assert made.desk.models.chosen == {"buy": "buy-a", "sell": "sell-a", "stop": POINTS}
    run(made, 33 * 60, 10)
    assert orders(made)[0][0] == "buy"
    # The same models trade a trial account beside it, and must do the same there.
    trial = made.trials.all[0].account
    ours = [(f.action, f.contract, f.lots) for f in made.window.account.fills]
    theirs = [(f.action, f.contract, f.lots) for f in trial.fills]
    assert ours[:1] == theirs[:1] and np.isclose(
        made.window.account.fills[0].price, trial.fills[0].price
    )


def test_a_day_can_be_played_with_one_choice_after_another(tmp_path):
    made = replay(tmp_path, models=["mixed", "trained"])
    assert made.auto.on and made.desk.models.chosen == {"buy": MIXED, "sell": MIXED, "stop": POINTS}
    made.act({"do": "play"})
    made._second = made._length - 30
    run(made, made._length, 5)
    state = made.snapshot("NIFTY")
    assert state["over"] and state["next"] == "trained"
    assert [r["buy"] for r in state["rounds"]] == ["the average of all models"]
    made.act({"do": "next"})
    assert made.playing and made._second == 0 and not made.window.account.orders
    assert made.desk.models.chosen == {"buy": "buy-a", "sell": "sell-a", "stop": POINTS}
    state = made.snapshot("NIFTY")
    assert state["next"] is None and len(state["rounds"]) == 1
    with pytest.raises(CollectorError):
        made.act({"do": "next"})


def test_zerodha_keeps_the_simple_trend(tmp_path):
    m = Hands(tmp_path, on=False)
    m.desk.choose_model("buy", "midday-1")
    m.act(type="follow", value="zerodha")
    m.walk(20, 0, SPOT)
    assert m.desk.snapshot(m.now)["sides"]["call"]["confidence"] is not None


def strict(folder, monkeypatch, **more):
    made = replay(folder, **more)
    made.desk.choose_model("buy", STRICT)
    ways = {"steady-1": 0, "midday-1": 0, "midday-trend-1": 0, "buy-a": 0}
    for model in made.desk.models.active("buy", "NIFTY"):
        monkeypatch.setattr(model, "way", lambda *_, name=model.id: ways[name])
    monkeypatch.setattr("display.practice.chance", lambda trend, base=0: 0.1)
    return made, ways, made.desk.live["NIFTY"]


def test_strict_mixed_needs_two_models_within_five_minutes(tmp_path, monkeypatch):
    made, ways, live = strict(tmp_path, monkeypatch)
    ways["midday-1"] = -1
    run(made, 20 * 60, 30)
    assert not any(live.buy.values())
    assert "Only Midday rule" in made.desk.snapshot(made.now)["sides"]["put"]["why"]
    ways |= {"midday-1": 0, "steady-1": -1}
    run(made, 21 * 60, 30)
    assert live.buy == {"call": False, "put": True}
    assert "Midday rule" in made.desk.snapshot(made.now)["sides"]["put"]["why"]
    run(made, 25 * 60, 30)
    assert live.buy["put"]  # the first of them spoke five minutes ago
    run(made, 26 * 60, 30)
    assert not live.buy["put"]
    ways |= {"midday-1": -1, "buy-a": 1}
    run(made, 27 * 60, 30)
    assert not any(live.buy.values())  # a third wants the other side
    ways["buy-a"] = 0
    run(made, 28 * 60, 30)
    assert live.buy["put"]


def test_by_hand_only_shows_signals_and_can_pause_at_a_new_one(tmp_path, monkeypatch):
    made, ways, live = strict(tmp_path, monkeypatch, models=["strict"], by_hand=True)
    assert not made.auto.on and made.speed == 10
    assert made.desk.models.chosen == {"buy": STRICT, "sell": "sell-a", "stop": POINTS}
    ways |= {"midday-1": 1, "steady-1": 1}
    run(made, 12 * 60, 30)
    made._told.clear()
    made.act({"do": "play"})
    made.move(30)
    assert made.playing and live.buy["call"]  # it runs on unless you ask for the pause
    made._told.clear()
    made.act({"do": "pauses", "value": True})
    made.move(30)
    assert not made.playing and "BUY the call" in made.snapshot("NIFTY")["text"]
    assert not made.window.account.orders
    made.act({"do": "play"})
    made.move(60)
    assert made.playing  # the same signal does not pause it again
    hand_buy(made)
    held = made.desk.position
    assert "You press sell" in made.desk.snapshot(made.now)["sides"]["call"]["why"]
    assert "only says SELL" in made.desk.model_choices(made.now)["safety"]
    held.entry += 500  # far below the stop
    made.move(5)
    assert not made.playing and "SELL the call" in made.snapshot("NIFTY")["text"]
    made.act({"do": "play"})
    made.move(20)
    assert made.window.account.holding and len(made.window.account.orders) == 1


def test_by_hand_says_so_when_the_stop_and_target_sell_by_themselves(tmp_path, monkeypatch):
    made, _, _ = strict(tmp_path, monkeypatch, models=["strict"], by_hand=True)
    assert "only says SELL" in made.desk.model_choices(made.now)["safety"]
    monkeypatch.setitem(made.desk._exits, "NIFTY", Exits(6, 18))
    assert "sell at once by themselves" in made.desk.model_choices(made.now)["safety"]


def test_the_bars_show_what_each_kind_of_model_needs_and_how_close_it_is(tmp_path, monkeypatch):
    made, ways, live = strict(tmp_path, monkeypatch)

    def bars(choice=None):
        if choice:
            made.desk.choose_model("buy", choice)
            run(made, made._second + 60, 30)
        meter = made.desk.snapshot(made.now)["meter"]
        return meter["needs"], *(meter["sides"][side]["text"] for side in ("call", "put"))

    ways["midday-1"] = -1
    run(made, 20 * 60, 30)
    assert bars() == ("Needs 2 of 5", "0 of 5", "1 of 5")
    ways["steady-1"] = -1
    run(made, 21 * 60, 30)
    assert bars() == ("Needs 2 of 5", "0 of 5", "2 of 5") and live.buy["put"]
    each = made.desk.model_choices(made.now)["buy"]["each"]
    assert [m["name"] for m in each if m["wants"] == ["put"]] == ["Steady rule", "Midday rule"]
    assert bars(MIXED) == ("Needs 35%", "2%", "42%")
    assert bars("midday-1") == ("Needs a yes", "No", "Yes")
    assert bars(TREND) == ("Needs 55%", "10%", "10%")
    needs, call, put = bars("buy-a")
    meter = made.desk.snapshot(made.now)["meter"]
    assert needs.endswith("points") and "–" not in (call, put)
    (model,) = made.desk.models.active("buy", "NIFTY")
    least, asks = model.points(live.judged, made.desk.risk(live))
    for side, points in zip(("call", "put"), least, strict=True):
        assert (meter["sides"][side]["level"] >= meter["line"]) == (points >= asks)
        assert (meter["sides"][side]["text"] == "Reached") == (points >= asks)
    made.desk.books["paper"].trades.append({"rupees": -0.04 * made.desk.capital, "why": "you"})
    assert made.desk._meter(live, made.now)["needs"] != needs  # it asks for more after a loss
    made.desk.models.chosen["buy"] = TREND
    assert made.desk._meter(live, made.now)["needs"] == "Needs 63%"


def test_a_share_just_below_the_line_does_not_read_as_if_it_reached_it():
    assert _percent(0.3499, 0.35) == "34%" and _percent(0.35, 0.35) == "35%"
