"""The screen's decisions, and the whole path from the feed to the window."""

import asyncio
import json
from datetime import date, timedelta

import httpx
import numpy as np
import pytest
import websockets
from fakes import NIFTY_SPOT, TOKEN, FakeUpstox, fake_session
from fakes import SPOT as FAKE_SPOT

from collector import market
from collector.config import CollectorError, RecorderConfig
from collector.indexes import BANKNIFTY, INDEXES, NIFTY, VIX_KEY
from collector.upstox.api import UpstoxApi
from collector.upstox.instruments import Instrument, Universe
from display import server
from display.board import Board
from display.desk import Desk
from display.feed import Feed, earlier_today
from display.server import Screen
from engine.settings import Settings

DAY = date(2026, 12, 28)
START = market.at(DAY, 9, 15)
SPOT = 63_350.0


def moment(minutes: float):
    return START + timedelta(minutes=minutes)


class Market:
    """Index and option prices under the test's control."""

    def __init__(self, folder, mock=True, capital=50_000, max_premium=1500):
        options = [
            Instrument(f"{kind}{strike}", f"{strike} {kind}", kind, date(2027, 1, 25), strike, 30)
            for strike in np.arange(62_000.0, 65_000.0, 100).tolist()
            for kind in ("CE", "PE")
        ]
        self.settings = Settings(
            capital=capital, target_points=45, stop_points=30, max_premium=max_premium
        )
        self.board = Board(market.session_for(DAY), options, self.settings)
        self.file = folder / "journal.json"
        self.desk = Desk([self.board], mock, self.file)
        self.time = 0.0

    def tick(self, minutes: float, spot: float, spread: float = 1.0) -> dict:
        now = moment(minutes)
        rows = [
            {"key": BANKNIFTY.key, "price": spot, "previous_close": SPOT},
            {"key": VIX_KEY, "price": 13.0, "previous_close": 13.0},
        ]
        for key, (is_put, strike) in self.board._places.items():
            price = 800 + (strike - spot if is_put else spot - strike) / 2
            quote = {"bid_price_1": price - spread / 2, "ask_price_1": price + spread / 2}
            quote |= {"bid_quantity_1": 300, "ask_quantity_1": 300}
            rows.append({"key": key, "price": price, "previous_close": None} | quote)
        self.board.update(rows, now)
        self.desk.update(now)
        self.time = minutes
        return self.desk.snapshot(now)

    def walk(self, until: float, step: float, spot: float) -> dict:
        """Move the index by `step` points a minute, with two updates a minute."""
        state = None
        for half in np.arange(self.time + 0.5, until + 0.01, 0.5):
            spot += step / 2
            state = self.tick(float(half), float(spot))
        self.spot = spot
        return state

    def act(self, **action):
        self.desk.act(action, moment(self.time))
        return self.desk.snapshot(moment(self.time))


def rising(folder, **options) -> tuple[Market, dict]:
    market_ = Market(folder, **options)
    market_.walk(10, 0, SPOT)
    return market_, market_.walk(24, 15, SPOT)


def bought(folder, **options) -> Market:
    m, state = rising(folder, **options)
    m.act(type="buy", side="call", strike=state["sides"]["call"]["strike"], price=800.0, lots=1)
    return m


def test_a_rising_market_says_buy_call_but_not_put(tmp_path):
    m, state = rising(tmp_path)
    assert state["sides"]["call"]["status"] == "BUY"
    assert state["sides"]["put"]["status"] == "WAIT"
    assert state["sides"]["call"]["strike"] < m.spot < state["sides"]["put"]["strike"]
    assert state["source"] == {"real": False, "text": "Simulated prices and signals"}
    json.dumps(state, allow_nan=False)


def test_buy_needs_two_finished_minutes_above_the_line(tmp_path):
    m = Market(tmp_path)
    m.walk(10, 0, SPOT)
    first_above = None
    for half in np.arange(10.5, 30, 0.5):
        state = m.tick(float(half), float(SPOT + 15 * (half - 10)))
        call = state["sides"]["call"]
        if first_above is None and call["confidence"] >= state["day"]["line"]:
            first_above = half
        if call["status"] == "BUY":
            break
    assert first_above is not None
    assert 1.5 <= half - first_above <= 3


def test_no_signals_on_real_prices_without_a_tested_model(tmp_path):
    m, state = rising(tmp_path, mock=False)
    for side in state["sides"].values():
        assert (side["status"], side["confidence"], side["reasons"]) == ("OFF", None, [])
    assert "No model" in state["sides"]["call"]["why"]
    # A trade you made is still tracked against its stop and target.
    state = m.act(type="buy", side="call", strike=63_300.0, price=2000.0, lots=1)
    assert state["sides"]["call"]["status"] == "HOLD"
    assert m.tick(m.time + 0.5, m.spot)["sides"]["call"]["status"] == "SELL"


def test_wide_spread_blocks_a_buy(tmp_path):
    m, _ = rising(tmp_path)
    state = m.tick(m.time + 0.5, m.spot, spread=20)
    assert state["sides"]["call"]["status"] == "OFF"


def test_no_buy_when_one_lot_costs_too_much(tmp_path):
    _, state = rising(tmp_path, capital=20_000)
    call = state["sides"]["call"]
    assert call["confidence"] > state["day"]["line"]
    assert (call["status"], call["lots"]) == ("OFF", 0)
    assert "You have ₹20,000" in call["why"]


def test_a_cheaper_strike_is_offered_when_the_first_costs_too_much(tmp_path):
    m = Market(tmp_path, max_premium=790)
    call = m.walk(2, 0, SPOT)["sides"]["call"]
    assert (call["strike"], call["price"]) == (63_400.0, 775.0)  # 63,300 costs 825
    assert m.board.suits(0)


def test_no_buy_when_no_strike_fits(tmp_path):
    _, state = rising(tmp_path, max_premium=300)
    call = state["sides"]["call"]
    assert call["status"] == "OFF" and "No option up to ₹300" in call["why"]


def test_stopped_prices_raise_a_warning_and_clear_the_signal(tmp_path):
    m, _ = rising(tmp_path)
    later = moment(m.time + 1)
    m.desk.update(later)
    state = m.desk.snapshot(later)
    assert "not arriving" in state["notice"]
    assert state["sides"]["call"]["status"] == "OFF"


@pytest.mark.parametrize(("paid", "word"), [(-46, "Target"), (31, "stop")])
def test_hold_turns_to_sell_and_stays(tmp_path, paid, word):
    m, _ = rising(tmp_path)
    bid = m.board.quote(0, 63_300.0).sell_at
    state = m.act(type="buy", side="call", strike=63_300.0, price=bid, lots=1)
    assert state["sides"]["call"]["status"] == "HOLD"
    assert state["sides"]["put"]["status"] == "OFF"
    m.act(type="amend", price=bid + paid)
    m.tick(m.time + 0.1, m.spot)
    state = m.tick(m.time + 0.2, m.spot)
    assert state["sides"]["call"]["status"] == "SELL"
    assert word in state["sides"]["call"]["why"]


def test_sells_early_when_the_market_turns(tmp_path):
    m, _ = rising(tmp_path)
    m.act(type="buy", side="put", strike=63_600.0, price=m.board.quote(1, 63_600.0).ask, lots=1)
    for n in range(1, 20):  # still strongly up, so the put has little chance
        state = m.tick(m.time + 0.1, m.spot + 0.1 * n)
    assert state["sides"]["put"]["status"] == "SELL"
    assert "turned" in state["sides"]["put"]["why"]


def test_sell_at_ten_past_three(tmp_path):
    m = Market(tmp_path)
    m.walk(1, 0, SPOT)
    m.act(type="buy", side="call", strike=63_300.0, price=825.0, lots=1)
    assert m.tick(354.5, SPOT)["sides"]["call"]["status"] == "HOLD"
    assert "Time is up" in m.tick(355, SPOT)["sides"]["call"]["why"]


def test_losses_raise_the_line_and_then_stop_the_day(tmp_path):
    m = Market(tmp_path)
    m.walk(8, 0, SPOT)
    lines = [m.desk.snapshot(moment(m.time))["day"]["line"]]
    for _ in range(5):
        m.act(type="buy", side="call", strike=63_300.0, price=800.0, lots=1)
        state = m.act(type="sell", price=768.0)
        lines.append(state["day"]["line"])
    assert lines[0] == pytest.approx(0.55)
    known = [line for line in lines if line is not None]
    assert known == sorted(known) and known[-1] > 0.65
    assert lines[-1] is None
    assert state["day"]["title"] == "Stopped for today"
    assert state["sides"]["call"]["status"] == "OFF"
    assert len(state["trades"]) == 5
    # Charges are included: 32 points on 30 units is Rs 960 before them.
    assert state["trades"][0]["rupees"] < -1000


def test_a_restart_keeps_the_trade_and_the_day(tmp_path):
    m = bought(tmp_path)
    m.act(type="sell", price=845.0)
    m.act(type="capital", value=80_000)
    m.act(type="buy", side="put", strike=63_600.0, price=790.0, lots=2)
    before = m.desk.snapshot(moment(m.time))
    after = Desk([m.board], True, m.file).snapshot(moment(m.time))
    for name in ("position", "trades"):
        without = {"reasons"}
        a, b = before[name], after[name]
        if name == "position":
            a, b = ({k: v for k, v in x.items() if k not in without} for x in (a, b))
        assert a == b
    assert after["day"]["capital"] == 80_000


class TwoIndexes(Market):
    """Bank Nifty as in `Market`, with a Nifty 50 board whose prices stand still unless told."""

    def __init__(self, folder, **options):
        super().__init__(folder, **options)
        settings = Settings(
            capital=self.settings.capital, index=NIFTY, target_points=18, stop_points=12,
            slippage_points=1, max_premium=275,
        )  # fmt: skip
        contracts = [
            Instrument(f"N{kind}{strike}{expiry}", "", kind, expiry, strike, 65)
            for expiry in (DAY, date(2027, 1, 5))
            for strike in np.arange(25_000.0, 25_800.0, 50).tolist()
            for kind in ("CE", "PE")
        ]
        self.nifty = Board(market.session_for(DAY), contracts, settings)
        self.desk = Desk([self.nifty, self.board], True, self.file)
        self.nifty_spot = 25_410.0

    def nifty_rows(self):
        rows = [{"key": NIFTY.key, "price": self.nifty_spot, "previous_close": 25_400.0}]
        for key, (is_put, strike) in self.nifty._places.items():
            away = strike - self.nifty_spot if is_put else self.nifty_spot - strike
            price = max(5.0, 150 + away / 2)
            quote = {"bid_price_1": price, "ask_price_1": price}
            quote |= {"bid_quantity_1": 650, "ask_quantity_1": 650}
            rows.append({"key": key, "price": price} | quote)
        return rows

    def tick(self, minutes, spot, spread=1.0):
        self.nifty.update(self.nifty_rows(), moment(minutes))
        return super().tick(minutes, spot, spread)


def test_the_dropdown_changes_everything_on_screen(tmp_path):
    m = TwoIndexes(tmp_path)
    m.walk(10, 0, SPOT)
    state = m.walk(24, 15, SPOT)
    assert [i["name"] for i in state["indexes"]] == ["Nifty 50", "Bank Nifty"]
    assert (state["index"]["id"], state["index"]["price"]) == ("NIFTY", 25_410)
    chain = [row["strike"] for row in state["sides"]["call"]["chain"]]
    assert np.diff(chain).tolist() == [50] * 6
    assert state["sides"]["call"]["status"] != "BUY"
    # The other index was followed all along, so its signal is there at once.
    state = m.act(type="index", value="BANKNIFTY")
    assert state["index"]["name"] == "Bank Nifty"
    assert state["sides"]["call"]["status"] == "BUY"
    with pytest.raises(CollectorError):
        m.act(type="index", value="SENSEX")


def test_nifty_uses_its_own_lot_size_stop_and_next_contract_on_expiry_day(tmp_path):
    m = TwoIndexes(tmp_path)
    assert m.nifty.expiry == date(2027, 1, 5)  # another contract expires today
    m.walk(8, 0, SPOT)
    state = m.act(type="buy", side="call", strike=25_400.0, price=155.0, lots=1)
    position = state["position"]
    assert (position["stop"], position["target"]) == (143, 173)
    state = m.act(type="sell", price=143.0)
    assert -900 < state["trades"][0]["rupees"] < -65 * 12  # charges come on top
    assert state["trades"][0]["name"] == "Nifty 50"


def test_the_index_cannot_change_while_holding(tmp_path):
    m = TwoIndexes(tmp_path)
    m.walk(8, 0, SPOT)
    m.act(type="buy", side="call", strike=25_400.0, price=155.0, lots=1)
    with pytest.raises(CollectorError, match="before changing the index"):
        m.act(type="index", value="BANKNIFTY")
    m.nifty_spot -= 60
    state = m.tick(m.time + 0.1, m.spot)
    assert state["index"]["id"] == "NIFTY" and state["sides"]["call"]["status"] == "SELL"
    again = Desk([m.board, m.nifty], True, m.file)  # after a restart too
    assert again.index == "NIFTY"


def test_a_loss_in_one_index_counts_in_the_other(tmp_path):
    m = TwoIndexes(tmp_path, capital=20_000)
    m.walk(8, 0, SPOT)
    for _ in range(2):
        m.act(type="buy", side="call", strike=25_400.0, price=155.0, lots=1)
        state = m.act(type="sell", price=137.0)
    result = state["day"]["result"]
    assert result < -2000
    state = m.act(type="index", value="BANKNIFTY")
    assert state["day"]["result"] == result and state["day"]["line"] is None
    assert len(state["trades"]) == 2
    assert "loss limit" in state["sides"]["call"]["why"]


@pytest.mark.parametrize(
    "action",
    [
        {"type": "sell", "price": 10},
        {"type": "buy", "side": "call", "strike": 1.0, "price": 10, "lots": 1},
        {"type": "buy", "side": "call", "strike": 63_300.0, "price": -1, "lots": 1},
        {"type": "buy", "side": "call", "strike": 63_300.0, "price": 10, "lots": 0.5},
        {"type": "capital", "value": "lots"},
        {},
    ],
)
def test_nonsense_is_refused(tmp_path, action):
    m, _ = rising(tmp_path)
    with pytest.raises(CollectorError):
        m.act(**action)
    assert m.desk.position is None and not m.desk.trades


def test_from_the_feed_to_the_window(tmp_path):
    asyncio.run(_from_the_feed_to_the_window(tmp_path))


async def _from_the_feed_to_the_window(tmp_path):
    today = market.now().date()
    async with FakeUpstox(today).running() as fake:
        api = UpstoxApi(TOKEN, fake.url, f"{fake.url}/NSE.json.gz")
        rows, session = await api.instruments(), fake_session(60)
        universes = [Universe(rows, today, RecorderConfig(), i) for i in INDEXES.values()]
        boards = []
        for universe in universes:
            options = [c for c in universe.contracts if c.kind != "FUT"]
            boards.append(Board(session, options, Settings(index=universe.index)))
            # This server has no earlier prices, which must not matter.
            await earlier_today(api, boards[-1])
        desk = Desk(boards, True, tmp_path / "day.json")
        ready = asyncio.get_running_loop().create_future()
        port = 8779
        tasks = [
            asyncio.create_task(Feed(api, universes, boards).run()),
            asyncio.create_task(Screen(desk, port=port).run(ready.set_result)),
        ]
        try:
            url = await ready
            async with httpx.AsyncClient() as client:
                for path in (
                    "/",
                    "/view.js",
                    "/view.css",
                    "/link.js",
                    "/live.js",
                    "/chart",
                    "/scalp",
                    "/scalp.js",
                    "/scalp.css",
                    "/scalp-chart",
                    "/parts.js",
                    "/scanner",
                    "/scanner.js",
                    "/scanner.css",
                    "/klinecharts.js",
                ):
                    assert (await client.get(url + path)).status_code == 200
                assert (await client.get(url + "/../desk.py")).status_code == 404
            live = f"ws://127.0.0.1:{port}/live"
            with pytest.raises(websockets.InvalidStatus):
                await websockets.connect(live, origin="https://example.com")
            async with asyncio.timeout(10), websockets.connect(live, origin=url) as window:
                state = json.loads(await window.recv())
                while not (state["index"]["price"] and state["sides"]["call"]["price"]):
                    state = json.loads(await window.recv())
                assert state["index"]["id"] == "NIFTY"
                assert state["index"]["price"] == NIFTY_SPOT
                await window.send(json.dumps({"type": "index", "value": "BANKNIFTY"}))
                while not (state["index"]["id"] == "BANKNIFTY" and state["sides"]["call"]["price"]):
                    state = json.loads(await window.recv())
                assert state["index"]["price"] == FAKE_SPOT
                strike = state["sides"]["call"]["strike"]
                buy = {"type": "buy", "side": "call", "strike": strike, "price": 901, "lots": 1}
                await window.send(json.dumps(buy))
                while not state.get("position"):
                    state = json.loads(await window.recv())
                assert state["position"]["bid"] == 900
                await window.send(json.dumps(buy))
                while "problem" not in state:
                    state = json.loads(await window.recv())
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


def test_a_sleeping_page_keeps_its_line_and_gets_no_pile_of_old_prices(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "REFRESH_SECONDS", 0.001)
    asyncio.run(_a_sleeping_page(tmp_path))


async def _a_sleeping_page(tmp_path):
    screen = Screen(Desk([Market(tmp_path).board], True, tmp_path / "day.json"), port=8798)
    sent = 0

    def state(path):
        nonlocal sent
        sent += 1
        return json.dumps({"n": sent, "filling": "x" * 200_000})

    screen._state = state
    ready = asyncio.get_running_loop().create_future()
    task = asyncio.create_task(screen.run(ready.set_result))
    try:
        url = await ready
        live = "ws://127.0.0.1:8798/live"
        line_open = websockets.connect(live, origin=url, compression=None)
        async with asyncio.timeout(20), line_open as page:
            page.transport.pause_reading()
            await asyncio.sleep(1)
            (line,) = screen._windows["/live"]
            assert line.ping_interval is None  # so it is never cut off for being slow to answer
            waiting = line.transport.get_write_buffer_size()
            assert 0 < waiting < 1_000_000
            asleep = sent
            page.transport.resume_reading()
            while json.loads(await page.recv())["n"] <= asleep:
                pass
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
