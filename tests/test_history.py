import threading
from datetime import date, timedelta
from time import monotonic

import duckdb
import pytest
from fakes import TOKEN, FakeDhan, http_server, weekdays

from collector import market
from collector.config import CollectorError, HistoryConfig
from collector.dhan import history as history_module
from collector.dhan.api import DhanAccessError, DhanApi, DhanError
from collector.dhan.history import History, spans
from collector.indexes import BANKNIFTY, NIFTY

TODAY = date(2026, 3, 16)
HOLIDAY = date(2026, 1, 27)  # a last Tuesday, so that expiry moves to Friday 23 January
SETTINGS = HistoryConfig(
    years=1, near_expiry_strikes=2, next_expiry_strikes=1, requests_per_second=100_000
)


@pytest.fixture(autouse=True)
def short_history(monkeypatch):
    original = History.__init__

    def start_late(self, *args):
        original(self, *args)
        self._first = date(2025, 11, 3)

    monkeypatch.setattr(History, "__init__", start_late)


@pytest.fixture
def dhan(request):
    days = weekdays(date(2025, 11, 3), TODAY, {HOLIDAY, date(2026, 1, 26)})
    fake = FakeDhan(days, **getattr(request, "param", {}))
    with http_server(fake.http) as url:
        fake.url = url
        yield fake


def open_history(dhan, root, today=TODAY, token=TOKEN, index=BANKNIFTY):
    api = DhanApi("client", token, 100_000, dhan.url, retry_seconds=0.001)
    return History(api, root, index, SETTINGS, today)


def contracts(root, sql, index=BANKNIFTY):
    with duckdb.connect() as db:
        db.execute("SET TimeZone = 'Asia/Kolkata'")
        db.from_parquet(str(root / "contracts" / index.id / "*.parquet")).create_view("contracts")
        return db.execute(sql).fetchall()


@pytest.mark.parametrize("dhan", [{}, {"days_per_call": 2}, {"days_per_call": 1}], indirect=True)
def test_download_and_build(dhan, tmp_path):
    history = open_history(dhan, tmp_path)
    report = history.probe()
    assert f"Days Dhan sends per request: {min(28, dhan.days_per_call)}" in report
    assert history.download() == "Bank Nifty: the download is complete."
    summary = history.build()
    covered = [d for d in dhan.days if d < TODAY]
    assert f"Trading days covered: {len(covered)}" in summary
    assert "no option prices: 0" in summary
    assert "checked against prices: 4, doubtful: 0" in summary

    # Every saved price must match its own strike, side and expiry.
    rows = contracts(
        tmp_path,
        "SELECT time, expiry, side, strike, close, spot FROM contracts USING SAMPLE 300",
    )
    for time, expiry, side, strike, close, spot in rows:
        value = max(0, spot - strike if side == "CE" else strike - spot)
        minute = (time - market.at(time.date(), 9, 15)).seconds / 60
        left = (expiry - time.date()).days + (1 - minute / 350)
        assert close == pytest.approx(value + 160 * left**0.5)
    expiries = {e for (e,) in contracts(tmp_path, "SELECT DISTINCT expiry FROM contracts")}
    assert date(2026, 1, 23) in expiries and HOLIDAY not in expiries
    doubles = contracts(
        tmp_path,
        "SELECT count(*) FROM (SELECT 1 FROM contracts GROUP BY time, expiry, side, strike "
        "HAVING count(*) > 1)",
    )
    assert doubles == [(0,)]


def test_weekly_nifty_options_are_kept_apart(dhan, tmp_path):
    for index in (BANKNIFTY, NIFTY):
        history = open_history(dhan, tmp_path, index=index)
        assert index.name in history.probe()
        history.download()
        summary = history.build()
        assert "no option prices: 0" in summary and "doubtful: 0" in summary
    found = {
        index.id: [
            expiry
            for (expiry,) in contracts(
                tmp_path, "SELECT DISTINCT expiry FROM contracts ORDER BY 1", index
            )
        ]
        for index in (BANKNIFTY, NIFTY)
    }
    assert len(found["NIFTY"]) > 18 > len(found["BANKNIFTY"])
    assert date(2026, 1, 23) in found["NIFTY"] and date(2026, 2, 3) in found["NIFTY"]
    assert contracts(tmp_path, "SELECT count(*) FROM contracts WHERE strike % 100 = 50", NIFTY)[0][
        0
    ]
    # The contract traded on an expiry day is the following one, so its prices must be there.
    day = date(2026, 2, 3)
    following = market.trading_expiry(NIFTY, day, found["NIFTY"])
    assert following == date(2026, 2, 10)
    sql = f"SELECT count(*) FROM contracts WHERE time::DATE = '{day}' AND expiry = '{following}'"
    assert contracts(tmp_path, sql, NIFTY)[0][0] > 0


def test_download_resumes_and_refreshes_the_unfinished_month(dhan, tmp_path):
    history = open_history(dhan, tmp_path)
    history.probe()
    history.download()
    dhan.calls.clear()
    open_history(dhan, tmp_path).download()
    assert dhan.calls == []

    dhan.days.append(TODAY + timedelta(days=1))
    open_history(dhan, tmp_path, TODAY + timedelta(days=2)).download()
    asked = {c["fromDate"][:7] for c in dhan.calls}
    assert asked == {"2026-03"}


def test_oldest_month_is_found(dhan, tmp_path):
    dhan.oldest = date(2025, 12, 10)
    assert "December 2025" in open_history(dhan, tmp_path).probe()


def test_busy_server_is_retried(dhan):
    dhan.failures = [
        (429, {"errorCode": "DH-904", "errorMessage": "Too many requests"}),
        (502, b"<html>bad gateway</html>"),
    ]
    api = DhanApi("client", TOKEN, 100_000, dhan.url, retry_seconds=0.001)
    assert (
        api.options(BANKNIFTY, "CALL", 0, 1, date(2026, 2, 2), date(2026, 2, 6)).num_rows == 5 * 15
    )
    assert len(dhan.calls) == 3


LIMIT = (429, {"errorCode": "DH-904", "errorMessage": "Too many requests"})


def test_download_waits_at_dhans_limit(dhan, tmp_path, caplog):
    open_history(dhan, tmp_path).probe()
    caplog.set_level("INFO", "collector")
    dhan.failures = [LIMIT] * 40
    history = open_history(dhan, tmp_path)
    history._api._limit_wait = 0.01
    assert history.download() == "Bank Nifty: the download is complete."
    assert not dhan.failures
    assert caplog.text.count("request limit is reached") == caplog.text.count("answers again") >= 1


@pytest.mark.parametrize("dhan", [{"days_per_call": 1}], indirect=True)
def test_what_training_needs_comes_first(dhan, tmp_path):
    history = open_history(dhan, tmp_path, index=NIFTY)
    history.probe()
    dhan.calls.clear()
    assert "most useful part is complete" in history.download(essential=True)
    asked = [c for c in dhan.calls if "expiryCode" in c]
    near = {date.fromisoformat(c["fromDate"]) for c in asked if c["expiryCode"] == 1}
    following = {date.fromisoformat(c["fromDate"]) for c in asked if c["expiryCode"] == 2}
    # No request is spent on holidays, and next week's contract is only asked on expiry days.
    assert near == {day for day in dhan.days if day < TODAY}
    assert following == {d for d in market.expiries(NIFTY, history.trading_days()) if d < TODAY}
    assert "no option prices: 0" in history.build()

    dhan.calls.clear()
    history.download(essential=True)
    assert not [c for c in dhan.calls if "expiryCode" in c]
    history.download()
    assert {c["expiryCode"] for c in dhan.calls if "expiryCode" in c} == {2}
    dhan.calls.clear()
    history.download()
    history.download(essential=True)
    assert dhan.calls == []


@pytest.mark.parametrize("dhan", [{"days_per_call": 1}], indirect=True)
def test_a_month_that_has_only_begun(dhan, tmp_path):
    sunday = date(2026, 3, 1)
    history = open_history(dhan, tmp_path, today=sunday + timedelta(days=1))
    history.probe()
    assert history.download() == "Bank Nifty: the download is complete."


def test_two_days_fit_in_one_call():
    days = weekdays(date(2026, 3, 2), date(2026, 3, 13), {date(2026, 3, 11)})
    calls = [(a.day, b.day) for a, b in spans(days, 2)]
    assert calls == [(2, 3), (4, 5), (6, 6), (9, 10), (12, 13)]
    assert [(a.day, b.day) for a, b in spans(days, 1)] == [(d.day, d.day) for d in days]


def test_strikes_near_the_money_come_first(tmp_path):
    config = HistoryConfig(years=1, near_expiry_strikes=10, next_expiry_strikes=3)
    jobs = History(None, tmp_path, NIFTY, config, TODAY)._jobs(date(2026, 1, 1))
    assert len(jobs) == len(set(jobs)) == 3 * (21 + 7) * 2
    order = [(j.code, abs(j.offset)) for j in jobs]
    first = 3 * 9 * 2
    assert {pair for pair in order[:first]} == {(1, d) for d in range(5)}
    assert jobs[0].start == date(2026, 3, 1) and jobs[first - 1].start == date(2026, 1, 1)


def test_a_waiting_download_can_be_stopped(dhan):
    dhan.failures = [LIMIT] * 100
    api = DhanApi("client", TOKEN, 100_000, dhan.url, retry_seconds=0.001)
    threading.Timer(0.2, api.stop).start()
    begin = monotonic()
    with pytest.raises(DhanError, match="stopped"):
        api.index(BANKNIFTY.dhan_id, date(2026, 2, 2), date(2026, 2, 6), patient=True)
    assert monotonic() - begin < 5
    assert len(dhan.failures) == 94  # six quick tries, then nothing while waiting


def test_the_small_test_does_not_wait_at_the_limit(dhan, tmp_path):
    dhan.failures = [LIMIT] * 100
    with pytest.raises(DhanError, match="6 tries"):
        open_history(dhan, tmp_path).probe()


def test_expired_token_stops_the_download(dhan, tmp_path):
    open_history(dhan, tmp_path).probe()
    dhan.calls.clear()
    with pytest.raises(DhanAccessError, match="24 hours"):
        open_history(dhan, tmp_path, token="old").download()
    assert len(dhan.calls) == 1


def test_a_failed_piece_is_retried_next_time(dhan, tmp_path):
    history = open_history(dhan, tmp_path)
    history.probe()
    history._download_index()
    dhan.failures = [(400, {"errorCode": "DH-905", "errorMessage": "Bad input"})]
    assert "1 pieces failed" in history.download()
    assert history.download() == "Bank Nifty: the download is complete."


def test_download_stops_when_everything_fails(dhan, tmp_path, monkeypatch):
    monkeypatch.setattr(history_module, "MAX_FAILURES_IN_A_ROW", 5)
    history = open_history(dhan, tmp_path)
    history.probe()
    history._download_index()
    dhan.failures = [(400, {"errorCode": "DH-905", "errorMessage": "Bad input"})] * 1000
    with pytest.raises(DhanError, match="5 requests in a row failed"):
        history.download()


def test_wrong_expiry_dates_are_flagged(dhan, tmp_path, monkeypatch):
    history = open_history(dhan, tmp_path)
    history.probe()
    history.download()
    stale = tmp_path / "contracts" / BANKNIFTY.id / "2026-02-19.parquet"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"from an older rule")
    assert "doubtful: 0" in history.build() and not stale.exists()
    # Pretend the rule were last Thursday. The prices must give the mistake away.
    monkeypatch.setattr(market, "expiry_weekday", lambda year, month: 3)
    assert "doubtful: 0" not in history.build()


def test_uneven_answer_is_rejected(dhan):
    broken = {"data": {"ce": {"timestamp": [1, 2], "open": [1.0]}, "pe": None}}
    dhan.failures = [(200, broken)]
    api = DhanApi("client", TOKEN, 100_000, dhan.url)
    with pytest.raises(DhanError, match="1 values of open for 2 times"):
        api.options(BANKNIFTY, "CALL", 0, 1, date(2026, 2, 2), date(2026, 2, 6))


def test_download_needs_the_probe_first(dhan, tmp_path):
    with pytest.raises(CollectorError, match="test first"):
        open_history(dhan, tmp_path).download()
