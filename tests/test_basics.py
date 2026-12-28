from datetime import date

import pytest

from collector import config, market
from collector.config import CollectorError
from collector.storage import SingleInstance


@pytest.mark.parametrize(
    ("month", "expected"),
    [
        ((2023, 6), date(2023, 6, 29)),  # last Thursday
        ((2024, 3), date(2024, 3, 27)),  # last Wednesday
        ((2025, 1), date(2025, 1, 30)),  # last Thursday
        ((2025, 9), date(2025, 9, 30)),  # last Tuesday
        ((2026, 12), date(2026, 12, 29)),
    ],
)
def test_expiry_rules(month, expected):
    first = date(*month, 1)
    assert market.monthly_expiries([first])[0] == expected


def test_late_close_applies_from_august_2026():
    before = market.session_for(date(2026, 7, 31))
    after = market.session_for(date(2026, 8, 3), end=market.at(date(2026, 8, 3), 15, 30))
    assert (before.end.hour, before.end.minute) == (15, 30)
    assert (after.end.hour, after.end.minute) == (15, 40)
    assert (after.cash_end.hour, after.cash_end.minute) == (15, 15)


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
    assert len(loaded.recorder.stocks) == 14


def test_only_one_recorder_at_a_time(tmp_path):
    lock = tmp_path / "recorder.lock"
    with SingleInstance(lock):
        with pytest.raises(CollectorError, match="already running"):
            with SingleInstance(lock):
                pass
    with SingleInstance(lock):
        pass
