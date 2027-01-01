"""The paper account, and the signal screen following its trades."""

import asyncio
import json
from datetime import date, timedelta

import httpx
import pytest
from test_display import DAY, SPOT, START, TwoIndexes

from collector import market
from collector.config import CollectorError
from collector.upstox.instruments import Instrument
from display.board import Board
from display.desk import Desk
from display.interest import _fetch
from display.record import Recorder, untested_signals
from engine.costs import round_trip
from engine.journal import read_trades
from engine.settings import Settings
from paper.account import Account, Depth, walk
from paper.fills import Contract
from paper.window import Window, depth_on

CALL = Contract("BANKNIFTY", "call", 63_300.0, "2027-01-25", 30)
OTHER = Contract("BANKNIFTY", "put", 63_600.0, "2027-01-25", 30)


class Bench:
    """An account with prices and time under the test's control."""

    def __init__(self, folder, day=DAY, start=20_000):
        self.now, self.fresh = START, True
        self.prices = Depth([(500.0, 300)], [(501.0, 300)])
        self.account = Account(folder, day, start, lambda contract: self.prices)

    def wait(self, seconds: float):
        self.now += timedelta(seconds=seconds)
        self.account.update(self.now, lambda contract: self.fresh)

    def order(self, action, contract=CALL, lots=1, limit=None, wait=2.5):
        self.account.place(action, contract, lots, limit, self.now)
        self.wait(wait)


def test_a_round_trip_uses_both_sides_of_the_market_and_real_charges(tmp_path):
    b = Bench(tmp_path)
    b.order("buy")
    assert b.account.holding.price == 501
    b.prices = Depth([(540.0, 300)], [(541.0, 300)])
    b.order("sell")
    assert b.account.holding is None
    earned = 39 * 30 - float(round_trip(501, 540, 30))
    assert b.account.cash == pytest.approx(20_000 + earned)


def test_an_order_takes_two_seconds_and_gets_the_price_at_that_moment(tmp_path):
    b = Bench(tmp_path)
    b.order("buy", wait=1)
    assert b.account.waiting
    b.prices = Depth([(509.0, 300)], [(510.0, 300)])
    b.wait(1.5)
    assert b.account.fills[0].price == 510


def test_a_big_order_pays_worse_prices():
    assert walk([(100.0, 30), (101.0, 30)], 60) == 100.5
    assert walk([(100.0, 30), (102.0, 15)], 60) == 101  # the last 15 also pay 102


def test_limit_orders_wait_for_their_price(tmp_path):
    b = Bench(tmp_path)
    b.order("buy", limit=495)
    b.wait(60)
    assert b.account.waiting
    b.prices = Depth([(489.0, 300)], [(490.0, 300)])
    b.wait(1)
    assert b.account.fills[0].price == 495
    b.order("sell", limit=480)  # already on offer, so it gets the better price
    assert b.account.fills[1].price == 489


def test_no_order_fills_without_live_prices(tmp_path):
    b = Bench(tmp_path)
    b.fresh = False
    b.order("buy", wait=10)
    assert b.account.waiting
    b.wait(15)
    assert b.account.orders[0].state == "cancelled" and b.account.cash == 20_000


def test_the_account_refuses_what_it_cannot_do(tmp_path):
    b = Bench(tmp_path)
    now = b.now
    for action, contract, lots, limit in [
        ("sell", CALL, 1, None),  # nothing held: this would be option writing
        ("buy", CALL, 2, None),  # Rs 30,060
        ("buy", CALL, 0, None),
        ("buy", CALL, True, None),
        ("buy", CALL, 1, -5),
        ("write", CALL, 1, None),
    ]:
        with pytest.raises(CollectorError):
            b.account.place(action, contract, lots, limit, now)
    b.order("buy")
    with pytest.raises(CollectorError):
        b.account.place("buy", OTHER, 1, None, b.now)
    with pytest.raises(CollectorError):
        b.account.place("sell", CALL, 2, None, b.now)
    with pytest.raises(CollectorError):
        b.account.reset(50_000, b.now)
    b.account.place("sell", CALL, 1, None, b.now)
    with pytest.raises(CollectorError):  # pressed twice
        b.account.place("sell", CALL, 1, None, b.now)


def test_a_price_jump_cannot_make_cash_negative(tmp_path):
    b = Bench(tmp_path)
    b.account.place("buy", CALL, 1, None, b.now)
    b.prices = Depth([(699.0, 300)], [(700.0, 300)])
    b.wait(3)
    assert b.account.orders[0].state == "cancelled" and b.account.cash == 20_000


def test_a_restart_and_the_next_day_keep_the_money(tmp_path):
    b = Bench(tmp_path)
    b.order("buy")
    again = Bench(tmp_path)
    assert again.account.holding == b.account.holding and again.account.cash == b.account.cash
    b.prices = Depth([(480.0, 300)], [(481.0, 300)])
    b.wait(61)  # the last price seen is saved once a minute
    tomorrow = Bench(tmp_path, DAY + timedelta(days=1)).account
    assert tomorrow.holding is None and not tomorrow.fills
    assert tomorrow.opening == pytest.approx(20_000 - 21 * 30 - float(round_trip(501, 480, 30)))
    assert "still held" in tomorrow.note


class Both(TwoIndexes):
    """The signal screen and the paper window on the same prices."""

    def __init__(self, folder, mock=True, untested=True, capital=50_000):
        super().__init__(folder, mock=mock, capital=capital)
        self.record = folder / "signals.jsonl"
        self.account = Account(folder / "paper", DAY, capital, lambda c: depth_on(self.boards(), c))
        self.paper = Window(self.boards(), self.account, mock)
        self.desk = Desk(
            self.boards(), mock, self.file, self.account, untested, Recorder(self.record)
        )  # fmt: skip

    def boards(self):
        return [self.board, self.nifty]

    def tick(self, minutes, spot, spread=1.0):
        super().tick(minutes, spot, spread)
        now = START + timedelta(minutes=minutes)
        self.paper.update(now)
        self.desk.update(now)
        return self.desk.snapshot(now)

    def order(self, action, strike=63_300.0, side="call", lots=1):
        order = {"type": action, "side": side, "strike": strike, "lots": lots, "limit": None}
        self.paper.act(order, START + timedelta(minutes=self.time))
        return self.tick(self.time + 0.05, self.spot)

    def rows(self, kind):
        rows = map(json.loads, self.record.open())
        return [r for r in rows if r["type"] == kind and r.get("index") != "NIFTY"]


def test_the_screen_follows_paper_trades_by_itself(tmp_path):
    m = Both(tmp_path, capital=80_000)
    m.walk(10, 0, SPOT)
    state = m.walk(24, 15, SPOT)
    assert state["sides"]["call"]["status"] == "BUY"
    state = m.order("buy", lots=2)
    assert (state["sides"]["call"]["status"], state["position"]["lots"]) == ("HOLD", 2)
    assert state["position"]["entry"] == m.account.fills[0].price
    state = m.order("sell", lots=1)
    assert state["position"]["lots"] == 1
    state = m.order("sell", lots=1)
    assert state["position"] is None and len(state["trades"]) == 2
    assert state["day"]["result"] == pytest.approx(m.account.cash - 80_000)
    assert m.rows("fill")[0]["signal"] == "BUY"
    # The training engine reads the same trade, sold in two parts, from the saved file.
    file = m.file.with_name(f"{m.file.stem}-paper.json").rename(tmp_path / f"{DAY}-paper.json")
    (trade,) = read_trades(tmp_path, "BANKNIFTY")
    file.rename(m.file.with_name(f"{m.file.stem}-paper.json"))
    assert (trade.app, trade.lots, trade.entry) == ("paper", 2, m.account.fills[0].price)
    assert trade.rupees == pytest.approx(m.account.cash - 80_000)
    # A restart must not count the same trades twice.
    again = Desk(m.boards(), True, m.file, m.account)
    again.follow()
    assert again.trades == m.desk.trades and again.position is None


def test_paper_losses_do_not_touch_zerodha(tmp_path):
    m = Both(tmp_path)
    m.walk(8, 0, SPOT)
    m.order("buy", lots=1)
    m.tick(m.time + 0.1, m.spot - 200)
    m.spot -= 200
    m.order("sell")
    now = START + timedelta(minutes=m.time)
    assert m.desk.snapshot(now)["day"]["result"] < -2000
    with pytest.raises(CollectorError):  # paper trades are not typed in
        m.act(type="buy", side="call", strike=63_300.0, price=800.0, lots=1)
    state = m.act(type="follow", value="zerodha")
    assert state["day"]["result"] == 0 and state["trades"] == []
    assert m.act(type="buy", side="call", strike=63_300.0, price=800.0, lots=1)["position"]
    assert m.act(type="follow", value="paper")["position"] is None


def test_untested_signals_on_live_prices_are_for_paper_only(tmp_path):
    m = Both(tmp_path, mock=False)
    m.walk(16, 0, SPOT)
    state = m.walk(30, 15, SPOT)
    assert state["sides"]["call"]["status"] == "BUY"
    assert state["source"]["text"] == "Live Upstox prices, untested signals"
    state = m.act(type="follow", value="zerodha")
    call = state["sides"]["call"]
    assert (call["status"], call["confidence"], call["reasons"]) == ("OFF", None, [])
    m.walk(34, 15, m.spot)
    assert not any(any(live.buy.values()) for live in m.desk.live.values())


def test_untested_signals_can_be_switched_off(tmp_path):
    m = Both(tmp_path, mock=False, untested=False)
    m.walk(16, 0, SPOT)
    assert m.walk(30, 15, SPOT)["sides"]["call"]["status"] == "OFF"
    # What the rule would have said is still recorded, so it can be judged later.
    assert m.rows("minute")[-1]["call"]["confidence"] > 0.5
    (tmp_path / "config.toml").write_text("[display]\nuntested_signals_in_paper = false\n")
    assert untested_signals(tmp_path) is False


def test_every_minute_is_recorded_once_with_depth(tmp_path):
    m = Both(tmp_path)
    m.walk(20, 5, SPOT)
    rows = m.rows("minute")
    bars = [row["bar"] for row in rows]
    assert bars == sorted(set(bars)) and len(bars) >= 19
    assert rows[-1]["put"]["asks"] and rows[-1]["inputs"]["move_5m"] is not None


def test_what_is_held_is_sold_before_the_close(tmp_path):
    m = Both(tmp_path)
    m.walk(1, 0, SPOT)
    m.order("buy")
    state = m.tick(386.5, SPOT)  # 3:41:30 pm, and these options trade until 3:45 pm
    assert state["sides"]["call"]["status"] == "HOLD"
    state = m.tick(387, SPOT)
    assert state["sides"]["call"]["status"] == "SELL" and "about to close" in str(state["sides"])
    with pytest.raises(CollectorError, match="about to close"):
        m.order("buy")
    state = m.tick(389, SPOT)
    assert state["position"] is None and state["trades"][0]["why"] == "time"
    assert m.account.orders[-1].note.startswith("Sold automatically")


def test_paper_signals_go_on_until_the_close(tmp_path):
    m = Both(tmp_path, mock=False)
    m.time = 350
    m.walk(361, 0, SPOT)
    state = m.walk(374, 15, SPOT)  # 3:29 pm
    call = state["sides"]["call"]
    assert call["status"] == "BUY" and "past days" not in call["why"]
    assert m.desk.paper_buy()
    state = m.order("buy")
    assert state["sides"]["call"]["status"] == "HOLD"
    m.order("sell")
    # The shares stop before the options do. That ends the signals, but not the trading.
    last = m.board.spot_seen
    m.walk(382, 0, m.spot)
    m.board.spot_seen = last
    now = START + timedelta(minutes=m.time)
    assert "shares have stopped" in m.desk.snapshot(now)["sides"]["call"]["why"]
    assert not m.paper.snapshot(now)["notice"]
    m.paper.act({"type": "buy", "side": "call", "strike": 63_300.0, "lots": 1}, now)


def test_paper_signals_start_soon_after_the_open(tmp_path):
    m = Both(tmp_path, mock=False)
    state = m.walk(4, 25, SPOT)
    assert "Watching the first prices" in state["sides"]["call"]["why"]
    state = m.walk(8, 25, m.spot)  # 9:23 am
    assert state["sides"]["call"]["status"] == "BUY"
    assert "before 9:30 am" in state["sides"]["call"]["why"]


def test_zerodha_keeps_the_tested_hours(tmp_path):
    m = Both(tmp_path)
    m.desk.follow_app("zerodha")
    m.time = 320
    state = m.walk(325, 0, SPOT)
    assert "too late in the day" in state["sides"]["call"]["why"]


def test_options_stop_earlier_on_the_day_they_expire():
    day = date(2026, 12, 29)
    session = market.session_for(day)
    options = [
        Instrument(f"{k}{s}", "x", k, day, s, 30)
        for s in (63_000.0, 63_100.0)
        for k in ("CE", "PE")
    ]
    board = Board(session, options, Settings())
    assert f"{board.close:%H:%M}" == "15:30" and f"{session.end:%H:%M}" == "15:45"
    assert board.left(market.at(day, 15, 27)) == 3
    assert market.option_close(session, date(2027, 1, 25)) == session.end
    # An evening practice session is not a market day, so it is not cut short.
    start, end = market.at(day, 19, 0), market.at(day, 23, 59)
    assert Board(market.Session(day, start, end, end), options, Settings()).left(start) == 299


def test_one_paper_account_trades_both_indexes(tmp_path):
    m = Both(tmp_path)
    m.walk(8, 0, SPOT)
    now = START + timedelta(minutes=m.time)
    assert m.paper.snapshot(now)["name"] == "Bank Nifty"
    m.paper.act({"type": "index", "value": "NIFTY"}, now)
    shown = m.paper.snapshot(now)
    assert (shown["name"], shown["lot_size"], shown["expiry"]) == ("Nifty 50", 65, "5 Jan 2027")
    state = m.order("buy", strike=25_400.0)
    # The signal screen was on Bank Nifty, and moves to what was bought.
    assert state["index"]["id"] == "NIFTY" and state["sides"]["call"]["status"] == "HOLD"
    with pytest.raises(CollectorError, match="before changing"):
        m.paper.act({"type": "index", "value": "BANKNIFTY"}, now)
    state = m.order("sell", strike=25_400.0)
    assert m.account.holding is None and state["index"]["id"] == "NIFTY"
    assert state["day"]["result"] == pytest.approx(m.account.cash - 50_000)
    assert m.account.fills[0].contract.lot_size == 65
    m.act(type="index", value="BANKNIFTY")
    m.walk(12, 0, SPOT)
    assert m.desk.index == "BANKNIFTY"
    every = [json.loads(line) for line in m.record.open()]
    assert {r["index"] for r in every if r["type"] == "minute"} == {"NIFTY", "BANKNIFTY"}


def test_a_trade_left_open_when_the_app_closed_is_finished_the_next_day(tmp_path):
    m = Both(tmp_path, capital=80_000)
    m.file = tmp_path / f"{DAY}.json"
    m.desk = Desk(m.boards(), True, m.file, m.account)
    m.walk(10, 0, SPOT)
    m.order("buy")
    m.walk(20, -5, SPOT)  # and the app is closed here

    journal = tmp_path / f"{DAY}-paper.json"
    assert json.loads(journal.read_text())["position"]
    tomorrow = DAY + timedelta(days=1)
    for _ in range(2):  # opening the app twice must not add the sale twice
        account = Account(tmp_path / "paper", tomorrow, 80_000, lambda c: None)
        desk = Desk(m.boards(), True, tmp_path / f"{tomorrow}.json", account)
        desk.follow()
        assert desk.position is None and desk.trades == []
        saved = json.loads(journal.read_text())
        (trade,) = saved["trades"]
        assert saved["position"] is None
        assert trade["rupees"] == pytest.approx(account.opening - 80_000)
        assert trade["bars"] in ([10, 19], [10, 20])


def test_the_table_shows_open_interest_and_what_was_added_today(tmp_path):
    both = Both(tmp_path)
    both.tick(1, 63_350.0)
    now = START + timedelta(minutes=1)
    assert both.paper.snapshot(now)["interest"] is None  # these prices came without it

    board, rows = both.board, []
    for key, (is_put, strike) in board._places.items():
        held = 900_000.0 if strike == (63_000 if is_put else 64_500) else 300_000.0
        rows.append({"key": key, "price": 100.0, "volume": 600, "open_interest": held})
    board.update(rows, now)
    both.paper.act({"type": "index", "value": "BANKNIFTY"}, now)
    state = both.paper.snapshot(now)
    # 64,500 is outside the table, and counts all the same.
    assert state["interest"]["call"] == {"strike": 64_500, "units": 900_000, "added": None}
    row = next(r for r in state["chain"] if r["strike"] == 63_000)
    assert (row["put"]["interest"], row["put"]["traded"]) == (900_000, 600)
    assert row["put"]["added"] is None

    class Api:
        async def interest_before(self, key, day):
            if key == "CE63000.0":
                request = httpx.Request("GET", "http://x")
                raise httpx.HTTPStatusError("", request=request, response=httpx.Response(400))
            return 250_000.0

    asyncio.run(_fetch(Api(), board, 0))
    board.update([{"key": "PE63000.0", "price": 101.0}], now)  # a short update keeps the numbers
    state = both.paper.snapshot(now)
    row = next(r for r in state["chain"] if r["strike"] == 63_000)
    assert (row["put"]["added"], row["call"]["added"]) == (650_000, None)
    assert state["interest"]["put"]["added"] == {"strike": 63_000, "units": 650_000}
