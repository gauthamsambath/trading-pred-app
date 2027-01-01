"""Comparisons and candlestick patterns in your own rules, and what a rule can do with them."""

import asyncio
import json
from dataclasses import asdict
from datetime import date, timedelta

import numpy as np
import pytest
from test_models import replay
from test_own_rules import ALWAYS, NEVER, SETTINGS, days, only, option, rule
from test_replay import run, walk

from collector.config import CollectorError
from display.own import EXAMPLES, OwnModel, RulesPage
from engine import candlesticks, formulas, parts, rule_test, strikes, values
from engine.conditions import INPUTS, Market
from engine.own_rules import Shelf, read
from engine.pricing import CALL, PUT
from engine.track import DAY, HEIKIN, SIZES, Track

DAYS = 14
FIRST = date(2026, 11, 2)


def table(count=375, flipped=False) -> dict[date, np.ndarray]:
    """Invented days that follow each other. The last one has `count` minutes."""
    rows = np.array([row[1:] for row in walk(25_000, 6, 375 * DAYS, seed=4)])
    if flipped:
        rows = (50_000 - rows)[:, [0, 2, 1, 3]]
    made = {FIRST + timedelta(days=n): rows[375 * n : 375 * (n + 1)] for n in range(DAYS)}
    last = max(made)
    return made | {last: made[last][:count]}


def value(id: str, **changes) -> dict:
    """A value with its usual settings."""
    if id == "number":
        return {"id": id, "value": changes["value"]}
    kind = values.VALUES[id]
    made = {"id": id} | {s.id: s.usual for s in kind.settings}
    if kind.lines:
        made["line"] = kind.lines[0][0]
    if not kind.daily:
        made |= {"candle": 5, "style": "usual", "back": 0}
    return values.checked(made | changes)


def compare(left, how, right) -> dict:
    """Each side is a value, or a list such as [value, "-", value]."""

    def side(given):
        given = given if isinstance(given, list) else [given]
        return {"of": given[::2], "signs": given[1::2]}

    return parts.checked({"what": "compare", "left": side(left), "is": how, "right": side(right)})


def market(count=375, flipped=False) -> Market:
    made = table(count, flipped)
    inputs = {name: np.zeros(count) for name in INPUTS}
    return Market(made[max(made)], inputs, None, Track(made), DAYS - 1)


def number(x) -> dict:
    return value("number", value=x)


TA_LIB = {
    "dema": 25065.02951539,
    "tema": 25056.60682414,
    "tma": 25073.15681818,
    "kama": 25065.63201095,
    "linreg": 25054.90257143,
    "sar": 25072.47,
    "atr": 10.27067667,
    "adx": 27.9652123,
    "cci": -126.04454768,
    "trix": 5.01484536e-05,
    "aroon": 24.0,
    "ultimate": 36.64965979,
    "stochastic": 16.9330778,
    "macd": -0.04121925,
}
# The marks the examples had before rules could hold comparisons. Saved rules are found by them.
OLD_MARKS = [
    "534635ef9c4b21a2",
    "8ebf3e8dbb29ce50",
    "274dd8fc30328a32",
    "043929b4f3bb0b0b",
    "1d4c9cf3d3ebafc7",
    "d3d761c1dbc8154c",
    "ba9e807388de47c0",
    "4e90c2b75555d26d",
]


# The formulas


def candles(count=600):
    return tuple(np.array([row[1:] for row in walk(25_000, 6, count, seed=9)]).T)


def test_indicators_match_ta_lib():
    """The numbers are TA-Lib 0.8.4's for these same candles."""
    o, h, low, c = candles()
    found = {
        "dema": formulas.dema(c, 20),
        "tema": formulas.tema(c, 20),
        "tma": formulas.tma(c, 20),
        "kama": formulas.kama(c, 10),
        "linreg": formulas.linreg(c, 14),
        "sar": formulas.sar(h, low, 0.02, 0.2),
        "atr": formulas.atr(h, low, c, 14),
        "adx": formulas.adx(h, low, c, 14)["adx"],
        "cci": formulas.cci(h, low, c, 20),
        "trix": formulas.trix(c, 15),
        "aroon": formulas.aroon(h, low, 25)["up"],
        "ultimate": formulas.ultimate(h, low, c, 7, 14, 28),
        "stochastic": formulas.stochastic(h, low, c, 14, 3, 3)["d"],
        "macd": formulas.macd(c, 12, 26, 9)["signal"],
    }
    assert {name: float(line[-1]) for name, line in found.items()} == pytest.approx(
        TA_LIB, rel=1e-6
    )


ON_INDEX = [name for name, kind in values.VALUES.items() if not kind.shares]  # has no volume


@pytest.mark.parametrize("name", ON_INDEX)
def test_every_value_works_and_never_looks_ahead(name):
    kind = values.VALUES[name]
    for line in [row[0] for row in kind.lines] or [None]:
        asked = value(name, **({"line": line} if line else {}))
        whole = values.read(Track(table()), asked)[-1]
        assert np.isfinite(whole[200:]).all()
        for count in (1, 7, 101, 300):
            part = values.read(Track(table(count)), asked)[-1]
            assert np.array_equal(part[:count], whole[:count], equal_nan=True)
        assert "{" not in values.words(asked)


@pytest.mark.parametrize("name", ON_INDEX)
def test_every_value_turns_round_as_its_kind_says(name):
    kind = values.VALUES[name]
    usual, turned = Track(table()), Track(table(flipped=True))
    for line in [row[0] for row in kind.lines] or [None]:
        asked = value(name, **({"line": line} if line else {}))
        here = values.read(usual, asked)[-1]
        there = values.read(turned, values.upside_down(asked))[-1]
        if kind.kind == values.PLAIN:
            expected = here
        else:
            expected = (50_000 if kind.kind == values.PRICE else kind.kind) - here
        # Percentages depend a little on the level of the index, which is not the same.
        close = {"roc": 0.03, "trix": 0.03, "kst": 0.1, "natr": 0.01, "bollinger_width": 0.02}
        allowed = close.get(name, 2 if name == "mcginley" else 1e-6)
        assert np.nanmax(np.abs(there - expected)) <= allowed


def test_candles_go_on_from_one_day_to_the_next():
    made = table(count=68)
    track = Track(made)
    hour = track.candles(60)
    assert len(hour[0]) == 7 * (DAYS - 1) + 1  # the last of the seven has 15 minutes
    last_day = made[max(made)]
    assert hour[3][-1] == last_day[59, 3] and hour[3][-2] == made[FIRST + timedelta(days=12)][-1, 3]
    close = values.read(track, value("price", candle=60))[-1]
    assert close[58] == hour[3][-2] and close[59] == hour[3][-1] and np.isnan(close[68])
    day = values.read(track, value("price", candle=DAY))[-1]
    assert day[0] == hour[3][-2]  # yesterday's close, because today has not ended
    assert values.read(track, value("price", candle=60, back=1))[-1][60] == hour[3][-2]


def test_heikin_ashi_follows_its_formula():
    track = Track(table())
    o, h, low, c = track.candles(5)
    ho, hh, hl, hc = track.candles(5, HEIKIN)
    assert hc == pytest.approx((o + h + low + c) / 4)
    assert ho[1:] == pytest.approx((ho[:-1] + hc[:-1]) / 2)
    assert (hh >= np.maximum(ho, hc)).all() and (hl <= np.minimum(ho, hc)).all()


def test_a_missing_minute_or_day_does_not_break_the_line():
    made = table()
    second = FIRST + timedelta(days=1)
    made[second] = np.full((375, 4), np.nan)
    made[FIRST][:3] = made[FIRST][100:110] = np.nan
    track = Track(made)
    assert second not in track.place and len(track) == DAYS - 1
    assert np.isfinite(values.read(track, value("ema"))[1:]).all()


# Patterns


def test_candlestick_patterns_are_found_both_ways():
    quiet = [(100.0, 102.0, 98.0, 101.0)] * 12
    engulfed = [*quiet, (101, 102, 98, 99), (98.5, 103, 98, 102)]
    rows = [np.array(row, float) for row in zip(*engulfed, strict=True)]
    found = candlesticks.find("engulfing", "up", rows)
    assert found[-1] == 1 and found.sum() == 1
    o, h, low, c = rows
    assert candlesticks.find("engulfing", "down", (200 - o, 200 - low, 200 - h, 200 - c))[-1] == 1
    star = [*quiet, (110, 111, 99, 100), (98, 98.5, 97, 98.2), (99, 109, 98.9, 108)]
    rows = [np.array(row, float) for row in zip(*star, strict=True)]
    assert candlesticks.find("star", "up", rows)[-1] == 1


def test_a_pattern_counts_in_the_minute_its_candle_ends():
    asked = {"what": "candlestick", "pattern": "doji", "way": "down", "candle": 5}
    part = parts.checked(asked)
    assert part["way"] == "up" and not parts.directional(part)
    found = np.flatnonzero(parts.holds(market(), part))
    assert len(found) and ((found + 1) % 5 == 0).all()
    assert np.array_equal(parts.holds(market(200), part), parts.holds(market(), part)[:200])


# Comparisons

PRICE, EMA, ATR = value("price"), value("ema"), value("atr")
MIRRORED = {
    "price and average": compare(PRICE, "above", EMA),
    "average cross": compare(value("ema", length=9), "crosses_above", EMA),
    "level": compare(value("rsi"), "above", number(55)),
    "signed": compare(value("macd", line="gap"), "crosses_above", number(1)),
    "williams": compare(value("williams"), "above", number(-40)),
    "distance": compare([PRICE, "-", EMA], "above", [ATR, "*", number(0.5)]),
    "average plus range": compare(PRICE, "above", [EMA, "+", ATR, "*", number(1)]),
    "two sums": compare([PRICE, "-", EMA, "/", ATR], "below", number(-0.3)),
    "between lines": compare(value("di"), "above", value("di", line="minus")),
    "no direction": compare(value("adx"), "above", number(20)),
    "pattern": parts.checked(
        {"what": "candlestick", "pattern": "engulfing", "way": "up", "candle": 5}
    ),
}


@pytest.mark.parametrize("name", MIRRORED)
def test_the_put_wants_what_the_call_wants_on_a_chart_turned_upside_down(name):
    part = MIRRORED[name]
    if name == "average plus range":
        part = compare(PRICE, "above", [EMA, "+", ATR])
    turned = parts.mirrored(part)
    call, put = parts.holds(market(), part), parts.holds(market(flipped=True), turned)
    assert call.any() and not call.all() and np.array_equal(call, put)
    assert parts.directional(part) == (name != "no direction")
    json.dumps(turned)


@pytest.mark.parametrize(
    "left, right",
    [
        (PRICE, number(25_000)),
        ([PRICE, "+", EMA], EMA),
        ([value("rsi"), "*", number(2)], number(100)),
        ([value("rsi"), "-", ATR, "*", number(2)], number(10)),
    ],
)
def test_what_has_no_opposite_needs_a_rule_for_each_side(left, right):
    part = compare(left, "above", right)
    with pytest.raises(CollectorError, match="one for puts"):
        rule(side="both", when=[part])
    assert rule(side="call", when=[part]).signals(market()).shape == (375,)


@pytest.mark.parametrize(
    "left, right, reason",
    [
        (number(1), number(2), "not only numbers"),
        (PRICE, PRICE, "are the same"),
        (PRICE, value("rsi"), "is a price and the other is not"),
    ],
)
def test_a_comparison_that_means_nothing_is_refused(left, right, reason):
    with pytest.raises(CollectorError, match=reason):
        compare(left, "above", right)


def test_bad_parts_from_the_page_are_refused():
    good = compare(PRICE, "above", EMA)
    for bad in (
        good | {"is": "near"},
        good | {"left": {"of": []}},
        good | {"left": {"of": [PRICE, EMA], "signs": []}},
        good | {"left": {"of": [PRICE, EMA], "signs": ["^"]}},
        good | {"left": {"of": [PRICE | {"candle": 7}]}},
        good | {"left": {"of": [PRICE | {"back": -1}]}},
        good | {"left": {"of": [{"id": "magic"}]}},
        good | {"left": {"of": [number(1) | {"value": float("nan")}]}},
        {"what": "candlestick", "pattern": "cat", "way": "up", "candle": 5},
        {"what": "any", "of": []},
        {"what": "any", "of": [{"what": "any", "of": [good]}]},
    ):
        with pytest.raises(CollectorError):
            parts.checked(bad)


def test_arithmetic_goes_from_left_to_right():
    here = market()
    price, average = (values.read(here.track, v)[-1] for v in (PRICE, EMA))
    part = compare([PRICE, "-", EMA, "*", number(2)], "above", number(8))
    assert np.array_equal(parts.holds(here, part), (price - average) * 2 > 8)
    assert parts.words(part).startswith("(Nifty’s close")


def test_a_cross_is_true_for_one_minute():
    part = MIRRORED["average cross"]
    found = np.flatnonzero(parts.holds(market(), part))
    assert len(found) and ((found + 1) % 5 == 0).all() and np.diff(found).min() > 1
    with pytest.raises(CollectorError, match="one minute only"):
        rule(when=[part], confirm=2)


def test_one_of_a_group_is_enough():
    one, two = MIRRORED["level"], MIRRORED["signed"]
    group = parts.checked({"what": "any", "of": [one, two]})
    here = market()
    assert np.array_equal(parts.holds(here, group), parts.holds(here, one) | parts.holds(here, two))
    assert parts.mirrored(group)["of"] == [parts.mirrored(one), parts.mirrored(two)]
    assert parts.words(group).startswith("either (RSI")


# The rest of a rule


def test_older_rules_keep_their_marks():
    marks = [read(example["rule"]).mark for example in EXAMPLES[:8]]
    assert marks == OLD_MARKS
    usual = rule()
    assert rule(unit="percent").mark != usual.mark
    assert rule(sell=[ALWAYS]).mark != usual.mark
    assert rule(trail_after=5).mark == usual.mark  # without a trailing stop it means nothing


def test_stops_in_percent_and_a_trailing_stop_that_waits():
    (trade,) = only(rule(most=1, unit="percent", stop=20), days(option({50: 82, 60: 79})))
    assert (trade.sold, trade.why) == (60, "stop")
    (trade,) = only(rule(most=1, unit="percent", stop=20, target=50), days(option({50: 151})))
    assert (trade.sold, trade.why) == (50, "target")
    made = rule(most=1, stop=30, trail=10, trail_after=20)
    (trade,) = only(made, days(option({50: 115, 60: 100, 70: 125, 80: 114})))
    assert (trade.sold, trade.why) == (80, "stop")
    assert "once it is up 20 points" in made.text()["sell"]


def test_it_sells_on_your_own_conditions():
    closes = np.where(np.arange(375) < 90, 25_000.0, 23_900.0)
    made = rule(most=1, sell=[{"what": "yesterday", "way": "down", "value": 50}])
    found = days(option({}), closes=closes)
    (trade,) = only(made, found)
    assert (trade.sold, trade.why) == (91, "rule")
    report = rule_test.run(made, found, SETTINGS, False, 1)
    assert report["all"][-1]["why"] == "rule"
    both = rule(side="both", sell=made.sell)
    words = both.text()["sell"]
    assert "for a call, when" in words and "for a put, when" in words
    with pytest.raises(CollectorError, match="one for puts"):
        rule(side="both", sell=[compare(PRICE, "below", number(25_000))])


@pytest.mark.parametrize(
    "place, spot, call, put",
    [(1, 25_020, 25_000, 25_050), (2, 25_020, 24_950, 25_100), (0, 25_020, 25_000, 25_000),
     (-1, 25_020, 25_050, 25_000), (-2, 25_020, 25_100, 24_950),
     (1, 25_000, 24_950, 25_050), (-1, 25_000, 25_050, 24_950)],
)  # fmt: skip
def test_the_strike_by_its_place(place, spot, call, put):
    grid = np.arange(24_500, 25_501, 50.0)
    close = np.full((1, len(grid)), 100.0)
    choice = strikes.checked({"by": "place", "place": place})
    for side, strike in ((CALL, call), (PUT, put)):
        found = strikes.wanted(choice, side, np.array([spot]), grid, close, 50)
        assert found.tolist() == [strike]
    close[:] = np.nan
    assert np.isnan(strikes.wanted(choice, CALL, np.array([spot]), grid, close, 50)).all()


def test_the_strike_by_its_price():
    grid = np.array([24_900.0, 24_950, 25_000, 25_050])
    close = np.array([[200, 160, 120, np.nan], [np.nan] * 4])
    choice = strikes.checked({"by": "price", "price": 150})
    found = strikes.wanted(choice, CALL, np.full(2, 25_000.0), grid, close, 50)
    assert found[0] == 24_950 and np.isnan(found[1])
    with pytest.raises(CollectorError, match="price must be"):
        strikes.checked({"by": "price", "price": None})


def test_a_test_buys_the_strike_the_rule_wants():
    found = days(option({}))
    cheap = option({}, start=60.0)
    found.prices = [np.stack([np.stack([found.prices[0][0, 0], cheap])] * 2)]
    found.grids = [np.array([[24_950.0, 25_000.0]] * 2)]
    (trade,) = only(rule(most=1, strike={"by": "price", "price": 50}), found)
    assert trade.option == 1 and trade.paid == 60
    (trade,) = only(rule(most=1), found)
    assert trade.option == 0
    report = rule_test.run(
        rule(most=1, strike={"by": "place", "place": 0}), found, SETTINGS, False, 1
    )
    assert report["all"][-1]["strike"] == 25_000


# On the screen


def test_live_signals_are_those_of_the_past_test(tmp_path, monkeypatch):
    """The live screen has each day as it grows, and the test has all days at once."""
    made, today = table(), max(table())
    when = [MIRRORED["average cross"]]
    mine = rule(side="both", when=when, last=370)
    whole = mine.signals(market())
    monkeypatch.setattr("display.own.recent_index_days", lambda *_: made)

    class Board:
        class session:
            day = today

        @staticmethod
        def readings():
            return {name: np.zeros(375) for name in INPUTS}

        @staticmethod
        def minutes(count):
            return made[today][:count]

    live = OwnModel(mine, Board, tmp_path)
    for finished in (*np.flatnonzero(whole).tolist(), 40, 200, 333):
        assert live.way(Board, {}, finished, None) == whole[finished]
    assert np.flatnonzero(whole).size > 2


def test_the_screen_shows_and_buys_the_strike_the_rule_wants(tmp_path):
    made = replay(tmp_path, NEVER)
    wish = {"by": "place", "place": -1}
    when = [{"what": "average", "way": "up", "value": 0}]
    mine = rule(side="both", when=when, first=20, last=30, strike=wish, unit="percent", stop=30)
    saved = Shelf(tmp_path).save(mine)
    assert Shelf(tmp_path).rules() == [saved]
    made.desk.models.look_again(at_once=True)
    run(made, 15 * 60, 5)
    board = made.boards[0]
    usual = board.strike(CALL)
    for kind in ("buy", "sell"):
        made.desk.choose_model(kind, saved.id)
    made.auto.switch(True)
    run(made, 16 * 60, 5)
    assert board.strike(CALL) > board.spot > board.strike(PUT) and board.suits(CALL)
    assert board.usual(CALL)[0] <= usual + 50  # the trials still get the app's own choice
    run(made, 34 * 60, 5)
    held = made.desk.position
    assert held and made.desk.levels(held)[0] == pytest.approx(held.entry * 0.7)
    made.desk.choose_model("buy", "trend")
    run(made, 35 * 60, 5)
    assert board.wanted is None


def test_the_page_gets_everything_it_needs():
    page = json.loads(json.dumps(parts.catalogue(), allow_nan=False))
    assert len(page["values"]) == len(ON_INDEX) and len(page["sizes"]) == len(SIZES)
    for kind in page["values"]:  # the comparison the page starts from makes sense for both sides
        other = kind["start"]["with"]
        right = number(other["value"]) if other["id"] == "number" else value(**other)
        part = compare(value(kind["id"]), kind["start"]["is"], right)
        parts.mirrored(part)


# The report


def test_the_report_on_dates_of_your_own():
    dates = (date(2024, 5, 2), date(2025, 6, 2), date(2026, 1, 5))
    found = days(option({50: 80}), dates)
    made = rule(most=1)

    def test(*period):
        return rule_test.run(made, found, SETTINGS, False, 1, period)

    report = test(date(2025, 1, 1), None)
    assert [trade["day"] for trade in report["all"]] == ["2025-06-02", "2026-01-05"]
    assert report["own_dates"] and [year["year"] for year in report["years"]] == [2025, 2026]
    assert [trade["day"] for trade in test(None, date(2024, 5, 2))["all"]] == ["2024-05-02"]
    with pytest.raises(CollectorError, match="02 May 2024 to 05 Jan 2026"):
        test(date(2023, 1, 1), date(2023, 2, 1))
    assert not rule_test.run(made, found, SETTINGS, False, 1)["own_dates"]


def test_what_a_trade_is_like():
    def trade(side, minutes, why):
        return rule_test.Trade(0, side, 0, 20, 21, 21 + minutes, 100.0, 100.0, why)

    found = [trade(0, 5, "stop"), trade(1, 10, "stop"), trade(0, 60, "close"), trade(0, 1, "stop")]
    said = rule_test.averages(found, np.array([-100.0, -200, 450, -50]))
    assert said["usual"] == 25 and said["win"] == said["best"] == 450
    assert said["loss"] == pytest.approx(-350 / 3) and said["worst"] == -200
    assert (said["wins_in_a_row"], said["losses_in_a_row"]) == (1, 2)
    assert said["fall"] == 300 and said["per_rupee_lost"] == pytest.approx(450 / 350)
    assert said["minutes_won"] == 60 and said["sides"] == [[3, 300.0], [1, -200.0]]
    assert said["why"] == {"stop": [3, -350.0], "close": [1, 450.0]}
    lost = rule_test.averages(found[:1], np.array([-100.0]))
    assert lost["win"] is None and lost["per_rupee_lost"] == 0 and lost["wins_in_a_row"] == 0
    assert rule_test.averages([], np.zeros(0)) == {}
    json.dumps([said, lost], allow_nan=False)


def test_a_trade_can_be_drawn_on_its_day():
    found = days(option({50: 80}))
    (trade,) = rule_test.run(rule(most=1), found, SETTINGS, False, 1)["all"]
    prices = rule_test.one_day(found, date(2025, 6, 2), 0, trade["option"])
    assert prices["option"][trade["sold"]][3] == 80 and len(prices["index"]) == 375
    json.dumps(prices, allow_nan=False)
    for wrong in ((date(2025, 6, 3), 0, 0), (date(2025, 6, 2), 2, 0), (date(2025, 6, 2), 0, 9)):
        with pytest.raises(CollectorError):
            rule_test.one_day(found, *wrong)


def test_the_page_checks_the_dates_and_counts_a_look_at_the_newest_days(tmp_path):
    page, asked, sent = RulesPage(tmp_path), [], []

    async def test(tested, newest, tried, tell, period=None):
        asked.append((newest, period))
        return {}

    async def look(trade, tell):
        return trade

    async def send(**message):
        sent.append(message)

    page.tester.test, page.tester.look = test, look
    mine = asdict(rule())

    def ask(period):
        asyncio.run(page._act({"type": "test", "rule": mine, "period": period}, send))

    with pytest.raises(CollectorError, match="second check"):
        ask(["2025-01-01", None])
    ask(["2024-01-01", "2024-12-31"])
    ask(["2025-01-01", None])
    ask([None, None])
    assert asked == [
        (False, ["2024-01-01", "2024-12-31"]), (True, ["2025-01-01", None]), (False, None),
    ]  # fmt: skip
    assert Shelf(tmp_path).tested()["newest"] == [rule().mark]
    with pytest.raises(CollectorError, match="after the last"):
        ask(["2024-02-01", "2024-01-01"])
    with pytest.raises(CollectorError, match="in full"):
        ask(["tomorrow", None])
    look_at = {"type": "look", "day": "2024-01-01", "side": "put", "option": 3}
    asyncio.run(page._act(look_at, send))
    assert sent[-1]["chart"] == {"day": "2024-01-01", "side": 1, "option": 3, "wide": False}
