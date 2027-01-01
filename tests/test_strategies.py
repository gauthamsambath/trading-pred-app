"""Strategies of several options: what they make, their test on past days, and paper trading."""

import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace

import numpy as np
import pytest
from practice import PracticeSource
from test_display import DAY, START, TwoIndexes

from collector.config import CollectorError
from collector.indexes import BANKNIFTY, NIFTY
from display import strategies as page
from display.board import Board
from display.greeks import chain
from display.strategies import Saved, Strategies, StrategiesPage
from engine import strategy_test
from engine.costs import round_trip
from engine.legs import READY, Leg, Scene, Strategy, read
from engine.pricing import CALL, PUT, price
from engine.settings import Settings

C, P = CALL, PUT


def made(*legs, start=15, end=365, stop=None, target=None, days="any", name="Mine") -> Strategy:
    return Strategy(name, tuple(Leg(*leg) for leg in legs), start, end, stop, target, days)


def scene(strategy: Strategy, spot=25000.0, vol=0.13, years=4 / 365, today=False) -> Scene:
    strikes = np.array(strategy.strikes(spot, 50))
    sides = np.array([leg.side for leg in strategy.legs])
    prices = price(sides, spot, strikes, years, vol)
    vols = np.full(len(strikes), vol)
    return Scene(strategy.legs, strikes, prices, vols, spot, 0.0, years, 65, today)


def test_a_spread_has_the_gain_and_loss_of_the_textbook():
    spread = scene(made((1, C, 0), (-1, C, 4)))
    paid = float(spread.prices[0] - spread.prices[1])
    edges = spread.edges()
    assert edges["most"] == pytest.approx((200 - paid) * 65)
    assert edges["least"] == pytest.approx(-paid * 65)
    assert edges["zero"] == [pytest.approx(25000 + paid)]


def test_sold_options_without_cover_have_no_limit():
    straddle = scene(made((-1, C, 0), (-1, P, 0)))
    edges, paid = straddle.edges(), float(straddle.prices.sum())
    assert edges["least"] is None and edges["most"] == pytest.approx(paid * 65)
    assert edges["zero"] == [pytest.approx(25000 - paid), pytest.approx(25000 + paid)]
    bought = scene(made((1, C, 0), (1, P, 0))).edges()
    assert bought["most"] is None and bought["least"] == pytest.approx(-paid * 65)
    condor = scene(
        read(next(r for r in READY if r["strategy"]["name"] == "Iron condor")["strategy"])
    )
    assert condor.edges()["least"] < 0 < condor.edges()["most"]


def test_money_blocked_is_what_brokers_ask_for():
    call = scene(made((-1, C, 0)))
    assert 160_000 < call.blocked() < 200_000
    assert scene(made((-1, C, 0)), today=True).blocked() > call.blocked() + 30_000
    bought = scene(made((1, C, 0)))
    assert bought.blocked() == pytest.approx(float(bought.prices[0]) * 65)
    covered = scene(made((-1, C, 1), (1, C, 4)))
    assert covered.blocked() < 0.35 * call.blocked()


def test_greeks_are_the_slopes_of_the_graph():
    market = scene(made((1, C, 0), (-1, P, -2, 2)))
    g, at = market.greeks(), market.before_expiry
    here = market.years
    up, down = at([25001.0], here)[0], at([24999.0], here)[0]
    assert g["delta"] == pytest.approx((up - down) / 2, rel=1e-3)
    assert g["gamma"] == pytest.approx(up + down - 2 * at([25000.0], here)[0], rel=1e-2)
    assert g["vega"] == pytest.approx(at([25000.0], here, 0.01)[0], rel=2e-2)
    hour = 1 / (365 * 24)
    assert g["theta"] / 24 == pytest.approx(at([25000.0], here - hour)[0], rel=1e-2)


@pytest.mark.parametrize(
    "change",
    [
        {"legs": []},
        {"legs": [{"way": 1, "side": 0, "away": 0, "lots": 1}] * 2},
        {"legs": [{"way": 2, "side": 0, "away": 0, "lots": 1}]},
        {"legs": [{"way": 1, "side": 0, "away": 0, "lots": 0}]},
        {"legs": [{"way": 1, "side": 0, "away": 99, "lots": 1}]},
        {"start": 300, "end": 200},
        {"start": None},
        {"stop": -5},
        {"stop": "much"},
        {"days": "sunday"},
    ],
)
def test_what_makes_no_sense_is_refused(change):
    with pytest.raises(CollectorError):
        read(READY[0]["strategy"] | change)


# On past days


@pytest.fixture(scope="module")
def days(tmp_path_factory):
    source = PracticeSource(days=40)
    source.index = BANKNIFTY
    return strategy_test.load(source, tmp_path_factory.mktemp("days"))


def test_a_past_trade_by_hand(days):
    """Every number of one day, worked out again from the prices."""
    strategy, day = made((1, C, 0), (-1, C, 2), start=30, end=300), days[3]
    found = strategy_test.trade(strategy, day, 65)
    middle = round(float(day.spot[29]) / day.step) * day.step
    assert found.strikes == [middle, middle + 2 * day.step]
    a, b = np.searchsorted(day.strikes, found.strikes)
    buy, sell = float(day.opens[C, 30, a]), float(day.opens[C, 30, b])
    out, back = float(day.opens[C, 300, a]), float(day.opens[C, 300, b])
    want = (out - 0.25 - buy - 0.25) * 65 - round_trip(buy + 0.25, out - 0.25, 65)
    want += (sell - 0.25 - back - 0.25) * 65 - round_trip(back + 0.25, sell - 0.25, 65)
    assert strategy_test.rupees(strategy, found.first, found.last, 65) == pytest.approx(want)
    assert (found.opened, found.closed, found.why) == (30, 300, "time")


def test_the_stop_closes_everything_in_the_next_minute(days):
    plain, stopped = (made((-1, C, 0), (-1, P, 0), stop=stop) for stop in (None, 1000))
    seen = 0
    for day in days:
        found = strategy_test.trade(stopped, day, 65)
        if found.why != "stop":
            continue
        seen += 1
        places = np.searchsorted(day.strikes, found.strikes)
        before = day.closes[[C, P], found.closed - 1, places]
        assert strategy_test.rupees(stopped, found.first, before, 65) <= -1000
        assert found.closed < strategy_test.trade(plain, day, 65).closed
    assert seen


def test_later_prices_do_not_change_what_is_opened(days):
    strategy, day = made((1, C, 0), (1, P, 0)), days[5]
    first = strategy_test.trade(strategy, day, 65)
    changed = strategy_test.OptionDay(**vars(day))
    for name in ("spot", "vols", "ahead"):
        values = getattr(day, name).copy()
        values[strategy.start :] *= 1.5
        setattr(changed, name, values)
    again = strategy_test.trade(strategy, changed, 65)
    assert again.strikes == first.strikes and again.first.tolist() == first.first.tolist()
    assert again.blocked == first.blocked


def test_the_report_counts_days_and_leaves_out_those_without_prices(days):
    settings = Settings(index=NIFTY)
    wanted = [d for d in days if d.date < strategy_test.NEWEST]
    newest = not wanted
    report = strategy_test.run(made((1, C, 0)), days, settings, newest, 1)
    assert report["trades"] + report["skipped"] == len(wanted or days)
    assert report["one_lot"] == pytest.approx(sum(t["rupees"] for t in report["all"]))
    json.dumps(report, allow_nan=False)
    some = strategy_test.run(made((1, C, 0), days="expiry"), days, settings, newest, 1)
    assert some["trades"] == sum(d.expires for d in (wanted or days))
    none = strategy_test.run(made((1, C, 20), (1, P, 20)), days, settings, newest, 1)
    assert none["trades"] + none["skipped"] == len(wanted or days)
    json.dumps(none, allow_nan=False)


# On live prices, on paper


class Floor:
    """Nifty 50 prices and time under the test's control, and the account for strategies."""

    def __init__(self, folder):
        self.folder, self.minute = folder, 0.0
        self.market = TwoIndexes(folder)
        self.saved = Saved(folder)
        self.begin()

    def begin(self, board: Board | None = None) -> None:
        file = self.folder / "account.json"
        self.desk = Strategies(board or self.market.nifty, file, self.saved, "Practice")

    @property
    def now(self):
        return START + timedelta(minutes=self.minute)

    def wait(self, minutes: float, spot: float | None = None) -> None:
        self.minute += minutes
        if spot:
            self.market.nifty_spot = spot
        self.market.nifty.update(self.market.nifty_rows(), self.now)
        self.desk.update(self.now)

    def open(self, strategy: Strategy, sets: int = 1) -> None:
        self.desk.open(strategy, sets, self.now)
        self.wait(0.05)


@pytest.fixture
def floor(tmp_path):
    floor = Floor(tmp_path)
    floor.wait(20, 25_400.0)
    return floor


def test_all_legs_are_filled_together_and_counted_after_charges(floor):
    desk = floor.desk
    floor.desk.open(made((1, C, 0), (-1, C, 2)), 2, floor.now)
    floor.wait(0.01)
    assert not desk.held[0].opened_ms  # not before two seconds
    floor.wait(0.03)
    held = desk.held[0]
    assert [(leg["strike"], leg["price"]) for leg in held.legs] == [(25_400, 150), (25_500, 100)]
    floor.wait(1, 25_500.0)  # the bought one is now 200, the sold one 150
    desk.close(held.id, floor.now)
    floor.wait(0.05)
    fees = round_trip(150, 200, 130) + round_trip(150, 100, 130)
    assert desk.held == []
    assert desk.done[0]["rupees"] == pytest.approx(-fees)
    assert desk.money == pytest.approx(page.START_MONEY - fees)


def test_money_that_is_blocked_cannot_be_used_twice(floor):
    straddle = made((-1, C, 0), (-1, P, 0))
    floor.open(straddle)
    assert floor.desk.blocked > 150_000
    with pytest.raises(CollectorError, match="blocks about"):
        floor.desk.open(straddle, 1, floor.now)
    with pytest.raises(CollectorError, match="whole number"):
        floor.desk.open(straddle, 0, floor.now)


def test_stop_target_and_closing_time_act_on_the_whole_strategy(floor):
    for spot, why, rule in (
        (25_200.0, "stop", {"stop": 3000}),
        (25_600.0, "target", {"target": 3000}),
    ):
        floor.wait(0.1, 25_400.0)
        floor.open(made((1, C, 0), **rule))
        floor.wait(0.1, spot)
        floor.wait(0.05)
        assert floor.desk.done[-1]["why"] == why
    floor.wait(0.1, 25_400.0)
    floor.open(made((1, C, 0), end=40))
    floor.wait(10)
    assert floor.desk.held
    floor.wait(11)
    floor.wait(0.05)
    assert floor.desk.done[-1]["why"] == "time" and not floor.desk.held


def test_nothing_is_left_open_when_the_options_stop(floor):
    floor.open(made((1, C, 0), end=374))
    floor.minute = (floor.market.nifty.close - START).total_seconds() / 60 - 0.5
    floor.desk.update(floor.now)
    assert not floor.desk.held and floor.desk.done[-1]["why"] == "close"


def test_old_prices_stop_everything(floor):
    floor.open(made((1, C, 0), stop=1))
    floor.minute += 5
    floor.desk.update(floor.now)
    assert floor.desk.held[0].closing_ms == 0
    with pytest.raises(CollectorError, match="not arriving"):
        floor.desk.close(floor.desk.held[0].id, floor.now)


def test_a_restart_keeps_what_is_open_and_the_next_day_counts_it(floor):
    floor.open(made((1, C, 0)))
    floor.wait(1.5, 25_440.0)
    result = floor.desk.held[0].result
    floor.begin()
    assert floor.desk.held[0].legs[0]["price"] == 150
    tomorrow = SimpleNamespace(session=SimpleNamespace(day=DAY + timedelta(days=1)), index=NIFTY)
    floor.begin(tomorrow)
    assert floor.desk.held == [] and floor.desk.money == pytest.approx(page.START_MONEY + result)
    assert floor.desk.opening == floor.desk.money and "closed" in floor.desk.note


def test_saved_ones_open_by_themselves_once_a_day(floor):
    mine = made((1, C, 0), start=30, end=200)
    id = floor.saved.save(mine)
    late = floor.saved.save(made((1, P, 0), start=10, end=200, name="Too late"))
    other = floor.saved.save(made((1, P, 0), start=30, end=200, days="expiry", name="Expiry"))
    for each in (id, late, other):
        floor.saved.run(each, 2)
    floor.wait(1)
    assert not floor.desk.held
    floor.wait(10)
    floor.wait(0.05)
    today = floor.market.nifty.expiry == DAY
    names = {h.name for h in floor.desk.held}
    assert names == ({"Mine", "Expiry"} if today else {"Mine"})
    assert all(h.sets == 2 and h.by for h in floor.desk.held)
    for held in list(floor.desk.held):
        floor.desk.close(held.id, floor.now)
    floor.wait(0.05)
    floor.begin()  # also not again after a restart
    floor.wait(1)
    assert not floor.desk.held


def test_ten_percent_lost_stops_what_runs_by_itself(floor):
    floor.desk.reset(25_000, floor.now)
    id = floor.saved.save(made((1, C, 0), start=21, end=200))
    floor.saved.run(id, 2)
    floor.wait(1.1)
    floor.wait(0.05)
    assert floor.desk.held
    floor.wait(1, 25_350.0)  # 25 points on 130 units is over 2,500 with charges
    floor.wait(0.05)
    assert floor.desk.done[-1]["why"] == "day"


def test_a_strategy_needs_a_name_of_its_own(tmp_path):
    saved = Saved(tmp_path)
    id = saved.save(made((1, C, 0)))
    with pytest.raises(CollectorError, match="already"):
        saved.save(made((1, P, 0), name="MINE"))
    with pytest.raises(CollectorError, match="name"):
        saved.save(made((1, P, 0), name=""))
    saved.run(id, 3)
    assert saved.running() == {id: 3}
    saved.remove(id)
    assert saved.running() == {} and saved.all() == []


def test_volatility_comes_back_out_of_the_prices(tmp_path):
    floor = Floor(tmp_path)
    board, spot, forward = floor.market.nifty, 25_400.0, 25_420.0
    now = START + timedelta(minutes=30)
    years = page.years_left(board, now)
    rows = [{"key": NIFTY.key, "price": spot, "previous_close": spot}]
    for key, (is_put, strike) in board._places.items():
        vol = 0.13 + (25_400 - strike) / 100_000
        fair = float(price(int(is_put), forward, strike, years, vol))
        rows.append(
            {"key": key, "price": fair, "bid_price_1": fair - 0.1, "ask_price_1": fair + 0.1}
        )
    board.update(rows, now)
    found = chain(board, now)
    assert found.ahead == pytest.approx(20, abs=0.1)
    near = np.abs(found.strikes - spot) <= 100
    want = 0.13 + (25_400 - found.strikes) / 100_000
    assert found.vols[near] == pytest.approx(want[near], abs=1e-3)
    assert found.greeks(CALL)["delta"][near] - found.greeks(PUT)["delta"][near] == pytest.approx(1)


def test_the_page_draws_trades_and_refuses(floor):
    class Tester:
        async def strategy(self, asked, tell):
            await tell({"done": 1, "count": 2})
            return {"asked": asked["tried"]}

    async def talk():
        sent, draft = [], {}

        async def send(**message):
            sent.append(json.loads(json.dumps(message, allow_nan=False)))

        desk = StrategiesPage(floor.folder, Tester(), floor.desk, lambda: floor.now)
        values = READY[0]["strategy"] | {"end": 300}
        await desk._act({"type": "draft", "strategy": values}, draft, send)
        assert sent[-1]["picture"]["strikes"] == [25_400, 25_600]
        await desk._act({"type": "draft", "strategy": values | {"legs": []}}, draft, send)
        assert sent[-1] == {"unfinished": "Add at least one option."} and not draft
        await desk._act({"type": "open", "strategy": values, "sets": 1}, draft, send)
        assert sent[-1]["live"]["held"][0]["state"] == "opening"
        with pytest.raises(CollectorError, match="older days first"):
            await desk._act({"type": "test", "strategy": values, "newest": True}, draft, send)
        await desk._act({"type": "test", "strategy": values}, draft, send)
        assert sent[-1]["report"] == {"asked": page.EARLIER + 1}
        assert sent[-1]["tested"] == {"older": 1, "newest": 0}

    asyncio.run(talk())
