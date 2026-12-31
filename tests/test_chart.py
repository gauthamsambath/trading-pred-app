"""The price chart: its candles, its past days, and its indicators."""

import asyncio
import json
import math
import random
import shutil
import subprocess
from datetime import date, timedelta
from pathlib import Path

import httpx
import pytest
import websockets
from test_display import DAY, SPOT, START, Market, moment

from collector import market
from collector.indexes import BANKNIFTY, VIX_KEY
from display.candles import Candles, ms
from display.chart import Chart
from display.server import Screen
from mock_upstox import past

WEB = Path(__file__).parents[1] / "src" / "display" / "web"


class FakeApi:
    """One candle a day, at the open, and today's first three minutes."""

    def __init__(self, broken=False):
        self.asked, self.broken = [], broken

    async def candles(self, key, unit, first, last):
        self.asked.append((unit, first, last))
        if self.broken:
            raise httpx.ConnectError("offline")
        days = [first + timedelta(days=n) for n in range((last - first).days + 1)]
        # Newest first, and with a row that belongs to a later day.
        days = [last + timedelta(days=1), *reversed(days)]
        return [(market.at(d, 9, 15), 10.0, 12.0, 9.0, 11.0, 5.0) for d in days]

    async def candles_today(self, key):
        return [(moment(n), 100.0, 300.0 + n, 50.0, 200.0, 7.0) for n in range(3)]


def bars(chart, now, **query):
    return asyncio.run(chart.bars(query, now))


def test_prices_become_one_minute_candles():
    candles = Candles(market.session_for(DAY))
    for seconds, price, traded in ((1, 10, 5), (20, 12, 8), (40, 9, 8), (59, 11, 20), (60, 13, 21)):
        candles.add("X", START + timedelta(seconds=seconds), price, traded)
    candles.add("X", START - timedelta(seconds=1), 99)
    first = ms(START)
    assert candles.bars("X") == [(first, 10, 12, 9, 11, 20), (first + 60_000, 13, 13, 13, 13, 1)]


def test_volume_before_the_app_was_opened_is_not_put_in_one_candle():
    candles = Candles(market.session_for(DAY))
    candles.add("X", moment(30), 10, 1_000_000)
    candles.add("X", moment(30.5), 10, 1_000_065)
    assert candles.bars("X")[0][5] == 65


def test_upstox_candles_fill_what_was_missed():
    candles = Candles(market.session_for(DAY))
    candles.add("X", moment(2.6), 500, None)
    rows = [(ms(moment(n)), 100, 300, 50, 200, 7) for n in range(4)]
    candles.fill("X", rows, moment(2.7))
    # Finished minutes are Upstox's. The running one keeps the newest price from here.
    assert [bar[1:5] for bar in candles.bars("X")] == [(100, 300, 50, 200)] * 2 + [
        (100, 500, 50, 500)
    ]


def test_pages_go_back_in_time_without_overlap(tmp_path):
    m, api = Market(tmp_path), FakeApi()
    m.tick(2.5, SPOT)
    chart = Chart(m.desk, "Test", api)
    newest = bars(chart, moment(2.5), symbol="BANKNIFTY")
    times = [bar[0] for bar in newest["bars"]]
    assert times == sorted(set(times)) and times[-1] == ms(moment(2)) and newest["more"]
    assert newest["bars"][-1][4] == SPOT  # the live price, not Upstox's older one
    first = market.from_ms(times[0]).date()
    older = bars(chart, moment(2.5), symbol="BANKNIFTY", before=str(first))
    assert older["bars"][-1][0] < times[0]
    assert market.from_ms(older["bars"][-1][0]).date() == first - timedelta(days=1)
    asked = len(api.asked)
    bars(chart, moment(2.6), symbol="BANKNIFTY", before=str(first))
    assert len(api.asked) == asked  # kept from the first time
    assert all((last - start).days < 28 for _, start, last in api.asked)
    daily = bars(chart, moment(2.5), symbol="BANKNIFTY", unit="day")
    assert daily["bars"][-1][0] == ms(market.at(DAY, 0, 0)) and not daily["more"]
    assert daily["bars"][-1][2] == SPOT


def test_the_chart_works_without_its_past(tmp_path):
    m = Market(tmp_path)
    m.tick(1, SPOT)
    page = bars(Chart(m.desk, "Test", FakeApi(broken=True)), moment(1), symbol="BANKNIFTY")
    assert len(page["bars"]) >= 1 and "not complete" in page["problem"] and not page["more"]
    chart = Chart(m.desk, "Test", None)
    for query in ({"symbol": "GOLD"}, {}, {"symbol": "BANKNIFTY-call-1"}, {"symbol": "NIFTY-x"},
                  {"symbol": "BANKNIFTY", "before": "2030-01-01"},
                  {"symbol": "BANKNIFTY", "unit": "year"}):  # fmt: skip
        page = bars(chart, moment(1), **query)
        assert page["problem"] and not page["bars"]
        json.dumps(chart.snapshot(moment(1), query.get("symbol", "")), allow_nan=False)


def test_trades_show_on_the_index_and_on_the_option(tmp_path):
    m = Market(tmp_path)
    m.walk(8, 0, SPOT)
    m.act(type="buy", side="call", strike=63_300.0, price=825.0, lots=1)
    chart, now = Chart(m.desk, "Test", None), moment(8)
    index = chart.snapshot(now, "BANKNIFTY")
    assert [(x["kind"], x["price"]) for x in index["marks"]] == [("buy", SPOT)]
    assert index["levels"] is None and not index["volume"]
    option = chart.snapshot(now, "BANKNIFTY-call-63300")
    assert option["marks"][0]["price"] == 825 and option["marks"][0]["ms"] == ms(now)
    assert option["levels"] == {"stop": 795.0, "entry": 825.0, "target": 870.0}
    assert chart.snapshot(now, "BANKNIFTY-put-63300")["marks"] == []
    assert chart.snapshot(now, "INDIAVIX")["marks"] == []
    m.act(type="sell", price=850.0)
    option = chart.snapshot(now, "BANKNIFTY-call-63300")
    assert [x["kind"] for x in option["marks"]] == ["buy", "sell"] and option["levels"] is None


def test_the_window_gets_past_and_live_candles(tmp_path):
    async def work():
        m = Market(tmp_path)
        m.tick(1, SPOT)
        screen = Screen(m.desk, port=8778, clock=lambda: moment(1), chart=Chart(m.desk, "T", None))
        ready = asyncio.get_running_loop().create_future()
        task = asyncio.create_task(screen.run(ready.set_result))
        try:
            url = await ready
            async with httpx.AsyncClient() as client:
                page = (await client.get(f"{url}/chart/bars?symbol=BANKNIFTY")).json()
            address = "ws://127.0.0.1:8778/chart/live?symbol="
            with pytest.raises(websockets.InvalidStatus):
                await websockets.connect(address + "BANKNIFTY", origin="https://example.com")
            async with (
                websockets.connect(address + "BANKNIFTY", origin=url) as index,
                websockets.connect(address + "INDIAVIX", origin=url) as vix,
            ):
                await vix.send("nonsense")
                one, two = json.loads(await index.recv()), json.loads(await vix.recv())
            assert one["minutes"] == page["bars"] and one["id"] == page["id"]
            assert (one["name"], two["name"]) == ("Bank Nifty", "India VIX")
            assert two["minutes"][-1][4] == 13
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(work())


def test_the_small_chart_knows_when_a_big_one_is_open(tmp_path):
    async def work():
        m = Market(tmp_path)
        m.tick(1, SPOT)
        screen = Screen(m.desk, port=8797, clock=lambda: moment(1), chart=Chart(m.desk, "T", None))
        ready = asyncio.get_running_loop().create_future()
        task = asyncio.create_task(screen.run(ready.set_result))
        try:
            url = await ready
            address = "ws://127.0.0.1:8797/chart/live?symbol="

            async def until(socket, big):
                async with asyncio.timeout(5):
                    while json.loads(await socket.recv())["big"] is not big:
                        pass

            async with (
                websockets.connect(address + "BANKNIFTY", origin=url) as small,
                websockets.connect(address + "INDIAVIX", origin=url),
            ):
                assert json.loads(await small.recv())["big"] is False
                one = await websockets.connect(address + "INDIAVIX&big=1", origin=url)
                two = await websockets.connect(address + "BANKNIFTY&big=1", origin=url)
                await until(small, True)
                await one.close()
                assert json.loads(await small.recv())["big"] is True
                two.transport.abort()  # a crashed tab does not say goodbye
                await until(small, False)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(work())


def test_the_practice_market_has_a_past_that_fits_together():
    today = date(2026, 12, 30)
    ask = (BANKNIFTY.key, "INDEX", 1, 63_000.0, today)
    minutes = past.candles(*ask, date(2026, 12, 7), date(2026, 12, 29), daily=False)
    days = past.candles(*ask, date(2026, 12, 7), date(2026, 12, 29), daily=True)
    assert minutes[0][4] == days[0][4] == 63_000.0
    assert [row[0] for row in minutes] == sorted((row[0] for row in minutes), reverse=True)
    assert len(minutes) == 375 * len(days)
    assert all(low <= min(o, c) <= max(o, c) <= high for _, o, high, low, c, *_ in minutes)
    part = past.candles(*ask, date(2026, 12, 8), date(2026, 12, 9), daily=False)
    assert part == [row for row in minutes if row[0][:10] in ("2026-12-08", "2026-12-09")]
    vix = past.candles(VIX_KEY, "INDEX", 1, 13.0, today, today - timedelta(days=5), today, True)
    assert vix[0][4] == 13.0


# Indicators. They are written in JavaScript, so this needs Node, which the GitHub checks have.


def formulas(script: str):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed")
    code = f"const F = require({json.dumps(str(WEB / 'indicators.js'))}); {script}"
    # Through its input, because Windows limits the length of a command.
    done = subprocess.run([node, "-"], input=code, capture_output=True, text=True, check=True)
    return json.loads(done.stdout)


def test_rsi_matches_the_published_example():
    # The worked example in StockCharts' ChartSchool, with prices rounded to two decimals.
    closes = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03,
              45.61, 46.28, 46.28, 46.00, 46.03, 46.41, 46.22, 45.64]  # fmt: skip
    found = formulas(
        f"const b = {closes}.map((close) => ({{ close }}));"
        "console.log(JSON.stringify(F.rsi(b, 14)))"
    )
    assert found[:14] == [None] * 14
    assert found[14:] == pytest.approx([70.53, 66.32, 66.55, 69.41, 66.36, 57.97], abs=0.15)


def test_indicators_keep_their_basic_promises():
    dice, price, rows = random.Random(4), 100.0, []
    for n in range(400):
        close = price * math.exp(dice.gauss(0, 0.004))
        high, low = max(price, close) + dice.random() / 5, min(price, close) - dice.random() / 5
        day = START + timedelta(days=n // 100, minutes=n % 100)
        rows.append({"timestamp": ms(day), "open": price, "high": high, "low": low,
                     "close": close, "volume": 0 if n < 3 else dice.randint(1, 50)})  # fmt: skip
        price = close
    found = formulas(
        f"const b = {json.dumps(rows)};"
        "console.log(JSON.stringify({ sar: F.sar(b, 0.02, 0.02, 0.2),"
        "trend: F.supertrend(b, 10, 3), vwap: F.vwap(b), pivots: F.pivots(b),"
        "macd: F.macd(b, 12, 26, 9),"
        "stoch: F.stochastic(b, 14, 3, 3), adx: F.adx(b, 14), atr: F.atr(b, 14) }))"
    )
    for row, sar, trend in zip(rows[20:], found["sar"][20:], found["trend"][20:], strict=True):
        assert sar <= row["low"] or sar >= row["high"]
        assert trend["up"] <= row["close"] if "up" in trend else trend["down"] >= row["close"]
    assert found["vwap"][:3] == [None] * 3
    start = rows[100]
    assert found["vwap"][100] == pytest.approx((start["high"] + start["low"] + start["close"]) / 3)
    before = rows[:100]
    pivot = (
        max(r["high"] for r in before) + min(r["low"] for r in before) + before[-1]["close"]
    ) / 3
    assert found["pivots"][50] == {} and found["pivots"][150]["p"] == pytest.approx(pivot)
    gap = found["macd"]["line"][-1] - found["macd"]["signal"][-1]
    assert found["macd"]["gap"][-1] == pytest.approx(gap)
    assert all(0 <= v <= 100 for name in ("k", "d") for v in found["stoch"][name][20:])
    assert all(0 <= v <= 100 for v in found["adx"]["adx"][30:]) and found["atr"][-1] > 0
