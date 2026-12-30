import asyncio
import functools
from datetime import date, timedelta

import pytest
from fakes import NIFTY_SPOT, SPOT, TOKEN, FakeUpstox

from collector import cli, market
from collector.config import Config, RecorderConfig
from collector.market import Session
from collector.storage import LiveStore
from collector.upstox import api as api_module
from collector.upstox import recorder as recorder_module
from collector.upstox.api import UpstoxApi


@pytest.fixture
def config(tmp_path):
    return Config(tmp_path, RecorderConfig(flush_seconds=0.5), upstox_token=TOKEN)


def with_fake(monkeypatch, config, work, open_for=None):
    fake = FakeUpstox(market.now().date())
    if open_for:
        start = market.now()
        end = start + timedelta(seconds=open_for)
        fake.timings = [
            {
                "exchange": "NFO",
                "start_time": int(start.timestamp() * 1000),
                "end_time": int(end.timestamp() * 1000),
            }
        ]
        # Between 15:30 and 15:45 these hours look real, and would be stretched to 15:45.
        monkeypatch.setattr(api_module, "session_for", lambda day, a, b: Session(day, a, b, b))

    async def scenario():
        async with fake.running():
            address = f"{fake.url}/NSE.json.gz"
            api = functools.partial(UpstoxApi, api_url=fake.url, instruments_url=address)
            monkeypatch.setattr(api_module, "UpstoxApi", api)
            await work(config)

    asyncio.run(scenario())
    return fake


def test_record_command_saves_a_checked_day(monkeypatch, config, capsys):
    monkeypatch.setattr(recorder_module, "SAVE_AFTER_CLOSE", timedelta(seconds=0.2))
    old = LiveStore(config.live_dir, date(2026, 1, 5))
    old.write_part([{"received_ms": 1, "key": "left over from a crash"}])

    with_fake(monkeypatch, config, cli.record, open_for=3)
    today = LiveStore(config.live_dir, market.now().date())
    assert "complete, no gaps" in capsys.readouterr().out
    assert today.files() == [str(today.day_file)]
    assert today.contracts_file.exists()
    assert old.files() == [str(old.day_file)]


def test_record_command_does_nothing_on_a_holiday(monkeypatch, config):
    fake = with_fake(monkeypatch, config, cli.record)
    assert fake.connections == 0


def test_test_command_shows_a_live_price(monkeypatch, config, capsys):
    with_fake(monkeypatch, config, cli.test_upstox)
    out = capsys.readouterr().out
    assert "Token accepted. Market today: closed." in out
    assert "lot size 30" in out and "lot size 65" in out
    assert f"Nifty 50: {NIFTY_SPOT:,.2f}" in out and f"Bank Nifty: {SPOT:,.2f}" in out
