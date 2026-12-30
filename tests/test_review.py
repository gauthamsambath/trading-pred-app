"""Looking back at saved trades while the market is closed."""

import asyncio
import json
from datetime import date, timedelta

import httpx
import pytest
from test_display import SPOT
from test_paper import Both

from collector import config as collector_config
from collector import market
from display import cli, review


@pytest.fixture
def folder(tmp_path):
    """A day with one paper trade, saved by the app itself."""
    m = Both(tmp_path)
    m.walk(2, 0, SPOT)
    m.order("buy")
    m.order("sell")
    folder = tmp_path / "journal"
    folder.mkdir()
    saved = m.file.with_name(f"{m.file.stem}-paper.json").read_text()
    (folder / "2026-12-28-paper.json").write_text(saved)
    return folder


def save(folder, name, **more):
    book = {"capital": 20_000, "position": None, "trades": [], "seen": 0, "others": []} | more
    (folder / f"{name}.json").write_text(json.dumps(book))


def test_it_shows_the_newest_day_with_trades(folder):
    save(folder, "2026-12-29-paper")  # the app was open, but nothing was traded
    shown = review.page(folder)
    assert "Monday 28 December 2026" in shown and "29 December" not in shown
    assert "Bank Nifty Call 63,300 × 1" in shown and "1 trade, 0 in profit" in shown
    assert "Zerodha" not in shown and "<button" not in shown


def test_another_day_can_be_chosen(folder):
    held = {"index": "NIFTY", "side": "put", "strike": 25_400.0, "lots": 2, "entry": 150.0}
    save(folder, "2026-12-29-zerodha", position=held)
    assert "Not finished that day: Nifty 50 Put 25,400 × 2" in review.page(folder)
    assert "63,300" in review.page(folder, "2026-12-28")
    assert "25,400" in review.page(folder, "../../secrets")  # unknown days show the newest


def test_no_trades_and_damaged_files(tmp_path):
    assert "No trades are saved yet" in review.page(tmp_path / "missing")
    (tmp_path / "2026-12-29-paper.json").write_text("{")
    assert "No trades are saved yet" in review.page(tmp_path)


def test_rupees_are_grouped_the_indian_way():
    assert review._rupees(1_234_567.4) == "+₹12,34,567"
    assert (review._rupees(-999.6), review._rupees(0.2)) == ("−₹1,000", "₹0")


def test_it_makes_way_for_the_live_app():
    day = date(2026, 12, 30)
    assert review.closes(market.at(day, 16, 0)) == market.at(day + timedelta(days=1), 8, 0)
    assert review.closes(market.at(day, 1, 0)) == market.at(day, 8, 0)


def test_it_is_served_without_a_live_connection(folder, monkeypatch):
    monkeypatch.setattr(review, "closes", lambda now: now + timedelta(seconds=20))

    async def main():
        ready = asyncio.get_running_loop().create_future()
        serving = asyncio.create_task(review.run(folder, ready.set_result, port=8783))
        async with httpx.AsyncClient(base_url=await ready, trust_env=False) as browser:
            answers = [await browser.get(p) for p in ("/?day=2026-12-28", "/view.css", "/paper")]
        serving.cancel()
        return answers

    shown, style, other = asyncio.run(main())
    assert "63,300" in shown.text and style.status_code == 200 and other.status_code == 404


@pytest.mark.parametrize("ended", [True, False])
def test_the_app_opens_it_when_the_market_is_closed(tmp_path, monkeypatch, ended):
    """After the close, and on a day without trading."""
    now, opened = market.now(), []
    hour = timedelta(hours=1)

    async def hours(*_):
        return market.Session(now.date(), now - 2 * hour, now - hour, now - hour) if ended else None

    async def run(folder, ready):
        opened.append(folder)

    monkeypatch.setattr(review, "run", run)
    monkeypatch.setattr(cli, "find_session", hours)
    monkeypatch.setattr(cli, "open_upstox", lambda config: None)
    monkeypatch.setattr(collector_config, "load", lambda: collector_config.Config(tmp_path))
    assert cli.main(["--no-window"]) == 0
    assert opened == [tmp_path / "data" / "live" / "journal"]
