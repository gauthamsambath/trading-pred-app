"""Saving while another program has the file open, as virus scanners do."""

import json
import os
import threading
import time
from pathlib import Path

import pytest
from test_display import SPOT
from test_paper import Both

from collector import files
from collector.files import Saver, swap, write_text
from display.record import Recorder


@pytest.fixture
def busy(monkeypatch):
    """While `busy` is not empty, no file can be replaced, as on Windows during a scan."""
    reasons, replace = [], Path.replace

    def refuse(self, target):
        if reasons:
            raise PermissionError(13, "Access is denied", str(target))
        return replace(self, target)

    monkeypatch.setattr(Path, "replace", refuse)
    monkeypatch.setattr(files, "AGAIN_SECONDS", 0)
    return reasons


def test_it_waits_until_a_real_reader_is_done(tmp_path):
    file = tmp_path / "day.json"
    write_text(file, "old")
    reader = file.open()
    if os.name == "nt":  # only Windows refuses
        (tmp_path / "other").write_text("x")
        with pytest.raises(PermissionError):
            (tmp_path / "other").replace(file)
    closing = threading.Timer(0.3, reader.close)
    closing.start()
    write_text(file, "new")
    closing.join()
    assert file.read_text() == "new"


def test_it_gives_up_in_the_end(tmp_path, busy):
    busy.append("scan")
    (tmp_path / "a.tmp").write_text("x")
    start = time.monotonic()
    with pytest.raises(PermissionError):
        swap(tmp_path / "a.tmp", tmp_path / "a", patience=0.1)
    assert time.monotonic() - start < 1


def test_the_newest_version_is_saved_later(tmp_path, busy):
    saver, file = Saver(), tmp_path / "a.json"
    busy.append("scan")
    assert not saver.save(file, {"n": 1}) and not saver.save(file, {"n": 2})
    saver.retry()
    assert not file.exists()
    busy.clear()
    saver.retry()
    assert json.loads(file.read_text()) == {"n": 2}


def test_a_paper_trade_survives_locked_files(tmp_path, busy):
    m = Both(tmp_path)
    m.walk(2, 0, SPOT)
    busy.append("scan")
    m.order("buy")
    assert m.account.holding and m.desk.position
    m.order("sell")
    assert m.account.holding is None and len(m.desk.trades) == 1
    busy.clear()
    m.tick(m.time + 0.05, SPOT)
    (account,) = (tmp_path / "paper").glob("*.json")
    assert [o["state"] for o in json.loads(account.read_text())["orders"]] == ["filled"] * 2
    journal = m.file.with_name(f"{m.file.stem}-paper.json")
    assert json.loads(journal.read_text())["trades"] == m.desk.trades


def test_rows_wait_for_a_locked_file(tmp_path, monkeypatch):
    file, open_ = tmp_path / "rows.jsonl", Path.open
    record = Recorder(file)
    record({"n": 1})

    def refuse(self, *arguments, **options):
        raise PermissionError(13, "Access is denied", str(self))

    monkeypatch.setattr(Path, "open", refuse)
    record({"n": 2})
    monkeypatch.setattr(Path, "open", open_)
    record({"n": 3})
    assert [json.loads(line)["n"] for line in file.read_text().splitlines()] == [1, 2, 3]
