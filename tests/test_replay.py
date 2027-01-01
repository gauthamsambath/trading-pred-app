import asyncio
import gzip
import json
from dataclasses import replace
from datetime import date, timedelta
from urllib.parse import unquote

import httpx
import numpy as np
import pyarrow as pa
import pytest

from collector import market
from collector.config import CollectorError
from collector.indexes import BANKNIFTY, INDEXES, NIFTY, VIX_KEY
from collector.storage import LiveStore, write_parquet
from engine.costs import round_trip
from engine.journal import _join
from mock_upstox.contracts import contracts_for, file_rows
from replay import lessons, minutes, recorded
from replay.player import Player, _Part
from replay.shelf import NoTrading, Shelf

DAY = date(2026, 12, 28)
HOLIDAY = date(2026, 12, 25)
SPOTS = {"NIFTY": 25_300.0, "BANKNIFTY": 63_000.0}
EVENING = market.at(date(2026, 12, 29), 20, 0)


def walk(start: float, move: float, count: int = 385, seed: int = 1) -> list[tuple]:
    """Invented one-minute candles."""
    random = np.random.default_rng(seed)
    closes = start + np.cumsum(random.normal(0, move, count))
    opens = np.concatenate([[start], closes[:-1]])
    highs = np.maximum(opens, closes) + move * random.random(count)
    lows = np.minimum(opens, closes) - move * random.random(count)
    table = np.round(np.column_stack([opens, highs, lows, closes]), 2)
    return [(n, *map(float, row)) for n, row in enumerate(table)]


class FakeHistory:
    """Upstox's public history, with option prices only for contracts that are still listed."""

    def __init__(self, today: date = date(2026, 12, 29)):
        self.contracts = contracts_for(today, SPOTS)
        self.rows = file_rows(self.contracts)
        self.asked = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked += 1
        path = unquote(request.url.raw_path.decode())
        if path.endswith("NSE.json.gz"):
            return httpx.Response(200, content=gzip.compress(json.dumps(self.rows).encode()))
        key, unit, _, to, *_ = path.split("/v3/historical-candle/")[1].split("/")
        if unit == "days":
            days = [DAY + timedelta(days=n) for n in range(-15, 2)]
            candles = [
                [f"{d}T00:00:00+05:30", 1, 1, 1, 100.0 + d.day, 0, 0]
                for d in days
                if d.weekday() < 5 and d != HOLIDAY
            ]
        else:
            candles = [] if date.fromisoformat(to) == HOLIDAY else self._minutes(key, to)
        return httpx.Response(200, json={"data": {"candles": candles[::-1]}})

    def _minutes(self, key: str, day: str) -> list[list]:
        if key == VIX_KEY:
            found = walk(13, 0.02, 375)
        elif key in (NIFTY.key, BANKNIFTY.key):
            found = walk(SPOTS["NIFTY" if key == NIFTY.key else "BANKNIFTY"], 5, seed=2)
        else:
            found = walk(250, 1, seed=3)
        start = market.at(date.fromisoformat(day), 9, 15)
        return [[(start + timedelta(minutes=n)).isoformat(), *v, 0, 0] for n, *v in found]


def shelf(folder, now=EVENING, history=None) -> Shelf:
    transport = httpx.MockTransport(history or FakeHistory())
    return Shelf(folder / "days", folder / "live", lambda: now, transport)


def player(folder, past=None) -> Player:
    books = shelf(folder)
    made = Player(folder, folder / "trades", books)
    made.start(past or books.load(DAY))
    return made


def run(made: Player, until: float, chunk: float) -> None:
    while made._second < until:
        made.move(min(chunk, until - made._second))


# Prices


def test_the_filled_in_path_touches_every_real_price():
    table = np.array([row[1:] for row in walk(25_000, 8)])
    path = minutes.second_by_second(table, np.random.default_rng(1)).reshape(-1, 60)
    assert np.allclose(path[:, 0], table[:, 0]) and np.allclose(path[:, 59], table[:, 3])
    exact = path[:, :: minutes.GRID]
    assert np.allclose(exact.max(1), table[:, 1]) and np.allclose(exact.min(1), table[:, 2])
    assert (path.max(1) <= table[:, 1]).all() and (path.min(1) >= table[:, 2]).all()


def test_a_recent_day_has_real_option_prices(tmp_path):
    past = shelf(tmp_path).load(DAY)
    assert "option prices for each minute" in past.about("NIFTY")
    assert {o.expiry for o in past.options["NIFTY"]} == {date(2026, 12, 29)}
    at = past.session.start + timedelta(minutes=100, seconds=59)
    call = next(r for r in past.rows(None, at) if r["key"].startswith("NIFTY|CE|"))
    assert call["price"] == pytest.approx(walk(250, 1, seed=3)[100][4], abs=0.03)
    assert call["bid_price_1"] < call["price"] < call["ask_price_1"]


def test_options_that_have_expired_are_estimated_and_said_to_be(tmp_path):
    later = market.at(date(2027, 1, 7), 20, 0)
    past = shelf(tmp_path, later, FakeHistory(later.date())).load(DAY)
    assert "estimated" in past.about("NIFTY")
    assert {o.expiry for o in past.options["NIFTY"]} == {date(2026, 12, 29)}
    rows = {r["key"]: r["price"] for r in past.rows(None, past.session.start)}
    assert rows["NIFTY|CE|25000"] > rows["NIFTY|CE|25300"] > 0


def test_a_day_is_fetched_once_and_works_offline_later(tmp_path):
    history = FakeHistory()
    first = shelf(tmp_path, history=history).load(DAY)
    asked = history.asked
    again = shelf(tmp_path, history=history).load(DAY)
    assert history.asked == asked
    at = first.session.start + timedelta(minutes=50, seconds=7)
    assert first.rows(None, at) == again.rows(None, at)


def test_days_that_cannot_be_replayed(tmp_path):
    books = shelf(tmp_path)
    for day in (HOLIDAY, date(2026, 12, 27)):
        with pytest.raises(NoTrading):
            books.load(day)
    with pytest.raises(CollectorError, match="Choose a day from"):
        books.load(date(2026, 12, 30))


def test_nothing_is_fetched_during_market_hours(tmp_path):
    morning = market.at(date(2026, 12, 29), 10, 0)
    history = FakeHistory()
    with pytest.raises(CollectorError, match="3:45"):
        shelf(tmp_path, morning, history).load(DAY)
    assert history.asked == 0
    shelf(tmp_path).load(DAY)
    assert shelf(tmp_path, morning, history).latest().day == DAY
    assert history.asked == 0


# Playing


def test_every_speed_gives_the_same_minutes(tmp_path):
    results = []
    for chunk in (30, 7.3):
        made = player(tmp_path)
        run(made, 600, chunk)
        results.append(made.boards[0]._spot[:10].copy())
    real = np.array([row[1:] for row in walk(SPOTS["NIFTY"], 5, seed=2)[:10]])
    for candles in results:
        assert np.allclose(candles, real)


def test_any_speed_within_the_limits_can_be_chosen(tmp_path):
    made = player(tmp_path)
    for speed in (1, 42.5, 300):
        made.act({"do": "speed", "value": speed})
        assert made.snapshot("NIFTY")["speed"] == speed
    for wrong in (0, 301, float("nan"), "60", True, None):
        with pytest.raises(CollectorError):
            made.act({"do": "speed", "value": wrong})
    assert made.speed == 300


def test_only_the_past_is_known(tmp_path):
    made = player(tmp_path)
    run(made, 600, 30)
    assert np.isnan(made.boards[0]._spot[11:]).all()
    page = asyncio.run(made.chart.bars({"symbol": "NIFTY"}, made.now))
    assert len(page["bars"]) == 11 and page["bars"][-1][0] == made.now.timestamp() * 1000


def test_the_chart_has_the_days_before_the_replayed_one(tmp_path):
    asked = []

    class Api:
        async def candles(self, key, unit, first, last):
            asked.append((key, unit, last))
            return [(market.at(last, 9, 15), 1.0, 2.0, 0.5, 1.5, 0.0)]

        async def candles_today(self, key):
            raise AssertionError("this would show how the day ends")

    made = Player(tmp_path, tmp_path / "trades", shelf(tmp_path), Api())
    made.start(shelf(tmp_path).load(DAY))
    page = asyncio.run(made.chart.bars({"symbol": "NIFTY"}, made.now))
    assert len(page["bars"]) == 2 and page["more"]
    late = {"symbol": "NIFTY", "before": str(DAY + timedelta(days=1))}
    assert not asyncio.run(made.chart.bars(late, made.now))["bars"]
    # Estimated options have names that Upstox does not know, so it is not asked.
    option = made.chart.snapshot(made.now, "NIFTY-call-25300")
    assert option["name"] == "Nifty 50 25,300 call" and option["minutes"]
    asyncio.run(made.chart.bars({"symbol": "NIFTY-call-25300"}, made.now))
    assert asked == [(NIFTY.key, "minutes", DAY - timedelta(days=1))]


def test_a_paper_trade_in_a_replay(tmp_path):
    made = player(tmp_path)
    run(made, 1200, 30)
    order = {"side": "call", "strike": 25_300.0, "lots": 1, "limit": None}
    made.window.act({"type": "buy"} | order, made.now)
    assert "press Play" in made.snapshot("NIFTY")["text"]
    made.move(5)
    state = made.desk.snapshot(made.now)
    assert state["position"]["strike"] == 25_300
    assert state["source"] == {"real": False, "text": "Replay, untested signals"}
    assert state["apps"] == ["paper"]
    # Left alone, it is sold before the close like on a live day.
    made._second = 60 * (15 * 60 + 18 - 9 * 60 - 15)
    run(made, 60 * 366, 30)
    made._second = made._length - 60
    run(made, made._length, 30)
    assert made.over and not made.playing and not made.window.account.holding
    assert len(made.desk.trades) == 1
    made.act({"do": "restart"})
    assert made.now == made.past.session.start
    assert made.desk.trades == [] and made.window.account.cash == 20_000
    # Live trades are kept here, so nothing may be written there.
    assert not (tmp_path / "live").exists() and not (tmp_path / "data").exists()


def hand(made: Player, action: dict) -> None:
    _Part(made, "window").act(action, made.now)


def saved(folder) -> list[dict]:
    files = sorted((folder / "by-hand" / str(DAY)).glob("*.json"))
    return [json.loads(f.read_text(encoding="utf-8")) for f in files]


def test_trades_by_hand_are_kept_with_the_reason_and_what_was_shown(tmp_path):
    made = player(tmp_path)
    run(made, 1200, 30)
    assert made.snapshot("NIFTY")["why"] is None
    made.desk.live["NIFTY"].shown["put"] = "BUY"
    pressed = made.now
    hand(made, {"type": "buy", "side": "call", "strike": 25_300.0, "lots": 1, "limit": None})
    asked = made.snapshot("NIFTY")["why"]
    assert (asked["action"], asked["strike"], asked["chosen"]) == ("buy", 25_300, None)
    made.move(5)
    made.act({"do": "why", "value": {"order": asked["order"], "reason": "slowed"}})
    assert made.snapshot("NIFTY")["why"]["chosen"] == "slowed"
    [round_] = saved(tmp_path)  # also while it is still held
    assert round_["trades"] == [] and round_["orders"][0]["state"] == "filled"
    run(made, 1260, 30)
    hand(made, {"type": "sell_held"})
    made.move(5)
    [round_] = saved(tmp_path)
    assert (round_["earlier_rounds"], round_["random"], round_["seen_live"]) == (0, False, False)
    assert round_["prices"]["NIFTY"] == "minute"
    [trade] = round_["trades"]
    assert trade["rupees"] == made.desk.trades[0]["rupees"]
    assert trade["buy"] == {"by_hand": True, "order": 1}
    assert trade["sell"] == {"by_hand": True, "order": 2}
    assert trade["balance_before"] == pytest.approx(made.window.account.opening)
    assert trade["expiry"] and trade["lot_size"]
    buy, sell = round_["orders"]
    assert (buy["reason"], buy["speed"], buy["paused"], sell["reason"]) == ("slowed", 1, True, None)
    assert buy["asked_ms"] == int(pressed.timestamp() * 1000)
    assert buy["seen"]["signal"] == "against" and buy["seen"]["minute"] == 19
    assert buy["seen"]["inputs"]["move_5m"] is not None
    # A reason given after the sale is still added, and a second tap takes it back.
    why = {"do": "why", "value": {"order": 2, "reason": "profit"}}
    made.act(why)
    assert saved(tmp_path)[0]["orders"][1]["reason"] == "profit"
    made.act(why)
    assert saved(tmp_path)[0]["orders"][1]["reason"] is None
    with pytest.raises(CollectorError):
        made.act({"do": "why", "value": {"order": 2, "reason": "broke"}})
    # The reader of live trades can join these rows as they are.
    [joined] = _join(DAY, "paper", round_["trades"])
    assert (joined.strike, joined.bar) == (25_300, 20)


def test_trades_of_auto_mode_are_not_yours(tmp_path):
    made = player(tmp_path)
    run(made, 600, 30)
    option = ("NIFTY", "call", 25_300.0, 1, None)
    made.window.trade("buy", *option, made.now, True)
    made.move(5)
    assert made.snapshot("NIFTY")["why"] is None
    made.window.trade("sell", *option, made.now, True)
    made.move(5)
    assert len(made.desk.trades) == 1 and saved(tmp_path) == []
    made.window.trade("buy", *option, made.now, True)
    made.move(5)
    hand(made, {"type": "sell_held"})
    made.move(5)
    [trade] = saved(tmp_path)[0]["trades"]
    assert not trade["buy"]["by_hand"] and trade["sell"]["by_hand"]


def test_signals_you_passed_up_and_how_far_you_played_are_kept(tmp_path):
    made = player(tmp_path)
    made.auto.switch(False)
    made.desk.choose_model("buy", "mixed")
    ways = made.desk._ways
    made.desk._ways = lambda live, bar: {"sell-rules-1": 1} if 20 <= bar < 25 else ways(live, bar)
    made.act({"do": "play"})
    hand(made, {"type": "buy", "side": "call", "strike": 25_300.0, "lots": 1, "limit": 1.0})
    hand(made, {"type": "cancel"})
    assert made.snapshot("NIFTY")["why"] is None  # nothing was bought
    run(made, 3600, 60)
    made.act({"do": "pause"})
    made.act({"do": "pause"})  # both windows have the button
    made.act({"do": "play"})
    run(made, 7200, 60)
    made.act({"do": "restart"})
    [round_] = saved(tmp_path)
    assert (round_["until_ms"] - round_["from_ms"], round_["finished"]) == (7_200_000, False)
    [pause] = round_["pauses"]
    assert pause["time_ms"] - round_["from_ms"] == 3_600_000 and pause["seconds"] is not None
    assert round_["orders"][0]["state"] == "cancelled" and round_["trades"] == []
    buys = [s for s in round_["signals"] if s["action"] == "buy"]
    assert buys and all(s["done"] is None and s["models"] for s in buys)
    assert {"from_ms", "until_ms", "strike", "price", "on_screen", "speed"} <= set(buys[0])
    assert round_["versions"]["features"]


def test_a_day_you_know_already_is_marked(tmp_path):
    journal = tmp_path / "live" / "journal" / f"{DAY}-paper.json"
    journal.parent.mkdir(parents=True)
    journal.write_text("{}", encoding="utf-8")
    made = player(tmp_path)
    assert made.notebook.about["seen_live"]
    made.act({"do": "restart"})
    assert made.notebook.about["earlier_rounds"] == 0  # opened, but never played
    made.move(5)
    made.act({"do": "restart"})
    assert made.notebook.about["earlier_rounds"] == 1
    assert player(tmp_path).notebook.about["earlier_rounds"] == 1  # also after closing the app


# Our own recordings


def record(live, minutes_seen: int) -> LiveStore:
    store = LiveStore(live, DAY)
    contracts = [c for c in contracts_for(DAY, SPOTS) if c.kind in ("CE", "PE")]
    names = {"key": "key", "symbol": "symbol", "kind": "kind", "expiry": "expiry",
             "strike": "strike", "lot_size": "lot", "underlying": "underlying"}  # fmt: skip
    rows = [{name: getattr(c, field) for name, field in names.items()} for c in contracts]
    write_parquet(pa.Table.from_pylist(rows), store.contracts_file)
    start = int(market.at(DAY, 9, 15).timestamp() * 1000)
    near = [
        c for c in contracts
        if abs(c.strike - SPOTS[c.underlying]) <= 3 * INDEXES[c.underlying].step
    ]  # fmt: skip
    ticks = []
    for minute in range(minutes_seen):
        ms = start + 60_000 * minute + 500
        for index in INDEXES.values():
            for later, price in ((0, 1), (100, 5), (200, 2)):
                ticks.append({"received_ms": ms + later, "key": index.key, "kind": "INDEX",
                              "price": SPOTS[index.id] + minute + price})  # fmt: skip
        for option in near:
            ticks.append({"received_ms": ms, "key": option.key, "kind": option.kind,
                          "price": 200.0 + minute, "bid_price_1": 199.5 + minute,
                          "bid_quantity_1": 650, "ask_price_1": 200.5 + minute,
                          "ask_quantity_1": 650})  # fmt: skip
    store.write_part(ticks)
    return store


def test_a_recorded_day_plays_its_real_ticks(tmp_path):
    record(tmp_path / "live", 340)
    past = shelf(tmp_path).load(DAY)
    assert isinstance(past, recorded.RecordedDay)
    assert past.bids("NIFTY", 0, 25_300.0, [0, 60, 125]) == [None, 199.5, 201.5]
    made = player(tmp_path, past)
    run(made, 1201, 30)
    board = made.boards[0]
    assert board._spot[10].tolist() == [25_311, 25_315, 25_311, 25_312]
    quote = board.quote(0, 25_300.0)
    assert (quote.bid, quote.ask) == (219.5, 220.5)


def test_a_broken_recording_is_not_used(tmp_path):
    record(tmp_path / "live", 100)
    assert recorded.load(tmp_path / "live", DAY) is None


# Real prices stored on this computer


def store_history(data, day=DAY, expiry=date(2026, 12, 29)) -> None:
    """Dhan's and Upstox's files, as the downloads leave them, for one day and the one before."""

    def times(on):
        return [market.at(on, 9, 15) + timedelta(minutes=n) for n in range(375)]

    before = date(2026, 12, 24)
    for name, start in {**SPOTS, "INDIAVIX": 13.0}.items():
        rows = [
            {"time": moment, "open": o, "high": h, "low": low, "close": c}
            for on in (before, day)
            for moment, (_, o, h, low, c) in zip(times(on), walk(start, start / 9e3, 375), strict=1)
        ]
        file = data / "history" / "upstox_index" / name / "2026-12.parquet"
        write_parquet(pa.Table.from_pylist(rows), file)
    rows = [
        {"time": moment, "expiry": expiry, "side": side, "strike": strike, "open": o, "high": h,
         "low": low, "close": c, "volume": 65.0, "oi": 65.0, "iv": 0.0}
        for side in ("CE", "PE")
        for strike in np.arange(25_000.0, 25_601.0, 50)
        for moment, (_, o, h, low, c) in zip(times(day), walk(200, 1, 375, seed=5), strict=True)
    ]  # fmt: skip
    write_parquet(
        pa.Table.from_pylist(rows), data / "history/contracts/NIFTY" / f"{expiry}.parquet"
    )


def nothing(request):
    raise AssertionError("no download is needed")


def test_stored_prices_are_used_for_a_day_whose_contracts_are_gone(tmp_path):
    later = market.at(date(2027, 1, 7), 20, 0)
    days = tmp_path / "days"
    old = Shelf(days, tmp_path / "live", lambda: later,
                httpx.MockTransport(FakeHistory(later.date())), data=tmp_path)  # fmt: skip
    assert old.load(DAY).kind("NIFTY") == "estimated"  # nothing is stored yet
    store_history(tmp_path)
    new = Shelf(days, tmp_path / "live", lambda: later, httpx.MockTransport(nothing), tmp_path)
    past = new.load(DAY)  # the saved day with estimated prices is made again
    assert (past.kind("NIFTY"), past.kind("BANKNIFTY")) == ("minute", "estimated")
    second = 100 * 60 + 59
    row = next(
        r for r in past.rows(None, past.session.start + timedelta(seconds=second))
        if r["key"] == "NIFTY|PE|25300"
    )  # fmt: skip
    assert row["price"] == pytest.approx(walk(200, 1, 375, seed=5)[100][4], abs=0.03)
    assert past.bids("NIFTY", 1, 25_300.0, [second]) == [row["bid_price_1"]]


# What your own sells were worth


class Falling:
    """A day on which one option has these bids, one every five seconds from 9:15."""

    session = market.session_for(DAY)

    def __init__(self, bids):
        self._bids = bids

    def bids(self, index, side, strike, seconds):
        return [self._bids[min(s // 5, len(self._bids) - 1)] for s in seconds]


def bought(entry=100.0, second=5) -> dict:
    at = market.session_for(DAY).start.timestamp() + second
    return {"index": "NIFTY", "side": "call", "strike": 25_300.0, "entry": entry,
            "bought_ms": int(at * 1000)}  # fmt: skip


def test_holding_ends_at_the_price_after_the_stop_or_at_the_close():
    past = Falling([100, 100, 99, 94, 93, 120])
    assert lessons.hold(past, bought(), 6) == (94, 17, True)  # two seconds after it was touched
    assert lessons.hold(past, bought(), 7.5) == (120, 374 * 60, False)
    assert lessons.hold(Falling([100, None, 97, 130]), bought(), 6) == (130, 374 * 60, False)
    with pytest.raises(ValueError):
        lessons.hold(past, bought(second=375 * 60), 6)


def test_a_sell_by_hand_is_compared_with_holding(tmp_path):
    data = tmp_path / "data" / "replay"
    books = Shelf(data / "days", tmp_path / "live", lambda: EVENING,
                  httpx.MockTransport(FakeHistory()))  # fmt: skip
    assert "No sells" in lessons.report(tmp_path, books)
    made = Player(tmp_path, data / "trades", books)
    made.start(books.load(DAY))
    run(made, 1200, 30)
    hand(made, {"type": "buy", "side": "call", "strike": 25_300.0, "lots": 1, "limit": None})
    made.move(5)
    run(made, 1260, 30)
    hand(made, {"type": "sell_held"})
    made.move(5)
    made.notebook.close()
    [sell] = lessons.sells(tmp_path, books)
    assert sell.counts and sell.yours == made.desk.trades[0]["rupees"]
    assert (sell.bought, sell.sold) == ("09:35:02", "09:36:02")
    price, _, _ = lessons.hold(made.past, made.desk.trades[0], 12)
    paid = made.desk.trades[0]["entry"]
    assert sell.held == pytest.approx((price - paid) * 65 - round_trip(paid, price, 65))
    text = lessons.report(tmp_path, books)
    assert "Too early to say: 1 of about 110" in text and "not counted" not in text
    # The same day once more is not new to you, so it does not count.
    file = next((data / "by-hand" / str(DAY)).glob("*.json"))
    again = json.loads(file.read_text(encoding="utf-8")) | {"earlier_rounds": 1}
    file.write_text(json.dumps(again), encoding="utf-8")
    assert "1 not counted" in lessons.report(tmp_path, books)
    file.write_text("{", encoding="utf-8")
    assert "No sells" in lessons.report(tmp_path, books)


def sold(day: int, gain: float) -> lessons.Sell:
    on = date(2026, 1, 1) + timedelta(days=day)
    return lessons.Sell(on, "call", 1.0, "", "", gain, 0.0, "", False, None, True, True)


def test_the_verdict_waits_for_enough_sells_and_counts_days():
    assert "Too early" in lessons.verdict([sold(n, 100) for n in range(109)])
    mixed = [sold(n, 300 if n % 2 else -100) for n in range(120)]
    assert "Train on them" in lessons.verdict(mixed)
    worse = [replace(sell, yours=-sell.yours) for sell in mixed]
    assert "Holding beat" in lessons.verdict(worse)
    assert "No clear" in lessons.verdict([sold(n, 100 if n % 2 else -100) for n in range(120)])
    # A hundred sells on two days are still only two days.
    assert "No clear" in lessons.verdict([sold(n % 2, 1 + 300 * (n % 2)) for n in range(120)])
