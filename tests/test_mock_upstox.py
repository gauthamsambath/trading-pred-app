import asyncio
import json
import math
from datetime import date, timedelta

import duckdb
import httpx
import numpy as np
import pytest
import websockets

from collector import cli, config, market
from collector.config import MOCK_TOKEN, CollectorError, Config, RecorderConfig
from collector.indexes import BANKNIFTY, INDEXES, NIFTY
from collector.storage import LiveStore
from collector.upstox import api as api_module
from collector.upstox import recorder as recorder_module
from collector.upstox.instruments import Universe
from collector.upstox.proto import MarketDataFeedV3_pb2 as pb
from collector.upstox.recorder import subscribe_message
from engine import pricing
from engine.sources import RealSource
from mock_upstox.contracts import SHARES, contracts_for, file_rows
from mock_upstox.hours import OpenNow, RealHours
from mock_upstox.server import MockUpstox
from mock_upstox.simulator import START_PRICES, Simulator, value_option

MORNING = market.at(date(2026, 12, 21), 9, 15)
INDEX_KEY = BANKNIFTY.key
BANK_NIFTY, START_PRICE = BANKNIFTY.key, START_PRICES["BANKNIFTY"]
HEADERS = {"Authorization": f"Bearer {MOCK_TOKEN}"}


def play(simulator, minutes, start=MORNING, seconds=20.0):
    now = start
    for _ in range(int(minutes * 60 / seconds)):
        now += timedelta(seconds=seconds)
        simulator.step(now, seconds)
    return now


def with_server(work, hours=None, **options):
    async def scenario():
        server = MockUpstox(hours or OpenNow(market.now()), seed=1, step_seconds=0.1, **options)
        async with server.running(), httpx.AsyncClient(base_url=server.url) as web:
            return await work(server, web)

    return asyncio.run(scenario())


async def open_feed(web):
    reply = await web.get("/v3/feed/market-data-feed/authorize", headers=HEADERS)
    return reply.json()["data"]["authorized_redirect_uri"]


def request(method, keys, mode="full"):
    body = {"guid": "x", "method": method, "data": {"mode": mode, "instrumentKeys": keys}}
    return json.dumps(body).encode()


async def read(socket):
    return pb.FeedResponse.FromString(await asyncio.wait_for(socket.recv(), 5))


# Prices


def test_option_values_match_the_training_engine():
    for call in (True, False):
        for strike in (60_000, 63_400, 67_000):
            ours = value_option(call, 63_400, strike, 5 / 365, 0.17)
            side = pricing.CALL if call else pricing.PUT
            assert ours.price == pytest.approx(
                float(pricing.price(side, 63_400, strike, 5 / 365, 0.17)), abs=1e-6
            )
            assert ours.delta == pytest.approx(
                float(pricing.delta(side, 63_400, strike, 5 / 365, 0.17))
            )
            assert ours.theta / 24 == pytest.approx(
                -float(pricing.theta_per_hour(63_400, strike, 5 / 365, 0.17))
            )


def test_prices_fit_together():
    simulator = Simulator(MORNING, seed=3)
    play(simulator, 30)
    options = [q for q in simulator.quotes.values() if q.contract.kind in ("CE", "PE")]
    assert len(options) == 3 * 181 * 2 + 5 * 121 * 2
    for quote in simulator.quotes.values():
        if quote.contract.kind == "INDEX":
            continue
        assert quote.asks[0][0] > (quote.bids[0][0] if quote.bids else 0)
        asks = [price for price, _ in quote.asks]
        assert asks == sorted(asks)
        steps = np.array(asks) / quote.contract.tick
        assert np.allclose(steps, steps.round())
    for index, lot_size in ((BANKNIFTY, 30), (NIFTY, 65)):
        call, put = simulator.in_the_money(index, "CE"), simulator.in_the_money(index, "PE")
        spot = simulator.quotes[index.key].price
        assert call.contract.strike < spot < put.contract.strike
        assert put.contract.strike - call.contract.strike == index.step
        assert call.price > spot - call.contract.strike
        assert call.volume > 0 and call.volume % lot_size == 0


def test_same_seed_gives_the_same_day():
    first, second = Simulator(MORNING, seed=7), Simulator(MORNING, seed=7)
    play(first, 5), play(second, 5)
    assert {k: q.price for k, q in first.quotes.items()} == {
        k: q.price for k, q in second.quotes.items()
    }


def test_moods_and_jumps_move_the_right_options():
    def after(mood):
        simulator = Simulator(MORNING, seed=5)
        call, put = simulator.in_the_money(BANKNIFTY, "CE"), simulator.in_the_money(BANKNIFTY, "PE")
        before = call.price, put.price
        simulator.mood = mood
        play(simulator, 90)
        return call.price - before[0], put.price - before[1]

    call, put = after("rising")
    assert call > 100 and put < -100
    call, put = after("falling")
    assert call < -100 and put > 100

    simulator = Simulator(MORNING, seed=5)
    simulator.jump(-1)
    simulator.step(MORNING + timedelta(seconds=1), 0.5)
    assert simulator.quotes[BANK_NIFTY].price == pytest.approx(START_PRICE * 0.99, rel=0.001)


def test_index_moves_about_as_much_as_its_volatility_says():
    simulator = Simulator(MORNING, seed=11)
    prices = [list(simulator._spots.values())]
    simulator._update = lambda *_: set()
    for _ in range(20_000):
        simulator.step(MORNING, 60)
        prices.append(list(simulator._spots.values()))
    moves = np.diff(np.log(prices), axis=0)
    nifty, bank = moves.std(axis=0) * math.sqrt(252 * 375)
    assert 0.10 < nifty < 0.21  # India VIX is near 14
    assert bank / nifty == pytest.approx(1.2, abs=0.05)
    assert np.corrcoef(moves.T)[0, 1] == pytest.approx(0.85, abs=0.03)


def test_new_day_keeps_yesterdays_close_and_replaces_expired_contracts():
    evening = market.at(date(2026, 12, 29), 23, 58)  # an expiry day
    simulator = Simulator(evening, seed=2)
    old_expiry = simulator.in_the_money(BANKNIFTY, "CE").contract.expiry
    play(simulator, 1, evening)
    close = simulator.quotes[BANK_NIFTY].price
    simulator.start_day(market.at(date(2026, 12, 30), 0, 0))
    assert old_expiry == date(2026, 12, 29)
    assert simulator.quotes[BANK_NIFTY].previous_close == close
    assert simulator.quotes[BANK_NIFTY].bars() == []
    assert simulator.in_the_money(BANKNIFTY, "CE").contract.expiry == date(2027, 1, 25)


# Contract file and hours


def test_recorder_understands_the_contract_file():
    day = MORNING.date()
    rows = file_rows(contracts_for(day, START_PRICES))
    assert len({row["instrument_key"] for row in rows}) == len(rows)
    nifty, universe = (Universe(rows, day, RecorderConfig(), i) for i in INDEXES.values())
    assert universe.missing_stocks == nifty.missing_stocks == []
    assert nifty.lot_size == 65
    weeks = ["2026-12-22", "2026-12-29", "2027-01-05", "2027-01-12", "2027-01-25"]
    assert [str(e) for e in nifty.expiries] == weeks
    assert nifty.trading_expiry == date(2026, 12, 22)
    assert nifty.future.expiry == date(2026, 12, 29)
    # On expiry day the next contract is the one to trade, so it is recorded as widely.
    expiry_day = Universe(rows, date(2026, 12, 22), RecorderConfig(), NIFTY)
    assert expiry_day.trading_expiry == date(2026, 12, 29)
    assert len(expiry_day.options_around(START_PRICES["NIFTY"])) == (41 + 41) * 2
    assert universe.lot_size == 30
    assert [str(e) for e in universe.expiries] == ["2026-12-29", "2027-01-25", "2027-02-23"]
    assert len(universe.options_around(START_PRICE)) == (41 + 11) * 2


def test_opening_hours():
    evening = market.at(date(2026, 12, 26), 20, 0)  # a Saturday
    today = OpenNow(evening).session(evening.date())
    assert (today.start, today.end) == (evening, market.at(evening.date(), 23, 59))
    tomorrow = OpenNow(evening).session(date(2026, 12, 27))
    assert tomorrow.start == market.at(date(2026, 12, 27), 0, 0)
    short = OpenNow(evening, minutes=10)
    assert short.session(evening.date()).end == evening + timedelta(minutes=10)
    assert short.session(date(2026, 12, 27)) is None

    assert RealHours().session(evening.date()) is None
    weekday = RealHours().session(date(2026, 12, 28))
    assert f"{weekday.end:%H:%M} {weekday.cash_end:%H:%M}" == "15:45 15:30"


# Server


def test_wrong_token_and_unknown_addresses_are_refused():
    async def work(server, web):
        path = "/v3/feed/market-data-feed/authorize"
        assert (await web.get(path)).status_code == 401
        reply = await web.get(path, headers={"Authorization": "Bearer a-real-token"})
        assert reply.status_code == 401
        assert reply.json()["status"] == "error"
        assert (await web.get("/v2/nothing", headers=HEADERS)).status_code == 404
        order = await web.post("/v2/order/place", headers=HEADERS, json={})
        assert order.status_code == 405

    with_server(work)


def test_feed_address_works_once_and_two_connections_are_allowed():
    async def work(server, web):
        address = await open_feed(web)
        async with websockets.connect(address), websockets.connect(await open_feed(web)):
            for refused in (address, await open_feed(web)):
                with pytest.raises(websockets.InvalidStatus):
                    await websockets.connect(refused)

    with_server(work)


def test_feed_order_modes_and_unsubscribe():
    async def work(server, web):
        option = server.simulator.in_the_money(BANKNIFTY, "CE").contract.key
        async with websockets.connect(await open_feed(web), max_size=None) as socket:
            first = await read(socket)
            assert first.type == pb.market_info
            assert first.marketInfo.segmentStatus["NSE_FO"] == pb.NORMAL_OPEN

            await socket.send(request("sub", [option]).decode())  # text is ignored
            await socket.send(b"[1]")
            await socket.send(request("sub", [option, INDEX_KEY, "NSE_FO|nothing"]))
            snapshot = await read(socket)
            assert snapshot.type == pb.initial_feed
            assert set(snapshot.feeds) == {option, INDEX_KEY}
            body = snapshot.feeds[option].fullFeed.marketFF
            assert len(body.marketLevel.bidAskQuote) == 5
            assert 0.05 < body.iv < 1 and 0.4 < body.optionGreeks.delta < 1
            assert snapshot.feeds[INDEX_KEY].fullFeed.WhichOneof("FullFeedUnion") == "indexFF"
            assert (await read(socket)).type == pb.live_feed

            await socket.send(request("change_mode", [option], "ltpc"))
            while (message := await read(socket)).type != pb.initial_feed:
                pass
            assert message.feeds[option].WhichOneof("FeedUnion") == "ltpc"

            await socket.send(request("unsub", [option]))
            await asyncio.sleep(0.5)
            await socket.send(request("sub", [INDEX_KEY]))
            while (await read(socket)).type != pb.initial_feed:
                pass
            for _ in range(5):
                assert set((await read(socket)).feeds) == {INDEX_KEY}

    with_server(work)


def test_quotes_candles_and_controls():
    async def work(server, web):
        await asyncio.sleep(0.5)
        reply = await web.get(
            "/v3/market-quote/ltp", params={"instrument_key": INDEX_KEY}, headers=HEADERS
        )
        (quote,) = reply.json()["data"].values()
        assert quote["instrument_token"] == INDEX_KEY
        reply = await web.get(
            "/v3/historical-candle/intraday/NSE_INDEX%7CNifty%20Bank/minutes/1", headers=HEADERS
        )
        moment, start, high, low, close, _, _ = reply.json()["data"]["candles"][0]
        assert moment.endswith("+05:30")
        assert low <= min(start, close) and high >= max(start, close)

        before = (await web.get("/mock/status")).json()
        after = await web.post("/mock/control", json={"mood": "calm", "jump_percent": 2})
        assert after.json()["mood"] == "calm"
        await asyncio.sleep(0.4)
        assert (await web.get("/mock/status")).json()["indexes"]["NIFTY"]["price"] > (
            before["indexes"]["NIFTY"]["price"] * 1.015
        )
        for bad in ({"mood": "angry"}, {"jump_percent": 50}, {"quiet_seconds": -1}):
            assert (await web.post("/mock/control", json=bad)).status_code == 400
        assert "invented" in (await web.get("/")).text

    with_server(work)


def test_candles_group_minutes_and_come_newest_first():
    server = MockUpstox(RealHours(), seed=1, clock=lambda: MORNING)
    play(server.simulator, 12)
    single = server._candles(BANK_NIFTY, "minutes", 1)
    five = server._candles(BANK_NIFTY, "minutes", 5)
    assert [row[0][11:16] for row in five] == ["09:25", "09:20", "09:15"]
    oldest = single[-5:]
    assert five[-1][1:5] == [
        oldest[-1][1], max(r[2] for r in oldest), min(r[3] for r in oldest), oldest[0][4]
    ]  # fmt: skip


def test_market_closes_and_shares_stop_first():
    clock = [market.at(date(2026, 12, 21), 15, 29)]
    server = MockUpstox(RealHours(), seed=1, clock=lambda: clock[0])
    call = server.simulator.in_the_money(BANKNIFTY, "CE")
    index = server.simulator.quotes[BANK_NIFTY]

    def prices_after(hour, minute):
        clock[0] = market.at(date(2026, 12, 21), hour, minute)
        before = index.price, call.bids
        for _ in range(20):
            server._tick()
        return index.price != before[0], call.bids != before[1]

    assert prices_after(15, 29) == (True, True)
    assert prices_after(15, 44) == (False, True)
    assert prices_after(15, 46) == (False, False)


# The switch, and the recorder working against the server


def test_environment_variable_chooses_the_source(monkeypatch, tmp_path):
    (tmp_path / "secrets.toml").write_text('[upstox]\nanalytics_token = "real-one"\n')
    monkeypatch.delenv("UPSTOX_SOURCE", raising=False)
    real = config.load(tmp_path)
    assert not real.mock
    assert api_module.open_upstox(real)._headers["Authorization"] == "Bearer real-one"

    monkeypatch.setenv("UPSTOX_SOURCE", "Mock")
    mock = config.load(tmp_path)
    api = api_module.open_upstox(mock)
    assert "real-one" not in str(vars(api))
    assert api._api_url == "http://127.0.0.1:8765"
    assert mock.live_dir != real.live_dir

    monkeypatch.setenv("UPSTOX_SOURCE", "dummy")
    with pytest.raises(CollectorError, match="UPSTOX_SOURCE"):
        config.load(tmp_path)


def test_clear_message_when_the_practice_market_is_not_running(monkeypatch, tmp_path):
    monkeypatch.setattr(api_module, "MOCK_URL", "http://127.0.0.1:9")
    with pytest.raises(CollectorError, match="practice-market.bat"):
        asyncio.run(cli.record(Config(tmp_path, mock=True)))


def test_recorder_saves_a_practice_day_away_from_real_data(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(recorder_module, "SAVE_AFTER_CLOSE", timedelta(seconds=0.2))
    settings = Config(tmp_path, RecorderConfig(flush_seconds=1), mock=True)

    async def work(server, web):
        monkeypatch.setattr(api_module, "MOCK_URL", server.url)
        recording = asyncio.create_task(cli.record(settings))
        await asyncio.sleep(3)
        await web.post("/mock/control", json={"drop_connections": True})
        await recording

    now = market.now()
    with_server(work, OpenNow(now, minutes=0.13))
    assert "complete, no gaps" in (out := capsys.readouterr().out), out
    assert "dropped 1 time" in out
    store = LiveStore(settings.live_dir, now.date())
    with duckdb.connect() as db:
        db.from_parquet(store.files()).create_view("ticks")
        found = db.execute(
            "SELECT count(DISTINCT key), count(DISTINCT price) FILTER (key = ?), "
            "min(ask_price_1 - bid_price_1) FROM ticks", [INDEX_KEY]
        ).fetchone()  # fmt: skip
    assert found[0] >= 2 * 104 + len(SHARES)
    assert found[1] > 10
    assert found[2] > 0
    assert not (tmp_path / "data" / "live").exists()
    assert RealSource(tmp_path / "data", BANKNIFTY).items() == []


def test_subscribe_message_of_the_recorder_is_accepted():
    async def work(server, web):
        async with websockets.connect(await open_feed(web), max_size=None) as socket:
            await socket.send(subscribe_message([INDEX_KEY]))
            while INDEX_KEY not in (await read(socket)).feeds:
                pass

    with_server(work)
