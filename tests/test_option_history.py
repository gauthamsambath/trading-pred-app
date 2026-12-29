from datetime import date, datetime, timedelta
from urllib.parse import unquote

import duckdb
import pytest
from fakes import http_server, weekdays

from collector import cli, market
from collector.config import CollectorError, Config
from collector.indexes import BANKNIFTY, NIFTY
from collector.upstox import option_history
from collector.upstox.option_history import OptionHistory, Pace

TODAY = date(2026, 12, 29)
EVENING, NOON = market.at(TODAY, 16, 0), market.at(TODAY, 12, 0)
EXPIRIES = {"NIFTY": [TODAY, date(2027, 1, 5), date(2027, 1, 12), date(2027, 1, 19)],
            "BANKNIFTY": [TODAY, date(2027, 1, 25), date(2027, 2, 23)]}  # fmt: skip
LAST_MINUTE = datetime(2026, 12, 29, 9, 16, tzinfo=market.IST)
LEVELS = {NIFTY.key: 25_000, BANKNIFTY.key: 62_000}


def contracts() -> list[dict]:
    rows = []
    for index in (NIFTY, BANKNIFTY):
        level = LEVELS[index.key]
        for expiry in EXPIRIES[index.id]:
            for strike in (level - 3000, level, level + index.step, level + index.step / 2):
                for side in ("CE", "PE"):
                    key = f"NSE_FO|{index.id}-{expiry}-{strike:g}-{side}"
                    rows.append(
                        {"segment": "NSE_FO", "underlying_symbol": index.id,
                         "instrument_type": side, "strike_price": strike, "instrument_key": key,
                         "trading_symbol": key,
                         "expiry": int(market.at(expiry, 23, 59).timestamp() * 1000)}
                    )  # fmt: skip
    return rows


class FakeCandles:
    """Two candles a day for every key, with prices that say which day they are from."""

    def __init__(self):
        self.asked: list[tuple[str, str]] = []
        self.answers: list[int] = []  # failures to give before working normally
        self.today = TODAY

    def http(self, method, path, headers, body):
        assert "Authorization" not in headers
        if self.answers:
            return self.answers.pop(0), {}
        parts = [unquote(p) for p in path.split("/")[3:]]
        if parts[0] == "intraday":
            key, days = parts[1], [self.today]
        else:
            key, _, _, end, start = parts
            end, start = date.fromisoformat(end), date.fromisoformat(start)
            assert (end - start).days < 31 and end < self.today
            days = weekdays(start, end)
        self.asked.append((key, parts[0]))
        candles = []
        for day in days:
            for minute in (15, 16):
                stamp = f"{day}T09:{minute}:00+05:30"
                price = LEVELS.get(key) or day.day + minute / 100
                candles.append([stamp, price, price, price, price, 65, 1000])
        return 200, {"status": "success", "data": {"candles": candles[::-1]}}


@pytest.fixture
def upstox():
    fake = FakeCandles()
    with http_server(fake.http) as url:
        fake.url = url
        yield fake


def save(fake, root, now=EVENING):
    pace = Pace(((60, 100_000),))
    return OptionHistory(root, now, fake.url, pace, retry_seconds=0).save(contracts())


def read(root, index, expiry, sql="*"):
    file = root / "upstox_contracts" / index / f"{expiry}.parquet"
    with duckdb.connect() as db:
        db.execute("SET TimeZone = 'Asia/Kolkata'")
        return db.execute(f"SELECT {sql} FROM read_parquet(?)", [str(file)]).fetchall()


def test_saves_the_strikes_and_expiries_that_matter(upstox, tmp_path):
    save(upstox, tmp_path)
    folder = tmp_path / "upstox_contracts"
    saved = {p.parent.name: set() for p in folder.glob("*/*")}
    for path in folder.glob("*/*.parquet"):
        saved[path.parent.name].add(date.fromisoformat(path.stem))
    assert saved == {
        "NIFTY": set(EXPIRIES["NIFTY"][:3]),
        "BANKNIFTY": set(EXPIRIES["BANKNIFTY"][:2]),
    }
    # Not the strike far from the index, nor the one between Dhan's strike steps.
    assert read(tmp_path, "NIFTY", TODAY, "list(DISTINCT strike ORDER BY strike)") == [
        ([25_000, 25_050],)
    ]
    row = next(r for r in read(tmp_path, "NIFTY", TODAY) if r[0] == LAST_MINUTE)
    price = 29.16
    assert row[1:] == (TODAY, "CE", 25_000, *[price] * 4, 65, 1000, None, 25_000, None)


def test_next_evening_asks_only_for_the_new_day(upstox, tmp_path):
    save(upstox, tmp_path)
    before = read(tmp_path, "NIFTY", date(2027, 1, 5), "count(*)")[0][0]
    upstox.asked.clear()
    save(upstox, tmp_path)
    assert {key for key, _ in upstox.asked} == set(LEVELS)  # nothing new for any option

    upstox.asked.clear()
    upstox.today = TODAY + timedelta(days=1)
    save(upstox, tmp_path, EVENING + timedelta(days=1))
    asked = [kind for key, kind in upstox.asked if key.startswith("NSE_FO|NIFTY-2027-01-05")]
    assert asked == ["intraday"] * 4
    assert read(tmp_path, "NIFTY", date(2027, 1, 5), "count(*)")[0][0] == before + 4 * 2


def test_an_unfinished_day_is_never_saved(upstox, tmp_path):
    save(upstox, tmp_path, NOON)
    assert read(tmp_path, "NIFTY", TODAY, "max(time)::DATE") == [(date(2026, 12, 28),)]
    save(upstox, tmp_path)
    assert read(tmp_path, "NIFTY", TODAY, "max(time)::DATE") == [(TODAY,)]
    doubles = "count(*) - count(DISTINCT (time, side, strike))"
    assert read(tmp_path, "NIFTY", TODAY, doubles) == [(0,)]


def test_busy_server_is_retried(upstox, tmp_path):
    upstox.answers = [429, 503]
    assert "2 expiries up to date" in save(upstox, tmp_path)


def test_one_broken_contract_does_not_stop_the_rest(upstox, tmp_path, monkeypatch):
    original = OptionHistory._candles

    def broken(self, key, first):
        if key == f"NSE_FO|NIFTY-{TODAY}-25000-CE":
            raise CollectorError("no")
        return original(self, key, first)

    monkeypatch.setattr(OptionHistory, "_candles", broken)
    save(upstox, tmp_path)
    assert read(tmp_path, "NIFTY", TODAY, "count(DISTINCT (side, strike))") == [(3,)]
    monkeypatch.undo()
    save(upstox, tmp_path)
    assert read(tmp_path, "NIFTY", TODAY, "count(DISTINCT (side, strike))") == [(4,)]


def test_pace_keeps_every_limit(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(option_history.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(option_history.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    pace, sent = Pace(((10, 3), (100, 8))), []
    for _ in range(30):
        pace.wait()
        sent.append(clock[0])
    for seconds, most in ((10, 3), (100, 8)):
        assert all(b - a >= seconds for a, b in zip(sent, sent[most:], strict=False))


def test_practice_prices_are_never_saved_as_history(tmp_path):
    with pytest.raises(CollectorError, match="real Upstox"):
        cli.save_options(Config(tmp_path, mock=True))


@pytest.mark.parametrize(
    ("hour", "minute", "waited"),
    [(9, 0, None), (15, 46, 240), (15, 41, 540), (16, 30, 0)],
)
def test_recording_is_followed_by_saving_once_prices_are_final(
    monkeypatch, tmp_path, hour, minute, waited
):
    slept, saved = [], []
    monkeypatch.setattr(cli.market, "now", lambda: market.at(TODAY, hour, minute))
    monkeypatch.setattr(cli, "sleep", slept.append)
    monkeypatch.setattr(cli, "save_options", saved.append)
    cli.save_options_after_close(Config(tmp_path))
    assert len(saved) == (waited is not None)
    assert sum(slept) == (waited or 0)
