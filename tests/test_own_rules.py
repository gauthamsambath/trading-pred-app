"""Rules you make yourself: what they see, how they are tested, and how they trade on paper."""

import asyncio
import json
from dataclasses import asdict
from datetime import date, timedelta

import numpy as np
import pytest
from test_models import replay
from test_pair import line
from test_replay import run, walk

from collector.config import CollectorError
from collector.indexes import NIFTY
from display.models import MIXED, STRICT, TREND
from display.own import EXAMPLES, RulesPage
from display.record import Exits
from engine import rule_test
from engine.conditions import CONDITIONS, INPUTS, Market, earlier_days, holds, rsi, supertrend
from engine.features import NAMES
from engine.own_rules import Shelf, read
from engine.pricing import CALL
from engine.rule_days import Days
from engine.settings import Settings

NEVER = line(NAMES, shift=-9.0)
SETTINGS = Settings(lot_size=65, index=NIFTY)
ALWAYS = {"what": "yesterday", "way": "up", "value": 0}


def rule(**changes):
    values = {"name": "Mine", "side": "call", "when": [ALWAYS], "first": 10, "last": 300}
    return read(values | {"confirm": 1, "stop": 10} | changes)


def usual(condition) -> dict:
    values = {field.id: field.usual for field in condition.fields}
    return {"what": condition.id, "way": condition.ways[0][0]} | values


def market(count=375, flipped=False) -> Market:
    """An invented day. Turned upside down, every rise is a fall of the same size."""
    spot = np.array([row[1:] for row in walk(25_000, 6, 375, seed=4)])
    random = np.random.default_rng(5)
    inputs = {name: random.normal(0, 1, 375) for name in INPUTS}
    inputs["implied_vol"], inputs["vix"] = np.full(375, 0.12), 13 + inputs["vix"]
    earlier = np.array([25_000.0, 25_040, 24_960, 120])
    if flipped:
        spot = (50_000 - spot)[:, [0, 2, 1, 3]]
        earlier = np.array([25_000.0, 25_040, 24_960, 120])
        for name in ("move_5m", "move_15m", "from_day_average", "put_call_oi"):
            inputs[name] = -inputs[name]
    return Market(spot[:count], {k: v[:count] for k, v in inputs.items()}, earlier)


# What a rule sees


@pytest.mark.parametrize("name", CONDITIONS)
def test_no_condition_looks_ahead(name):
    part = usual(CONDITIONS[name])
    whole = holds(market(), part)
    for count in (3, 20, 47, 180, 301):
        assert np.array_equal(holds(market(count), part), whole[:count])


@pytest.mark.parametrize("name", [c.id for c in CONDITIONS.values() if c.directional])
def test_the_put_wants_exactly_what_the_call_wants_in_a_market_turned_upside_down(name):
    condition = CONDITIONS[name]
    part = usual(condition)
    if name == "yesterday":
        part["value"] = 5
    turned = condition.mirrored(part)
    back = condition.mirrored(turned)
    assert all(
        back[k] == (v if k in ("what", "way") else pytest.approx(v, rel=1e-2))
        for k, v in part.items()
    )
    call, put = holds(market(), part), holds(market(flipped=True), turned)
    # The usual size of a move depends a little on the level, so a few minutes differ.
    assert (call != put).sum() <= 8


def test_indicators_follow_the_usual_formulas():
    close = np.array([10.0, 11, 12, 11, 13])
    # First averages of 2 changes: up 1, down 0. Then half of each new change is added.
    assert rsi(close, 2)[2:] == pytest.approx([100, 50, 100 * 1.25 / 1.5])
    rising = np.arange(30.0) + 100
    path = np.r_[rising, rising[::-1] - 5]
    way = supertrend(path + 1, path - 1, path, 5, 2)
    assert np.isnan(way[3]) and way[25] == 1 and way[-1] == -1


def test_the_days_before_are_read_from_full_days_only():
    today = date(2026, 12, 28)
    days = {}
    for back in range(1, 9):
        table = np.full((375, 4), 100.0 + back)
        table[:, 1] += 10
        table[:, 2] -= 10
        days[today - timedelta(days=back)] = table
    days[today] = np.full((375, 4), 999.0)
    broken = np.full((375, 4), np.nan)
    broken[:50] = 500
    days[today - timedelta(days=1)] = broken
    found = earlier_days(days, today)
    assert found.close == 102 and found.high == 112 and found.low == 92
    assert found.usual_range == 20
    assert np.isnan(earlier_days({}, today).close)


@pytest.mark.parametrize(
    "changes, reason",
    [
        ({"when": []}, "at least one"),
        ({"when": [{"what": "magic", "way": "up"}]}, "not known"),
        ({"when": [ALWAYS | {"value": "5"}]}, "must be from"),
        ({"when": [ALWAYS | {"value": float("nan")}]}, "must be from"),
        ({"side": "both", "when": [{"what": "vix", "way": "least", "value": 12}]}, "up or down"),
        ({"first": 200, "last": 100}, "before the last"),
        ({"stop": None}, "stop"),
        ({"hold": 2.5}, "whole number"),
    ],
)
def test_a_rule_that_makes_no_sense_is_refused_with_a_reason(changes, reason):
    with pytest.raises(CollectorError, match=reason):
        rule(**changes)


def test_every_example_is_a_good_rule_and_reads_well():
    for example in EXAMPLES:
        made = read(example["rule"])
        words = made.text()
        assert set(words) == {"call", "put", "time", "sell"} and words["call"] != words["put"]
        assert "{" not in " ".join(words.values())


# The test on past days


def days(prices, dates=(date(2025, 6, 2),), closes=None) -> Days:
    """One option, whose minutes are given as rows of open, high, low and close."""
    count = len(dates)
    spot = np.full((count, 375, 4), 25_000.0)
    if closes is not None:
        spot[:] = np.asarray(closes)[:, None]
    inputs = {name: np.zeros((count, 375)) for name in INPUTS}
    earlier = np.tile([24_000.0, 24_100, 23_900, 100], (count, 1))
    place = np.zeros((count, 2, 375), int)
    table = np.asarray(prices, np.float32)
    return Days(
        list(dates), Market(spot, inputs, earlier), place, np.full((count, 2, 375), 25_000.0),
        [np.stack([table[None], table[None]]) for _ in dates],
    )  # fmt: skip


def option(changes: dict[int, float], start=100.0) -> np.ndarray:
    """A price that jumps at the start of some minutes and is level in between."""
    level = np.full(375, start)
    for minute, value in changes.items():
        level[minute:] = value
    return np.repeat(level[:, None], 4, axis=1)


def only(made, found: Days):
    way = made.signals(found.market)[0]
    day = rule_test._part(found.market, 0)
    return list(rule_test.trades(made, day, way, found, 0))


def test_it_buys_at_the_next_open_and_sells_at_the_first_reason():
    quiet = option({})
    (trade,) = only(rule(most=1), days(quiet))
    assert (trade.signal, trade.bought, trade.sold, trade.why) == (10, 11, 374, "close")
    (trade,) = only(rule(most=1), days(option({50: 80})))
    assert (trade.sold, trade.got, trade.why) == (50, 80, "stop")  # it opened below the stop
    (trade,) = only(rule(most=1, target=15), days(option({50: 120})))
    assert (trade.sold, trade.got, trade.why) == (50, 120, "target")
    (trade,) = only(rule(most=1, trail=12), days(option({50: 140, 60: 125})))
    assert (trade.sold, trade.got, trade.why) == (60, 125, "stop")
    (trade,) = only(rule(most=1, hold=20), days(quiet))
    assert (trade.sold, trade.why) == (31, "time")
    closes = np.where(np.arange(375) < 90, 25_000.0, 24_000.0)
    closes[0] = 24_990  # so that it starts above the average
    (trade,) = only(rule(most=1, average=True), days(quiet, closes=closes))
    assert (trade.sold, trade.why) == (91, "rule")


def test_a_minute_that_touches_both_counts_as_the_stop():
    prices = option({})
    prices[40] = [100, 130, 70, 100]
    (trade,) = only(rule(most=1, target=15), days(prices))
    assert trade.why == "stop" and trade.got == pytest.approx(90.25)


def test_a_day_ends_at_the_loss_limit_and_no_trade_follows():
    # 3 lots of 65 at 100. A loss of about 10 points each is a tenth of the money.
    found = days(option({50: 70, 60: 100}))
    report = rule_test.run(rule(stop=60), found, SETTINGS, False, 1)
    (year,) = report["years"]
    assert year["limits"] == 1 and year["end"] < 18_000
    falling = option({})
    falling[50:] = np.linspace(100, 60, 325)[:, None]
    (year,) = rule_test.run(rule(stop=60), days(falling), SETTINGS, False, 1)["years"]
    assert 17_800 < year["end"] <= 18_010


def test_lots_grow_with_the_money():
    dates = [date(2025, 6, 2) + timedelta(days=n) for n in range(3)]
    found = days(option({50: 200}), dates)
    (year,) = rule_test.run(rule(most=1), found, SETTINGS, False, 1)["years"]
    assert year["lots"] >= 11 and year["end"] > 120_000 and year["fall"] == 0


def test_the_newest_days_are_kept_apart():
    found = days(option({50: 120}), [date(2025, 12, 31), date(2026, 1, 1)])
    older, newest = (rule_test.run(rule(), found, SETTINGS, n, 1) for n in (False, True))
    assert older["to"] == "2025-12-31" and newest["from"] == "2026-01-01"
    assert older["trades"] == newest["trades"] == 1


def test_more_tries_ask_for_a_steadier_gain_and_few_trades_prove_nothing():
    assert rule_test.needed(1) == pytest.approx(1.64, abs=0.01)
    assert rule_test.needed(100) > 3 > rule_test.needed(10)
    report = rule_test.run(rule(), days(option({50: 120})), SETTINGS, False, 1)
    assert "Too few" in report["verdict"]["title"]
    json.dumps(report, allow_nan=False)
    nothing = rule(when=[ALWAYS | {"way": "down"}])
    report = rule_test.run(nothing, days(option({})), SETTINGS, False, 1)
    assert report["verdict"]["title"] == "It never bought"


# On the screen


def test_a_saved_rule_joins_both_lists_and_trades_by_its_own_numbers(tmp_path):
    made = replay(tmp_path, NEVER)
    when = [{"what": "average", "way": "up", "value": 0}]
    mine = read(
        asdict(
            rule(side="both", when=when, first=20, last=30, stop=40, target=200, hold=15, most=1)
        )
    )
    made.desk._exits = {"NIFTY": Exits(6, 18)}  # the rule's own numbers count for more
    saved = Shelf(tmp_path).save(mine)
    made.desk.models.look_again(at_once=True)
    for kind in ("buy", "sell"):
        assert saved.id in [o["id"] for o in made.desk.models.options(kind)]
        made.desk.choose_model(kind, saved.id)
    made.auto.switch(True)
    run(made, 34 * 60, 5)
    held = made.desk.position
    assert held and held.bar == 21 and made.window.account.orders[0].by == "auto mode, Mine"
    assert made.desk.levels(held) == (held.entry - 40, held.entry + 200)
    assert "min" in made.desk.model_choices(made.now)["sell"]["says"][0]["text"]
    run(made, 60 * 60, 5)
    (trade,) = made.desk.trades  # one a day, and sold after 15 minutes
    assert trade["bars"] == [21, 36] and trade["seller"] == "Mine"
    says = made.desk.model_choices(made.now)["buy"]["says"][0]["text"]
    assert "all its trades" in says


def test_the_rules_own_stop_sells_at_once_also_what_you_bought(tmp_path):
    made = replay(tmp_path, NEVER)
    made.desk._exits = {"NIFTY": Exits(6, 18)}
    saved = Shelf(tmp_path).save(rule(stop=30, target=60))
    made.desk.models.look_again(at_once=True)
    run(made, 30 * 60, 5)
    strike = made.boards[0].strike(CALL)
    made.window.act(
        {"type": "buy", "side": "call", "strike": strike, "lots": 1, "limit": None}, made.now
    )
    run(made, 31 * 60, 5)
    held = made.desk.position
    assert made.desk.levels(held) == (held.entry - 6, held.entry + 18)
    made.desk.choose_model("sell", saved.id)
    assert made.desk.levels(held) == (held.entry - 30, held.entry + 60)
    bid = made.boards[0].quote(CALL, held.strike).sell_at
    held.entry = bid + 20  # beyond the stop of the app, within the rule's
    made.desk._watch("paper", held, made.now)
    assert not made.desk.paper_must_sell
    held.entry = bid + 31
    made.desk._watch("paper", held, made.now)
    assert made.desk.paper_must_sell == "stop"


def test_mixed_leaves_your_rules_out_and_a_removed_rule_is_no_longer_chosen(tmp_path):
    shelf = Shelf(tmp_path)
    saved = shelf.save(rule())
    made = replay(tmp_path, NEVER)
    models = made.desk.models
    for mixed in (MIXED, STRICT):
        models.choose("buy", mixed)
        assert saved.id not in [m.id for m in models.active("buy", "NIFTY")]
    models.choose("buy", saved.id)
    shelf.remove(saved.id)
    models.look_again(at_once=True)
    assert models.chosen["buy"] == TREND
    assert (shelf.folder / "removed" / f"{saved.id}.json").exists()


def test_a_saved_rule_never_changes(tmp_path):
    shelf = Shelf(tmp_path)
    saved = shelf.save(rule())
    with pytest.raises(CollectorError, match="another name"):
        shelf.save(rule(stop=20))
    with pytest.raises(CollectorError, match="name first"):
        shelf.save(rule(name=" "))
    assert shelf.rules() == [saved]
    (shelf.folder / "own-broken.json").write_text("{")
    assert shelf.rules() == [saved]


def test_the_page_tests_counts_and_saves(tmp_path):
    used, sent = [], []
    page = RulesPage(tmp_path, used.append)

    async def ask(tested, newest, tried, tell, period=None):
        await tell({"done": 1, "count": 2})
        return {"newest": newest, "tried": tried}

    async def send(**message):
        sent.append(message)

    page._tester.test = ask

    async def play():
        mine = asdict(rule())
        with pytest.raises(CollectorError, match="older days first"):
            await page._act({"type": "test", "rule": mine, "newest": True}, send)
        for newest in (False, True):
            await page._act({"type": "test", "rule": mine, "newest": newest}, send)
        await page._act({"type": "test", "rule": mine | {"stop": 11}}, send)
        await page._act({"type": "test", "rule": EXAMPLES[0]["rule"]}, send)
        await page._act({"type": "save", "rule": mine}, send)
        await page._act({"type": "use", "id": sent[-1]["saved"]}, send)
        await page._act({"type": "words", "rule": mine | {"stop": None}}, send)

    asyncio.run(play())
    reports = [m["report"] for m in sent if "report" in m]
    assert [r["tried"] for r in reports] == [1, 1, 2, 135_000]
    assert Shelf(tmp_path).tested()["newest"] == [rule().mark]
    assert used == [sent[-2]["used"]] and "stop" in sent[-1]["unfinished"]
    json.dumps(page._opening(), allow_nan=False)


def test_a_computer_without_past_prices_says_so(tmp_path):
    page = RulesPage(tmp_path)

    async def ask():
        async def tell(_):
            pass

        try:
            await page._tester.test(rule(), False, 1, tell)
        finally:
            page.close()

    with pytest.raises(CollectorError, match="no past Nifty 50 option prices"):
        asyncio.run(ask())
