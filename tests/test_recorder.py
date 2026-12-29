import asyncio
import logging
from datetime import timedelta

import duckdb
import pytest
from fakes import NIFTY_SPOT, SPOT, TOKEN, FakeUpstox, fake_session

from collector import cli, market
from collector.config import Config, RecorderConfig
from collector.dayreport import check_day
from collector.indexes import BANKNIFTY, NIFTY
from collector.storage import LiveStore
from collector.upstox import recorder as recorder_module
from collector.upstox.api import UpstoxApi, UpstoxAuthError
from collector.upstox.recorder import Recorder


@pytest.fixture(autouse=True)
def short_close(monkeypatch):
    monkeypatch.setattr(recorder_module, "SAVE_AFTER_CLOSE", timedelta(seconds=0.2))


def record(tmp_path, seconds, stale_seconds=1.0, token=TOKEN, change=None, **behaviour):
    config = Config(
        tmp_path,
        RecorderConfig(flush_seconds=0.5, stale_seconds=stale_seconds),
    )
    session = fake_session(seconds)
    fake = FakeUpstox(session.day)
    for name, value in behaviour.items():
        setattr(fake, name, value)
    store = LiveStore(config.live_dir, session.day)

    async def scenario():
        async with fake.running():
            api = UpstoxApi(token, fake.url, f"{fake.url}/NSE.json.gz")
            universes = cli.universes_from(await api.instruments(), config, session.day)
            recorder = Recorder(api, config, list(universes.values()), store, session)
            work = asyncio.create_task(recorder.run())
            if change:
                await asyncio.sleep(seconds / 2)
                change(fake)
            await work
            return recorder

    recorder = asyncio.run(scenario())
    return fake, store, session, recorder


def query(store, sql):
    with duckdb.connect() as db:
        db.from_parquet(store.files()).create_view("ticks")
        return db.execute(sql).fetchall()


def test_records_every_tick_and_merges_the_day(tmp_path):
    fake, store, session, recorder = record(tmp_path, seconds=3)
    in_parts = query(store, "SELECT count(*) FROM ticks")[0][0]
    assert in_parts == recorder.ticks
    assert len(store.files()) > 2
    assert store.finish() == recorder.ticks
    assert store.files() == [str(store.day_file)]
    assert not store.parts_dir.exists()

    # 41 near strikes and 11 next strikes, two sides each, in both indexes, plus the
    # two indexes, two futures, VIX and share.
    assert len(fake.subscribed[0]) == 2 * (41 + 11) * 2 + 6
    row = query(
        store,
        "SELECT DISTINCT price, open_interest, iv, delta, bid_price_1, ask_price_5, "
        "bid_quantity_2, gamma FROM ticks WHERE kind = 'CE'",
    )
    assert row == [(900.5, 45_000, 0.13, 0.52, 900, 905, 60, 0)]
    index = query(
        store, f"SELECT DISTINCT price, volume, iv FROM ticks WHERE key = '{BANKNIFTY.key}'"
    )
    assert index == [(SPOT, None, None)]
    nifty = query(
        store,
        "SELECT min(symbol), max(symbol), min(price) FILTER (kind = 'INDEX') FROM ticks "
        f"WHERE key = '{NIFTY.key}' OR (kind = 'CE' AND symbol LIKE 'NIFTY %')",
    )[0]
    assert nifty[0].startswith("NIFTY 24400 CE") and nifty[2] == NIFTY_SPOT
    assert check_day(store, session).complete


def test_dropped_connection_reconnects_and_subscribes_again(tmp_path):
    fake, store, session, _ = record(tmp_path, seconds=4, drop_after=1.0)
    assert fake.connections == 2
    assert fake.feed_calls == 2  # the feed address works once, so a new one is needed
    assert fake.subscribed[1] == fake.subscribed[0]
    assert check_day(store, session).disconnects == 1


def test_silent_connection_is_replaced(tmp_path):
    fake, store, session, _ = record(tmp_path, seconds=5, silent_after=1.0)
    assert fake.connections == 2
    dropped = [e for e in store.events() if e["event"] == "disconnected"]
    assert dropped[0]["reason"] == "no data arrived"


def test_new_strikes_are_added_when_the_index_moves(tmp_path):
    def jump(fake):
        fake.spot += 1000

    fake, store, _, _ = record(tmp_path, seconds=3, change=jump)
    strikes = query(
        store,
        "SELECT min(symbol), max(symbol) FROM ticks WHERE kind = 'CE' AND symbol LIKE 'BANK%'",
    )[0]
    assert strikes[0].startswith("BANKNIFTY 61400 CE")
    assert strikes[1].startswith("BANKNIFTY 66400 CE")
    assert fake.connections == 1


def test_wrong_token_stops_with_a_clear_message(tmp_path):
    with pytest.raises(UpstoxAuthError, match="Analytics Token"):
        record(tmp_path, seconds=3, token="wrong")


def test_failed_save_keeps_ticks_for_the_next_one(tmp_path, monkeypatch):
    original, calls = LiveStore.write_part, []

    def fail_once(self, rows):
        calls.append(len(rows))
        if len(calls) == 2:
            raise OSError("disk full")
        original(self, rows)

    monkeypatch.setattr(LiveStore, "write_part", fail_once)
    _, store, _, recorder = record(tmp_path, seconds=3)
    assert query(store, "SELECT count(*) FROM ticks")[0][0] == recorder.ticks
    assert any(e["event"] == "save failed" for e in store.events())


def test_feed_address_and_token_are_never_written(tmp_path, caplog):
    caplog.set_level(logging.INFO)
    _, store, _, _ = record(tmp_path, seconds=3, drop_after=1.0)
    written = caplog.text + store.events_file.read_text(encoding="utf-8")
    assert "code=secret" not in written
    assert TOKEN not in written


def test_gap_report_finds_a_missing_stretch(tmp_path):
    _, store, session, _ = record(tmp_path, seconds=2)
    longer = market.Session(
        session.day, session.start, session.end + timedelta(seconds=30), session.end
    )
    report = check_day(store, longer)
    assert [gap[0] for gap in report.gaps] == ["Nifty 50 options", "Bank Nifty options"]
    assert "2 gap(s) found" in report.text()


def test_session_hours_come_from_upstox(tmp_path):
    day = market.now().date()
    fake = FakeUpstox(day)

    async def scenario():
        async with fake.running():
            api = UpstoxApi(TOKEN, fake.url)
            closed = await cli.find_session(api, day)
            start, end = market.at(day, 18, 0), market.at(day, 19, 0)
            fake.timings = [
                {"exchange": "NFO", "start_time": int(start.timestamp() * 1000),
                 "end_time": int(end.timestamp() * 1000)}
            ]  # fmt: skip
            return closed, await cli.find_session(api, day)

    closed, special = asyncio.run(scenario())
    assert closed is None
    assert (special.start, special.end) == (market.at(day, 18, 0), market.at(day, 19, 0))
