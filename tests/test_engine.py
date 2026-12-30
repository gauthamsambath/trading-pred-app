"""The engine, checked where the right answer is known."""

import json
from dataclasses import replace
from datetime import date, datetime, timedelta

import numpy as np
import pyarrow as pa
import pytest
from fakes import TOKEN, http_server
from practice import PracticeSource

from collector.config import CollectorError
from collector.indexes import BANKNIFTY, NIFTY
from collector.market import IST, at
from collector.storage import TICK_SCHEMA, write_parquet
from engine import cli, upstox_index
from engine.account import carry, growth
from engine.costs import extra_for_size, round_trip
from engine.day import (
    EXIT_BAR,
    FIRST_SIGNAL,
    MINUTES,
    PARTS,
    Day,
    Past,
    clock,
    empty_options,
)
from engine.evening import PAPER_DAYS, Engine, Registry, folds
from engine.features import NAMES, choose_strikes, features, itm_strike
from engine.gate import account_checks
from engine.holding import Lessons, first_sell, held_minutes, train_hold
from engine.journal import Lived, OwnTrade, read_trades
from engine.models import RECIPES, Model, Recipe, train
from engine.outcomes import STOP, TARGET, TIME, TURNED, outcomes
from engine.pricing import CALL, PUT, implied_vol, price
from engine.replay import Trade, replay_day
from engine.report import render, verdict
from engine.risk import DayRisk
from engine.samples import SampleStore
from engine.settings import Settings, load
from engine.sources import EstimatedSource, RealSource, usual_vol
from engine.stats import deflated_sharpe, longest_losing_run

QUICK = [Recipe("Weighted sum", "linear", {"shrink": 300.0})]
TODAY = date(2026, 12, 28)
OHLC = ("open", "high", "low", "close")
WIDE = {"target_points": 45, "stop_points": 30, "max_premium": 5_000}
RICH = Settings(capital=50_000, **WIDE)  # enough to buy any option in the practice market


# Costs and prices


def test_charges_match_the_design_example():
    # One lot at a premium of 900: the design document worked this out as about 111 rupees.
    assert round_trip(900, 900, 30) == pytest.approx(111, abs=1)


def test_implied_vol_finds_the_volatility_a_price_was_made_with():
    for side in (CALL, PUT):
        premium = price(side, 50_000.0, 50_300.0, 0.05, 0.17)
        assert implied_vol(side, premium, 50_000.0, 50_300.0, 0.05) == pytest.approx(0.17, abs=1e-4)
    assert np.isnan(implied_vol(CALL, 100.0, 50_000.0, 49_000.0, 0.05))  # below its exercise value


def test_first_in_the_money_strike():
    assert itm_strike(CALL, np.array([50_040.0, 50_000.0]), 100).tolist() == [50_000, 49_900]
    assert itm_strike(PUT, np.array([50_040.0, 50_000.0]), 100).tolist() == [50_100, 50_100]


# Trade results


def flat_day(premium=500.0) -> Day:
    spot = np.full((MINUTES, 4), 50_050.0)
    options = empty_options(5)
    for name in ("open", "high", "low", "close"):
        options[name][:] = premium
    day = date(2026, 3, 2)
    strikes = np.arange(49_800.0, 50_300.0, 100.0)
    return Day(day, date(2026, 3, 30), spot, np.full(MINUTES, 14.0), strikes, options, step=100)


def set_bar(day: Day, bar: int, **values):
    for name, value in values.items():
        day.options[name][CALL, bar] = value


def test_target_is_sold_after_the_delay_at_the_price_found_then():
    day, settings = flat_day(), RICH
    # Signal on bar 20, bought at the open of bar 22 for 502 with slippage. Target is 547.
    set_bar(day, 30, high=560.0)
    set_bar(day, 32, open=540.0)
    result = outcomes(day, settings)
    assert result.reason[CALL, 20] == TARGET and result.won[CALL, 20]
    assert result.exit_bar[CALL, 20] == 32
    charges = round_trip(502, 538, 30) / 30
    assert result.net[CALL, 20] == pytest.approx(538 - 502 - charges, abs=1e-3)


def test_a_bar_that_touches_both_counts_as_a_loss():
    day = flat_day()
    set_bar(day, 30, high=560.0, low=460.0)
    assert outcomes(day, Settings()).reason[CALL, 20] == STOP


def test_prices_before_the_purchase_do_not_count():
    day = flat_day()
    set_bar(day, 21, high=900.0, low=1.0)
    result = outcomes(day, Settings())
    assert result.reason[CALL, 20] == TIME and result.exit_bar[CALL, 20] == EXIT_BAR


def test_no_trade_when_the_option_did_not_trade_at_that_moment():
    day = flat_day()
    set_bar(day, 22, open=np.nan, high=np.nan, low=np.nan, close=np.nan)
    result = outcomes(day, Settings())
    assert np.isnan(result.net[CALL, 20]) and np.isfinite(result.net[CALL, 21])


def test_lost_price_history_is_closed_at_the_last_price_and_flagged():
    day = flat_day()
    for bar in range(100, MINUTES):
        set_bar(day, bar, open=np.nan, high=np.nan, low=np.nan, close=np.nan)
    result = outcomes(day, Settings())
    assert result.lost_sight[CALL, 20] and result.exit_bar[CALL, 20] == 99


def test_recorded_spreads_can_only_raise_the_cost():
    day = flat_day()
    usual = outcomes(day, Settings()).net[CALL, 20]
    day.half_spread = np.full((2, MINUTES, 5), 5.0)
    assert outcomes(day, Settings()).net[CALL, 20] == pytest.approx(usual - 6, abs=0.05)
    day.half_spread[:] = 0.1
    assert outcomes(day, Settings()).net[CALL, 20] == pytest.approx(usual)


# Features


def test_features_never_use_the_future():
    source = PracticeSource(3)
    days = [source.load(item) for item in source.items()]
    random = np.random.default_rng(0)
    for day in days:  # the practice market has no volume or open interest
        day.options["volume"][:] = random.integers(1, 1000, day.options["volume"].shape)
        day.options["oi"][:] = random.integers(1000, 9000, day.options["oi"].shape)
    past = Past().after(days[0]).after(days[1])
    whole = features(days[2], past)
    for bar in (3, 14, 40, 200):
        cut = replace(days[2], spot=days[2].spot.copy(), vix=days[2].vix.copy())
        cut.options = {name: values.copy() for name, values in days[2].options.items()}
        cut.spot[bar + 1 :] = np.nan
        cut.vix[bar + 1 :] = np.nan
        for values in cut.options.values():
            values[:, bar + 1 :] = np.nan
        np.testing.assert_array_equal(features(cut, past)[:, bar], whole[:, bar])
    assert np.isfinite(whole[:, 100, [NAMES.index("put_call_oi"), NAMES.index("skew")]]).all()


# Daily risk rules


def test_the_line_rises_with_losses_and_eases_after_wins():
    risk = DayRisk(50_000, 4)
    assert risk.permission(0.4).line == pytest.approx(0.55)
    for _ in range(3):
        risk.record(500)
    assert risk.permission(0.4).line == pytest.approx(0.52)
    risk.record(-3_500)  # now 2,000 down, which is 4%
    assert risk.permission(0.4).line == pytest.approx(0.63)
    risk.record(-500)  # 5% down
    assert (risk.permission(0.4).line, risk.permission(0.4).lots) == (pytest.approx(0.65), 4)
    risk.record(-2_500)  # 10% down ends the day
    assert risk.permission(0.4) is None
    assert DayRisk(50_000, 1).permission(0.6).line == pytest.approx(0.62)


def test_options_the_cash_cannot_buy_are_skipped(tmp_path):
    (day,) = SampleStore(tmp_path, Settings()).build(PracticeSource(1))
    day.allowed[:] = True
    day.paid[:] = 700.0  # 21,000 rupees a lot
    day.net[:], day.reason[:] = -30.0, STOP
    sure = np.full(day.net.shape, 0.99)
    assert replay_day(day, sure, 0.4, Settings(capital=20_000)) == []
    assert replay_day(day, sure, 0.4, Settings(capital=50_000, lots=5))[0].lots == 2
    day.paid[PUT, 100:] = 600.0
    first = replay_day(day, sure, 0.4, Settings(capital=20_000))[0]
    assert first.side == PUT and first.signal_bar == 100 + FIRST_SIGNAL
    # Losses shrink the cash: 900 rupees down, 640 no longer fits.
    day.paid[:] = 640.0
    assert len(replay_day(day, sure, 0.4, Settings(capital=20_000))) == 1


def test_trades_grow_and_shrink_with_the_cash(tmp_path):
    (day,) = SampleStore(tmp_path, Settings()).build(PracticeSource(1))
    day.allowed[:], day.paid[:] = True, 100.0
    day.net[:], day.net_wide[:], day.reason[:] = -6.0, -10.0, STOP
    sure = np.full(day.net.shape, 0.99)
    trades = replay_day(day, sure, 0.4, Settings(capital=100_000, lots=10**9))
    # 33 lots of 3,000 each. The 6% loss leaves cash for 31, and the next one ends the day.
    assert [t.lots for t in trades] == [33, 31]
    extra = extra_for_size(33, 30, "BANKNIFTY", 2)
    assert trades[0].rupees == pytest.approx(-6 * 990 - extra)


def test_a_big_trade_pays_brokerage_for_each_order():
    assert extra_for_size(1, 65, "NIFTY", 1) == 0
    # 27 lots are 1,755 units, the most in one order. One more lot needs a second order.
    slip = lambda lots: 2 * 0.01 * (lots - 1) * lots * 65  # noqa: E731
    assert extra_for_size(27, 65, "NIFTY", 1) == pytest.approx(slip(27) - 26 * 47.2)
    assert extra_for_size(28, 65, "NIFTY", 1) == pytest.approx(slip(28) - 26 * 47.2)


def test_ten_percent_down_ends_the_day_and_profit_never_does():
    risk = DayRisk(500_000, 5)
    risk.record(-49_999)
    assert risk.permission(0.4)
    risk.record(-1)
    assert risk.permission(0.4) is None
    winning = DayRisk(500_000, 5)
    winning.record(5_000_000)
    assert winning.permission(0.4).lots == 5


# Strike rule


def test_a_cheaper_strike_is_chosen_when_the_usual_one_costs_too_much():
    source = PracticeSource(20)
    day = [source.load(item) for item in source.items()][13]  # about a week before expiry
    spot = day.spot[100, 3]
    usual = [itm_strike(side, np.array([spot]), 100)[0] for side in (CALL, PUT)]
    strikes, allowed = choose_strikes(day, Settings(max_premium=5_000))
    assert strikes[:, 100].tolist() == usual and allowed[:, 100].all()

    place = [int(np.flatnonzero(day.strikes == k)[0]) for k in usual]
    limits = [float(day.options["close"][side, 100, place[side]]) - 1 for side in (CALL, PUT)]
    for side, way in ((CALL, 1), (PUT, -1)):
        loose = Settings(max_premium=limits[side], min_delta=0.3)
        strikes, allowed = choose_strikes(day, loose)
        assert strikes[side, 100] == usual[side] + way * 100 and allowed[side, 100]
        strikes, allowed = choose_strikes(day, replace(loose, min_delta=0.95))
        assert strikes[side, 100] == usual[side] and not allowed[side, 100]


def test_an_option_outside_the_strike_rule_is_never_bought(tmp_path):
    (day,) = SampleStore(tmp_path, RICH).build(PracticeSource(1))
    sure = np.full(day.net.shape, 0.99)
    assert replay_day(day, sure, 0.4, RICH)
    day.allowed[:] = False
    assert replay_day(day, sure, 0.4, RICH) == []


# Early SELL


class Opinion:
    """Stands in for a trained model: holding is worth it until `turns` minutes have passed."""

    def __init__(self, turns: int):
        self.turns = turns

    def gain(self, inputs):
        return np.where(inputs[:, -1] >= self.turns, -10.0, 1.0)


def test_sell_needs_two_low_minutes_in_a_row():
    bars = np.arange(5)
    assert first_sell(np.array([1.0, -9, 1, -9, -9]), bars, 30) == 4
    assert first_sell(np.array([1.0, -9, 1, -9, 1]), bars, 30) == -1
    assert (
        first_sell(np.array([-9.0, -9]), np.array([3, 5]), 30) == -1
    )  # a minute is missing between


def test_an_early_sale_is_filled_after_the_delay(tmp_path):
    (day,) = SampleStore(tmp_path, RICH).build(PracticeSource(1))
    signal = np.zeros(day.net.shape)
    at = 24 - FIRST_SIGNAL
    signal[CALL, at - 1 : at + 1] = 0.99  # bought on signal bar 24, filled in bar 26
    day.exit_bar[CALL, at], day.touch[CALL, at], day.reason[CALL, at] = 200, 198, STOP
    (trade,) = replay_day(day, signal, 0.4, RICH, Opinion(5))
    # Low when bars 30 and 31 end, so SELL shows after bar 31 and is filled in bar 33.
    assert (trade.reason, trade.exit_bar) == (TURNED, 33)
    place = day.contract[CALL, at]
    paid, got = float(day.paid[CALL, at]), float(day.now_price[CALL, 31, place])
    expected = (got - paid) * 30 - float(round_trip(paid, got, 30))
    assert trade.rupees == pytest.approx(expected, abs=0.1)
    assert trade.rupees_wide < trade.rupees
    assert replay_day(day, signal, 0.4, RICH, Opinion(999))[0].reason == STOP


def test_holding_inputs_never_use_the_future(tmp_path):
    source = PracticeSource(1)
    whole = source.load(source.items()[0])
    cut = source.load(source.items()[0])
    for values in cut.options.values():
        values[:, 41:] *= 1.5
    first, second = outcomes(whole, RICH), outcomes(cut, RICH)
    np.testing.assert_array_equal(first.price[:, :41], second.price[:, :41])
    np.testing.assert_array_equal(first.paid[:, :39], second.paid[:, :39])


def test_early_sell_stays_silent_when_prices_are_random(tmp_path):
    days = SampleStore(tmp_path, RICH).build(PracticeSource(120))
    model = train_hold(days, Lessons(RICH))
    held = held_minutes(days[5], CALL, 60, RICH)
    assert first_sell(model.gain(held.inputs), held.bars, 30) == -1


# Statistics


def test_deflated_sharpe_falls_as_more_ideas_are_tried():
    daily = np.random.default_rng(5).normal(0.12, 1, 500)
    alone = deflated_sharpe(daily, [0.12])
    many = deflated_sharpe(daily, [0.12] + [0.0] * 50)
    assert alone > 0.95 > many


def test_longest_losing_run():
    won = np.array([[1, 0, 0, 0, 1, 0], [1, 1, 1, 1, 1, 1]], bool)
    assert longest_losing_run(won).tolist() == [3, 0]


def test_folds_never_train_on_the_days_they_test():
    plan = folds(1_200)
    assert plan[-1][1].stop == 1_200
    assert all(past.stop + 2 == future.start for past, future in plan)


# The whole engine


@pytest.fixture(scope="module")
def planted(tmp_path_factory):
    folder = tmp_path_factory.mktemp("planted")
    source = PracticeSource(330, edge=0.15)
    source.can_go_live = True
    engine = Engine(source, folder, RICH, date(2025, 4, 1), QUICK)
    return engine, engine.run()


def test_a_planted_pattern_is_found_and_goes_to_paper_trial(planted):
    engine, evening = planted
    assert evening.best.passed, evening.best.checks
    assert evening.trial and not evening.live
    assert evening.early_sell.proven and evening.early_sell.selling > evening.early_sell.waiting
    assert engine.registry.model(evening.trial).hold is not None
    assert "paper trial" in verdict(evening)
    page = render(evening)
    assert "Evening training report" in page and "Target reached" in page


def test_the_trial_model_goes_live_only_after_new_days(planted, tmp_path):
    engine, evening = planted
    since = evening.days[-(PAPER_DAYS + 1)].date
    trial = engine.registry.trial
    registry = Registry(tmp_path)
    registry.folder = engine.folder
    judge = Engine(engine.source, tmp_path, engine.settings, TODAY, QUICK)
    judge.registry = registry

    registry.trial = trial | {"frozen": since.isoformat()}
    assert "on paper trial: 19 of 20" in judge._review_trial(evening.days[:-1])[0]
    assert registry.live is None
    assert "now the live model" in judge._review_trial(evening.days)[0]
    assert registry.live and registry.trial is None

    registry.trial = trial | {"frozen": since.isoformat(), "expected_per_trade": 1e6}
    assert "failed its paper trial" in judge._review_trial(evening.days)[0]
    assert registry.trial is None and registry.live


def test_nothing_is_found_in_random_prices(tmp_path):
    engine = Engine(PracticeSource(330), tmp_path, RICH, TODAY, QUICK)
    evening = engine.run()
    assert not evening.best.passed and evening.trial is None
    assert not evening.early_sell.proven and Model.load(tmp_path / "newest.json").hold is None
    assert sum(t.rupees for t in evening.simple["random trades"]) < 0  # costs always hurt
    assert "stay neutral" in verdict(evening)
    assert render(evening)
    trained = {p: p.stat().st_mtime_ns for p in (tmp_path / "folds").iterdir()}
    engine.run()
    assert {p: p.stat().st_mtime_ns for p in (tmp_path / "folds").iterdir()} == trained


@pytest.mark.parametrize("kind", ["trees", "linear"])
def test_a_saved_model_gives_the_same_confidence(tmp_path, kind):
    days = SampleStore(tmp_path / "s", Settings()).build(PracticeSource(40, edge=0.15))
    settings = {"num_leaves": 4, "rounds": 10, "learning_rate": 0.1, "shrink": 10.0}
    model = train(Recipe("Test", kind, settings), days, Settings().trade_key)
    model.save(tmp_path / "m.json")
    again = Model.load(tmp_path / "m.json")
    np.testing.assert_array_equal(again.confidence(days[0].x), model.confidence(days[0].x))
    assert again.break_even == model.break_even


def test_each_day_uses_what_the_last_one_left(tmp_path):
    settings = replace(Settings(), capital=20_000)
    days = SampleStore(tmp_path, settings).build(PracticeSource(3))
    for day, year in zip(days, (2024, 2024, 2025), strict=True):
        day.date, day.allowed[:], day.paid[:] = date(year, 1, day.date.day), True, 500.0
    seen = []

    def play(points):
        def trade(day, now):
            seen.append(now.capital)
            lots = int(now.capital // (500 * 30))
            rupees = points * lots * 30
            return [Trade(day.date, CALL, 50, 60, 0.6, True, TARGET, lots, rupees, rupees)]

        return trade

    first, second = carry(days, settings, play(1_000))
    # 30,000 made on one lot pays for three lots the next day.
    assert seen == [20_000, 50_000, 20_000]
    assert (first.end, first.trades, first.most_lots) == (50_000 + 90_000, 2, 3)
    assert (second.start, second.end, second.fall) == (20_000, 50_000, 0)

    # After losing 10,500 the account cannot buy a lot for 15,000, so the year stops there.
    first, _ = carry(days, settings, play(-350))
    assert (first.end, first.trades, first.too_poor) == (9_500, 1, 1)
    assert first.lowest == 9_500 and first.fall == pytest.approx(0.525)
    checks = account_checks([first, second], [first, second])
    assert [c.passed for c in checks] == [True, False] and growth([first, second]) > 0


# Stored data


def seconds(day: date, bar: int) -> int:
    return int((at(day, 9, 15) + timedelta(minutes=bar)).timestamp())


def write_index(history, name, day, values, folder="index"):
    times = pa.array([seconds(day, n) for n in range(MINUTES)], pa.int64())
    table = pa.table(
        {"time": times.cast(pa.timestamp("s", tz="Asia/Kolkata"))}
        | {c: pa.array(values[:, n]) for n, c in enumerate(("open", "high", "low", "close"))}
    )
    write_parquet(table, history / folder / name / f"{day:%Y-%m}.parquet")


@pytest.fixture
def practice_day():
    source = PracticeSource(1)
    return source.load(source.items()[0])


def test_dhan_history_comes_back_as_the_same_day(tmp_path, practice_day):
    day, history = practice_day, tmp_path / "history"
    write_index(history, "BANKNIFTY", day.date, day.spot)
    write_index(history, "INDIAVIX", day.date, np.repeat(day.vix[:, None], 4, 1))
    side, bar, place = np.indices(day.options["open"].shape).reshape(3, -1)
    stamps = pa.array([seconds(day.date, int(b)) for b in bar], pa.int64())
    prices = {n: day.options[n].ravel().astype(float) for n in ("open", "high", "low", "close")}
    table = pa.table(
        {
            "time": stamps.cast(pa.timestamp("s", tz="Asia/Kolkata")),
            "side": ["PE" if s else "CE" for s in side],
            "strike": day.strikes[place],
            **prices,
            "volume": np.full(len(bar), 60.0),
            "oi": np.full(len(bar), 900.0),
            "expiry_code": np.ones(len(bar), int),
        }
    )
    write_parquet(table, history / "contracts" / "BANKNIFTY" / f"{day.expiry}.parquet")
    source = RealSource(tmp_path, BANKNIFTY)
    (item,) = source.items()
    loaded = source.load(item)
    assert (loaded.date, loaded.expiry) == (day.date, day.expiry)
    np.testing.assert_allclose(loaded.spot, day.spot)
    np.testing.assert_allclose(loaded.options["low"], day.options["low"], rtol=1e-6)
    np.testing.assert_array_equal(loaded.strikes, day.strikes)


def test_a_live_recording_becomes_one_minute_bars(tmp_path, practice_day):
    day = practice_day
    rows, contracts = [], []
    keep = np.arange(len(day.strikes)) % 40 >= 2  # not every strike is recorded

    def tick(key, symbol, kind, bar, second, value, **more):
        ms = (seconds(day.date, bar) + second) * 1000
        base = {"received_ms": ms + 40, "feed_ms": ms, "key": key, "symbol": symbol, "kind": kind}
        rows.append(base | {"snapshot": False, "price": float(value)} | more)

    for bar in range(MINUTES):
        for second, name in enumerate(range(4)):
            tick("I", "Nifty Bank", "INDEX", bar, second * 10, day.spot[bar, name])
        tick("V", "India VIX", "INDEX", bar, 5, day.vix[bar])
    for place in np.flatnonzero(keep):
        for side, kind in enumerate(("CE", "PE")):
            key = f"{kind}{place}"
            contract = {"kind": kind, "strike": day.strikes[place], "expiry": day.expiry}
            contracts.append({"key": key, "underlying": "BANKNIFTY"} | contract)
            # Nifty contracts are in the same file, and expire first.
            contract |= {"expiry": day.date}
            contracts.append({"key": f"NIFTY{key}", "underlying": "NIFTY"} | contract)
            for bar in range(MINUTES):
                value = day.options["close"][side, bar, place]
                quotes = {"bid_price_1": value - 1.5, "ask_price_1": value + 1.5}
                tick(
                    key,
                    key,
                    kind,
                    bar,
                    30,
                    value,
                    volume=(bar + 1) * 30,
                    open_interest=5.0,
                    **quotes,
                )
    name = f"{day.date}.parquet"
    write_parquet(pa.Table.from_pylist(rows, schema=TICK_SCHEMA), tmp_path / "live/ticks" / name)
    write_parquet(pa.Table.from_pylist(contracts), tmp_path / "live/contracts" / name)
    source = RealSource(tmp_path, BANKNIFTY)
    (item,) = source.items()
    loaded = source.load(item)
    np.testing.assert_allclose(loaded.spot, day.spot)
    np.testing.assert_allclose(loaded.vix, day.vix)
    np.testing.assert_allclose(loaded.options["close"], day.options["close"][:, :, keep], rtol=1e-6)
    assert np.nanmax(loaded.options["volume"]) == np.nanmin(loaded.options["volume"]) == 30
    assert np.nanmedian(loaded.half_spread) == pytest.approx(1.5, abs=0.01)
    assert loaded.expiry == day.expiry


def test_estimated_prices_use_the_real_index(tmp_path, practice_day):
    day, history = practice_day, tmp_path / "history"
    write_index(history, "BANKNIFTY", day.date, day.spot, "upstox_index")
    write_index(history, "INDIAVIX", day.date, np.repeat(day.vix[:, None], 4, 1), "upstox_index")
    source = EstimatedSource(tmp_path, BANKNIFTY)
    (item,) = source.items()
    loaded = source.load(item)
    np.testing.assert_allclose(loaded.spot, day.spot)
    assert np.isfinite(loaded.options["close"]).all()
    assert not source.can_go_live
    # Volatility falls through the day, as it did in real prices, so waiting costs more.
    vol = np.nanmedian(
        features(loaded, Past())[CALL][:, NAMES.index("implied_vol")].reshape(-1, 25), 1
    )
    assert vol[1] / vol[-1] == pytest.approx(1.119 / 1.095, rel=0.02)


def test_options_near_expiry_move_more():
    near, far = usual_vol(NIFTY, 1), usual_vol(NIFTY, 6)
    assert (near > 1.1).all() and (far < 0.95).all()
    assert near[0] > near[-1] and far[0] > far[-1]


# Free index history


def test_index_download_resumes_and_never_repeats_a_month(tmp_path):
    asked = []

    def handle(method, path, headers, body):
        assert headers["Authorization"] == f"Bearer {TOKEN}"
        asked.append(path)
        end, start = path.split("/")[-2:]
        first = datetime.fromisoformat(start).replace(hour=9, minute=15, tzinfo=IST)
        rows = [[(first + timedelta(minutes=n)).isoformat(), 1, 2, 0.5, 1.5, 0, 0] for n in (1, 0)]
        return 200, {"status": "success", "data": {"candles": rows}}

    with http_server(handle) as url:
        for today in (date(2026, 3, 10), date(2026, 3, 10), date(2026, 3, 11)):
            upstox_index.download(TOKEN, tmp_path, today, url, first=date(2026, 2, 1))
    assert "NSE_INDEX%7CNifty%2050/minutes/1/2026-02-28/2026-02-01" in asked[0]
    assert len(asked) == 9  # two months twice, nothing, then only the running month again
    bars = EstimatedSource(tmp_path.parent / "none", NIFTY)._bars
    bars._folders = [tmp_path / "upstox_index"]
    assert bars.days("NIFTY")[date(2026, 2, 1)][:2, 3].tolist() == [1.5, 1.5]


def test_today_is_added_after_the_close_and_replaced_the_next_day(tmp_path):
    today, asked = date(2026, 3, 10), []

    def handle(method, path, headers, body):
        asked.append(path)
        live = "/intraday/" in path
        day = today if live else date.fromisoformat(path.split("/")[-1])
        price = 7 if live else 1.5
        rows = [[f"{day}T09:{15 + n}:00+05:30", 1, 9, 0.5, price, 0, 0] for n in (1, 0)]
        return 200, {"data": {"candles": rows}}

    def closes():
        bars = EstimatedSource(tmp_path.parent / "none", NIFTY)._bars
        bars._folders = [tmp_path / "upstox_index"]
        return {day: values[:2, 3].tolist() for day, values in bars.days("NIFTY").items()}

    with http_server(handle) as url:
        upstox_index.download("", tmp_path, today, url, first=date(2026, 3, 1))
        for _ in range(2):  # training twice in one evening changes nothing
            upstox_index.add_today("", tmp_path, today, url)
            assert closes() == {date(2026, 3, 1): [1.5, 1.5], today: [7, 7]}
        asked.clear()
        upstox_index.download("", tmp_path, date(2026, 3, 11), url, first=date(2026, 3, 1))
    assert len(asked) == 3 and today not in closes()  # the whole month was fetched again


def test_index_download_works_without_a_token(tmp_path):
    seen = []

    def handle(method, path, headers, body):
        seen.append(headers.get("Authorization"))
        return 200, {"data": {"candles": [["2026-02-02T09:15:00+05:30", 1, 2, 0.5, 1.5, 0, 0]]}}

    with http_server(handle) as url:
        upstox_index.download("", tmp_path, date(2026, 2, 5), url, first=date(2026, 2, 1))
    assert seen == [None, None, None]


def test_a_refused_download_is_explained(tmp_path):
    with http_server(lambda *_: (401, {})) as url:
        with pytest.raises(CollectorError, match="Analytics Token"):
            upstox_index.download("bad", tmp_path, TODAY, url)


# Commands and settings


def test_status_and_missing_data_are_explained(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("COLLECTOR_HOME", str(tmp_path))
    assert cli.main(["status"]) == 0
    assert "none, meters neutral" in capsys.readouterr().out
    assert cli.main(["train"]) == 1
    assert "0 usable days" in capsys.readouterr().err


def test_a_wrong_setting_is_named(tmp_path, monkeypatch, capsys):
    (tmp_path / "config.toml").write_text("[engine]\ncapitall = 5\n")
    monkeypatch.setenv("COLLECTOR_HOME", str(tmp_path))
    assert cli.main(["train"]) == 1
    assert "capitall" in capsys.readouterr().err


def test_registry_survives_a_restart(tmp_path):
    registry = Registry(tmp_path)
    registry.live = {"id": "a", "name": "A"}
    registry.save()
    assert Registry(tmp_path).live == json.loads(json.dumps(registry.live))


# Nifty 50


def test_each_index_has_its_own_trade_rules(tmp_path):
    (tmp_path / "config.toml").write_text(
        "[engine]\ncapital = 30000\n[engine.NIFTY]\nstop_points = 20\n"
    )
    nifty, bank = load(tmp_path, NIFTY), load(tmp_path, BANKNIFTY)
    assert (nifty.capital, nifty.stop_points, nifty.target_points, nifty.lot_size) == (
        30_000,
        20,
        18,
        65,
    )
    assert (bank.capital, bank.stop_points, bank.lot_size) == (30_000, 26, 30)
    same = replace(bank, index=NIFTY)
    assert same.trade_key != bank.trade_key
    (tmp_path / "config.toml").write_text("[engine]\nstop_points = 20\n")
    with pytest.raises(CollectorError, match="each index has its own"):
        load(tmp_path, NIFTY)


def nifty_prices(history, days):
    """Two weeks of made-up Nifty prices, with a chain in the contract each day would trade."""
    vix = np.full((MINUTES, 4), 14.0)
    for name, values in (("NIFTY", None), ("INDIAVIX", vix)):
        times, bars = [], []
        for n, day in enumerate(days):
            level = 25_010.0 + 10 * n + 20 * np.sin(np.arange(MINUTES) / 30)
            times += [seconds(day, bar) for bar in range(MINUTES)]
            bars.append(np.repeat(level[:, None], 4, 1) if values is None else values)
        table = pa.table(
            {"time": pa.array(times, pa.int64()).cast(pa.timestamp("s", tz="Asia/Kolkata"))}
            | {
                c: pa.array(np.concatenate(bars)[:, n])
                for n, c in enumerate(("open", "high", "low", "close"))
            }
        )
        write_parquet(table, history / "upstox_index" / name / "2026-12.parquet")


def test_nifty_trades_next_weeks_contract_on_expiry_day(tmp_path):
    days = [date(2026, 12, n) for n in (4, 7, 8, 9)]  # the 8th is a Tuesday, an expiry
    nifty_prices(tmp_path / "history", days)
    source = EstimatedSource(tmp_path, NIFTY)
    loaded = [source.load(item) for item in source.items()]
    assert [day.expiry.day for day in loaded] == [8, 8, 15, 15]
    assert {float(gap) for day in loaded for gap in np.diff(day.strikes)} == {50.0}

    # The same days from Dhan's files, where the later contract is code 2 on the expiry day.
    for expiry in (date(2026, 12, 8), date(2026, 12, 15)):
        parts = []
        for day in loaded:
            code = 1 + (day.date <= date(2026, 12, 8) < expiry)
            if day.date > expiry:
                continue
            side, bar, place = np.indices(day.options["open"].shape).reshape(3, -1)
            times = pa.array([seconds(day.date, int(b)) for b in bar], pa.int64())
            fields = ("open", "high", "low", "close")
            # A wrong contract is priced differently, so a mix-up would show.
            wrong = 0 if day.expiry == expiry else 1_000
            parts.append(
                pa.table(
                    {
                        "time": times.cast(pa.timestamp("s", tz="Asia/Kolkata")),
                        "side": ["PE" if s else "CE" for s in side],
                        "strike": day.strikes[place],
                        **{n: day.options[n].ravel().astype(float) + wrong for n in fields},
                        "volume": np.full(len(bar), 65.0),
                        "oi": np.full(len(bar), 650.0),
                        "expiry_code": np.full(len(bar), code),
                    }
                )
            )
        file = tmp_path / "history" / "contracts" / "NIFTY" / f"{expiry}.parquet"
        write_parquet(pa.concat_tables(parts), file)

    def check(wanted_days):
        real = RealSource(tmp_path, NIFTY)
        for item, wanted in zip(real.items(), wanted_days, strict=True):
            day = real.load(item)
            assert (day.date, day.expiry) == (wanted.date, wanted.expiry)
            np.testing.assert_allclose(day.options["close"], wanted.options["close"], rtol=1e-6)

    check(loaded)

    # Upstox keeps no expired contracts, so its first files start in the middle of a month. The
    # days before that traded another contract, and must not count as real days.
    dhan, upstox = (tmp_path / "history" / n / "NIFTY" for n in ("contracts", "upstox_contracts"))
    upstox.mkdir(parents=True)
    (dhan / "2026-12-15.parquet").rename(upstox / "2026-12-15.parquet")
    check(loaded)  # one contract from each broker
    (dhan / "2026-12-08.parquet").unlink()
    check(loaded[2:])


def test_dhan_wins_where_both_brokers_have_a_day(tmp_path, practice_day):
    day, history = practice_day, tmp_path / "history"
    write_index(history, "BANKNIFTY", day.date, day.spot)
    write_index(history, "INDIAVIX", day.date, np.repeat(day.vix[:, None], 4, 1))

    def save(folder, extra, keep, volume=60.0):
        side, bar, place = np.indices(day.options["open"].shape).reshape(3, -1)[:, ::keep]
        times = pa.array([seconds(day.date, int(b)) for b in bar], pa.int64())
        values = {n: day.options[n][side, bar, place].astype(float) + extra for n in OHLC}
        table = pa.table(
            {
                "time": times.cast(pa.timestamp("s", tz="Asia/Kolkata")),
                "side": ["PE" if s else "CE" for s in side],
                "strike": day.strikes[place],
                **values,
                "volume": np.full(len(bar), volume),
                "oi": np.full(len(bar), 900.0),
                "expiry_code": pa.nulls(len(bar), pa.int32()),  # Upstox has none
            }
        )
        write_parquet(table, history / folder / "BANKNIFTY" / f"{day.expiry}.parquet")

    def extra():
        source = RealSource(tmp_path, BANKNIFTY)
        (item,) = source.items()
        return np.nanmedian(source.load(item).options["close"] - day.options["close"])

    save("upstox_contracts", 7, keep=1)
    assert extra() == pytest.approx(7, abs=0.01)
    save("contracts", 0, keep=1)
    assert extra() == pytest.approx(0, abs=0.01)
    save("contracts", 0, keep=1, volume=0.0)  # repeated prices from minutes without a trade
    assert extra() == pytest.approx(7, abs=0.01)
    save("contracts", 0, keep=17)  # Dhan's day is too patchy to use
    assert extra() == pytest.approx(7, abs=0.01)


def test_results_for_each_index_are_kept_apart(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("COLLECTOR_HOME", str(tmp_path))
    nifty_prices(tmp_path / "data" / "history", [date(2026, 12, 4), date(2026, 12, 7)])
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    nifty, bank = out.split("Bank Nifty")
    assert "index prices: 2" in nifty and "index prices: 0" in bank
    assert cli.main(["train"]) == 1
    error = capsys.readouterr().err
    assert "Nifty 50: There are 2 usable days" in error and "Bank Nifty: There are 0" in error
    assert cli.main(["train", "--index", "banknifty"]) == 1
    assert "Nifty 50" not in capsys.readouterr().err
    assert {p.name for p in (tmp_path / "data" / "engine").iterdir() if p.is_dir()} == {
        "NIFTY",
        "BANKNIFTY",
    }


# Your own trades


def own_row(day: date, bar: int, points: float, **more) -> dict:
    row = {
        "index": "BANKNIFTY", "side": "call", "strike": 50_000.0, "lots": 1, "entry": 500.0,
        "exit": 500.0 + points, "bought_ms": seconds(day, bar) * 1000 + 2_000, "rupees": points,
        "sold_ms": seconds(day, bar + 5) * 1000,
    }  # fmt: skip
    return row | more


def save_trades(folder, day: date, app: str, *rows: dict) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{day}-{app}.json").write_text(json.dumps({"trades": rows}))


def test_your_trades_are_read_from_both_apps(tmp_path):
    first, second = date(2026, 12, 28), date(2026, 12, 29)
    parts = [own_row(first, 60, 10, rupees=250), own_row(first, 60, 40, lots=3, rupees=3_000)]
    save_trades(tmp_path, first, "paper", *parts, own_row(first, 90, 5, index="NIFTY"))
    save_trades(tmp_path, second, "zerodha", own_row(second, 30, -26, side="put", rupees=-900))
    (tmp_path / f"{second}-paper.json").write_text("{broken")
    paper, zerodha = read_trades(tmp_path, "BANKNIFTY")
    assert (paper.app, paper.bar, paper.lots, paper.rupees) == ("paper", 60, 4, 3_250)
    assert paper.exit == pytest.approx(532.5)  # sold in two parts
    assert (zerodha.app, zerodha.side, zerodha.rupees) == ("zerodha", PUT, -900)
    assert len(read_trades(tmp_path, "NIFTY")) == 1


def test_what_a_trade_teaches(tmp_path):
    (day,) = SampleStore(tmp_path, Settings()).build(PracticeSource(1))
    folder, bar = tmp_path / "journal", 100
    at = bar - 2 - FIRST_SIGNAL  # one bar to close, one minute to act

    def lesson(points, bought=bar, **more):
        save_trades(folder, day.date, "paper", own_row(day.date, bought, points, **more))
        return Lived(read_trades(folder, "BANKNIFTY"), Settings()).rows([day])

    x, won, _ = lesson(39)
    np.testing.assert_array_equal(x[0], day.x[CALL, at])
    assert won.tolist() == [True]
    # Only the market knows which came first when you sold elsewhere. A trade without a target
    # can rise past it and still end at the stop.
    for points in (3, -26):
        for first in (True, False):
            day.won[CALL, at] = first
            assert lesson(points)[1].tolist() == [first]
    # A target reached after 15:29 is later than the backtest holds, so the market decides too.
    assert lesson(39, sold_ms=seconds(day.date, EXIT_BAR + 5) * 1000)[1].tolist() == [False]
    assert len(lesson(39, bought=3)[1]) == 0  # before signals are allowed


@pytest.mark.parametrize("recipe", RECIPES[:1] + QUICK)
def test_your_trades_change_only_models_trained_after_them(tmp_path, recipe):
    days = SampleStore(tmp_path / "s", RICH).build(PracticeSource(60))
    rows = [own_row(days[40].date, bar, 45) for bar in range(30, 230, 4)]
    save_trades(tmp_path, days[40].date, "paper", *rows)
    lived = Lived(read_trades(tmp_path, "BANKNIFTY"), RICH)

    def reading(past, lived):
        return train(recipe, past, "k", lived).scorer(days[40].x[CALL])

    np.testing.assert_array_equal(reading(days[:40], None), reading(days[:40], lived))
    before, after = reading(days[:44], None), reading(days[:44], lived)
    assert after.mean() > before.mean() + 0.1  # the raw score, before it is made honest
    assert lived.mark(days[:40]) == [] and len(lived.mark(days[:44])) == 50


def test_automated_trades_count_for_less_than_yours(tmp_path):
    (day,) = SampleStore(tmp_path / "s", Settings()).build(PracticeSource(1))
    save_trades(tmp_path, day.date, "paper", own_row(day.date, 100, 39))

    def weights(automated):
        rows = [own_row(day.date, bar, 39) for bar in range(110, 110 + automated)]
        save_trades(tmp_path, day.date, "contest", *rows)
        lived = Lived(read_trades(tmp_path, "BANKNIFTY"), Settings())
        return lived.rows([day])[2].tolist()

    assert weights(1) == [20, 5]
    assert weights(40) == [20] + [0.5] * 40  # one market move, however often it was bought


def test_the_report_scores_each_part_of_the_day(planted):
    _, evening = planted
    page = render(evening)
    assert [name for name, _ in PARTS] == ["Before 9:30", "9:30 to 14:30", "After 14:30"]
    assert all(f"<td>{name}</td>" in page for name, _ in PARTS)
    ends = [clock(end + 1) for _, end in PARTS]  # a signal shows when its bar ends
    assert ends == ["09:30", "14:31", "15:26"]


def test_the_report_shows_your_trades(planted):
    engine, evening = planted
    assert "None yet" in render(evening)
    day = evening.days[-1].date
    mine = OwnTrade(day, "paper", "BANKNIFTY", CALL, 50_000.0, 100, 1, 500.0, 520.0, 450.0)
    late = replace(mine, app="zerodha", bar=373, rupees=-700.0)
    page = render(replace(evening, own=[mine, late]))
    assert "Paper" in page and "Zerodha" in page and "learn from 1 of these 2" in page
