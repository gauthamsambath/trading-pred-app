"""Saving to a private repository and fetching on a second laptop, with a folder as GitHub."""

import subprocess
from dataclasses import replace
from datetime import datetime

import httpx
import pytest

from collector import backup, config, market
from collector.backup import Backup, install_models
from collector.config import BackupConfig, CollectorError

EVENING = market.at(datetime(2026, 12, 31).date(), 20, 0)
PRIVATE = httpx.MockTransport(lambda request: httpx.Response(404))
PUBLIC = httpx.MockTransport(lambda request: httpx.Response(200))


@pytest.fixture
def laptop(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "no-settings"))
    monkeypatch.setattr(backup, "LARGEST", 1000)
    hub = tmp_path / "hub.git"
    subprocess.run(["git", "init", "-q", "--bare", str(hub)], check=True)

    def make(name, github=PRIVATE):
        home = tmp_path / name
        home.mkdir(exist_ok=True)
        settings = replace(
            config.load(home), backup=BackupConfig("someone/prices"), dhan_token="very-private-key"
        )
        return home / "data", Backup(settings, str(hub), github)

    return make


def put(data, path, content=b"prices"):
    file = data / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(content)
    return file


def names(data):
    files = (f.relative_to(data).as_posix() for f in data.rglob("*") if f.is_file())
    return sorted(f for f in files if not f.startswith("store."))


def test_a_new_laptop_gets_everything_that_matters(laptop):
    first, saver = laptop("first")
    large = bytes(range(256)) * 10
    kept = {
        "history/options/NIFTY/1.parquet": b"a\r\nb\n",
        "live/ticks/2026-12-31.parquet": large,
        "live/paper/2026-12-31.json": b"{}",
        "engine/NIFTY/pair.json": b"{}",
        "engine/NIFTY/own-rules/a b [1].json": b"{}",
    }
    for path, content in kept.items():
        put(first, path, content)
    for path in (
        "zerodha-session.json",
        "live/recorder.lock",
        "live/parts/2026-12-31/1.parquet",
        "history/contracts/NIFTY/x.parquet",
        "engine/NIFTY/estimated/2024.npz",
        "logs/collector.log",
    ):
        put(first, path)
    assert sorted(saver.save(EVENING).moved) == sorted(kept)

    second, getter = laptop("second")
    assert sorted(getter.get().moved) == sorted(kept)
    assert names(second) == sorted(kept)
    assert all((second / path).read_bytes() == content for path, content in kept.items())
    assert getter.get().moved == []
    assert saver.save(EVENING).moved == []


def test_changes_travel_both_ways(laptop):
    first, saver = laptop("first")
    put(first, "live/ticks/1.parquet", b"x" * 2500)
    put(first, "live/paper/1.json", b"old")
    saver.save(EVENING)
    second, other = laptop("second")
    other.get()
    put(second, "live/paper/1.json", b"newer")
    put(second, "live/ticks/1.parquet", b"y" * 3500)
    put(second, "live/ticks/2.parquet", b"z" * 1500)
    assert len(other.save(EVENING).moved) == 3

    put(first, "live/paper/3.json", b"mine")
    assert saver.save(EVENING).moved == ["live/paper/3.json"]
    assert (first / "live/paper/1.json").read_bytes() == b"newer"
    assert (first / "live/ticks/1.parquet").read_bytes() == b"y" * 3500
    assert (first / "live/ticks/2.parquet").read_bytes() == b"z" * 1500
    assert other.get().moved == ["live/paper/3.json"]


def test_a_file_changed_on_both_laptops_is_left_alone(laptop):
    first, saver = laptop("first")
    put(first, "live/paper/1.json", b"old")
    saver.save(EVENING)
    second, other = laptop("second")
    other.get()
    put(first, "live/paper/1.json", b"first")
    put(second, "live/paper/1.json", b"second!")
    saver.save(EVENING)
    for _ in range(2):
        result = other.save(EVENING)
        assert (result.moved, result.differ) == ([], ["live/paper/1.json"])
        assert (second / "live/paper/1.json").read_bytes() == b"second!"
    assert laptop("third")[1].get().moved == ["live/paper/1.json"]


def test_several_parts_are_sent(laptop, monkeypatch, capsys):
    monkeypatch.setattr(backup, "BATCH", 10)
    first, saver = laptop("first")
    for number in range(3):
        put(first, f"live/ticks/{number}.parquet", bytes([number]) * 1200)
    assert len(saver.save(EVENING).moved) == 3
    assert "part 3 of 3" in capsys.readouterr().out
    assert len(laptop("second")[1].get().moved) == 3


def test_nothing_goes_to_a_public_repository(laptop):
    first, saver = laptop("first", PUBLIC)
    put(first, "live/paper/1.json")
    with pytest.raises(CollectorError, match="is public"):
        saver.save(EVENING)
    with pytest.raises(CollectorError, match="nothing in"):
        laptop("second")[1].get()


@pytest.mark.parametrize(
    "path, content",
    [("live/journal/1.json", b'{"key": "very-private-key"}'), ("live/my-secrets.json", b"{}")],
)
def test_keys_are_never_sent(laptop, path, content):
    first, saver = laptop("first")
    put(first, "live/paper/1.json")
    put(first, path, content)
    with pytest.raises(CollectorError, match="Nothing was sent") as stopped:
        saver.save(EVENING)
    assert "very-private-key" not in str(stopped.value)
    with pytest.raises(CollectorError, match="nothing in"):
        laptop("second")[1].get()


def test_not_while_the_market_is_open(laptop):
    with pytest.raises(CollectorError, match="after 3:55 pm"):
        laptop("first")[1].save(EVENING.replace(hour=11))


def test_models_come_with_the_code(tmp_path):
    put(tmp_path, "models/NIFTY/pair.json", b"new")
    put(tmp_path, "models/NIFTY/pair-b.json", b"b")
    put(tmp_path, "data/engine/NIFTY/pair.json", b"mine")
    assert install_models(tmp_path) == ["NIFTY pair-b.json"]
    assert (tmp_path / "data/engine/NIFTY/pair-b.json").read_bytes() == b"b"
    assert (tmp_path / "data/engine/NIFTY/pair.json").read_bytes() == b"mine"
