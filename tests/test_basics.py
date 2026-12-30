from datetime import date

import pytest
from fakes import weekdays

from collector import config, market
from collector.config import CollectorError
from collector.indexes import BANKNIFTY, DEFAULT, INDEXES, NIFTY, find
from collector.storage import SingleInstance


@pytest.mark.parametrize(
    ("month", "expected"),
    [
        ((2023, 6), date(2023, 6, 29)),  # last Thursday
        ((2024, 3), date(2024, 3, 27)),  # last Wednesday
        ((2025, 1), date(2025, 1, 30)),  # last Thursday
        ((2025, 9), date(2025, 9, 30)),  # last Tuesday
        ((2026, 12), date(2026, 12, 29)),
        ((2024, 1), date(2024, 1, 31)),  # Dhan's series follows the weekly contract here
        ((2024, 4), date(2024, 4, 30)),
        ((2027, 1), date(2027, 1, 25)),  # the 26th is Republic Day
    ],
)
def test_expiry_rules(month, expected):
    first = date(*month, 1)
    assert market.monthly_expiries([first])[0] == expected


def test_nothing_expires_in_the_diwali_session():
    diwali = date(2025, 10, 21)
    days = [date(2025, 10, d) for d in (16, 17, 20, 21, 23, 24, 27, 28)]
    dates = market.expiries(NIFTY, days)
    assert dates[:3] == [date(2025, 10, 20), date(2025, 10, 28), date(2025, 11, 4)]
    assert market.expiry_for(diwali, 1, dates) == date(2025, 10, 28)
    assert market.expiries(NIFTY, [diwali])[0] == date(2025, 10, 28)
    assert market.expiries(NIFTY, days[:1])[0] == date(2025, 10, 20)


def test_weekly_expiries_change_day_and_avoid_holidays():
    days = weekdays(date(2025, 8, 18), date(2025, 9, 12), holidays={date(2025, 9, 9)})
    expected = [date(2025, 8, 21), date(2025, 8, 28), date(2025, 9, 2), date(2025, 9, 8)]
    assert market.expiries(NIFTY, days)[:4] == expected
    assert market.expiries(BANKNIFTY, days)[:2] == [date(2025, 8, 28), date(2025, 9, 30)]
    late = market.expiries(NIFTY, [date(2025, 9, 5)])
    assert late[0] == date(2025, 9, 9)  # the one before is over


def test_expiry_day_trades_the_next_nifty_contract():
    day = date(2026, 12, 29)
    for index, expected in ((NIFTY, date(2027, 1, 5)), (BANKNIFTY, day)):
        dates = market.expiries(index, [day])
        assert market.trading_expiry(index, day, dates) == expected
    monday = date(2026, 12, 28)
    assert market.trading_expiry(NIFTY, monday, market.expiries(NIFTY, [monday])) == day


def test_index_definitions():
    assert DEFAULT is NIFTY and list(INDEXES) == ["NIFTY", "BANKNIFTY"]
    assert find("banknifty") is BANKNIFTY
    with pytest.raises(CollectorError, match="NIFTY or BANKNIFTY"):
        find("SENSEX")
    for index in INDEXES.values():
        assert (
            len(set(index.stocks)) == len(index.stocks) == {"NIFTY": 50, "BANKNIFTY": 14}[index.id]
        )
        assert index.max_premium * index.lot_size <= 20_000


@pytest.mark.parametrize(
    ("day", "broker_says", "options_end", "shares_end"),
    [
        (date(2026, 7, 31), None, "15:30", "15:30"),
        (date(2026, 8, 3), None, "15:40", "15:15"),
        (date(2026, 12, 4), "15:40", "15:40", "15:15"),
        (date(2026, 12, 7), None, "15:45", "15:30"),
        (date(2026, 12, 30), "15:45", "15:45", "15:30"),  # what Upstox really sends
        (date(2026, 12, 30), "15:30", "15:45", "15:30"),  # a calendar that is out of date
        (date(2027, 6, 1), "15:55", "15:55", "15:30"),  # a later change we do not know yet
    ],
)
def test_closing_times(day, broker_says, options_end, shares_end):
    end = market.at(day, *map(int, broker_says.split(":"))) if broker_says else None
    session = market.session_for(day, end=end)
    assert (f"{session.end:%H:%M}", f"{session.cash_end:%H:%M}") == (options_end, shares_end)


def test_special_session_keeps_its_own_hours():
    day = date(2026, 11, 8)
    session = market.session_for(day, market.at(day, 18, 0), market.at(day, 19, 0))
    assert session.end == session.cash_end == market.at(day, 19, 0)


def test_secrets_are_read_but_never_shown(tmp_path):
    text = '[upstox]\nanalytics_token = " abc "\n[dhan]\nclient_id = "1"\naccess_token = "xyz"\n'
    (tmp_path / "secrets.toml").write_text(text, encoding="utf-8-sig")
    loaded = config.load(tmp_path)
    assert loaded.require_upstox() == "abc"
    assert loaded.require_dhan() == ("1", "xyz")
    assert "abc" not in repr(loaded) and "xyz" not in repr(loaded)


def test_broken_secrets_file_does_not_echo_the_key(tmp_path):
    (tmp_path / "secrets.toml").write_text("[upstox]\nanalytics_token = abc123\n")
    with pytest.raises(CollectorError) as error:
        config.load(tmp_path)
    assert "abc123" not in str(error.value)


def test_missing_keys_explain_what_to_do(tmp_path):
    with pytest.raises(CollectorError, match="secrets.toml"):
        config.load(tmp_path).require_upstox()


def test_repository_settings_load():
    loaded = config.load(config.default_home())
    assert loaded.recorder.near_expiry_strikes == 20


def test_only_one_recorder_at_a_time(tmp_path):
    lock = tmp_path / "recorder.lock"
    with SingleInstance(lock):
        with pytest.raises(CollectorError, match="already running"):
            with SingleInstance(lock):
                pass
    with SingleInstance(lock):
        pass
