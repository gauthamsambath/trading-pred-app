"""Kronos forecasts, made beforehand, as extra inputs of a trained pair."""

import json

import numpy as np
import pytest
from test_pair import line
from test_replay import DAY, run, shelf

from collector.config import CollectorError
from display.models import KRONOS, MIXED, Models
from engine import kronos
from engine.features import MINUTES_A_YEAR, NAMES
from engine.kronos import FOLDER, INPUTS, Forecast, KronosPair, inputs
from engine.pair import PATH_NAMES, Pair
from replay.player import Player

SEEN = (*NAMES, *INPUTS)
UP = [Forecast(9, 0.001, 15, 0.002, 60, 0.3, 0.004), Forecast(19, -0.001, 15, 0.0, 60, 0.0, 0.004)]


def save(folder, forecasts=UP, day=DAY, **weights):
    place = folder / "data" / "engine" / "NIFTY"
    (place / FOLDER).mkdir(parents=True, exist_ok=True)
    buy = line(SEEN, **(weights or {"kronos_share_60m": 100.0}))
    leave = line((*SEEN, *PATH_NAMES), shift=0.5)
    KronosPair("kronos-test", buy, leave, False, 1.0, 12, 1.0, "2026-12-28").save(
        place / kronos.FILE
    )
    rows = [vars(f) for f in forecasts]
    text = json.dumps({"day": str(day), "version": "as released", "forecasts": rows})
    (place / FOLDER / f"{day}.json").write_text(text, encoding="utf-8")
    return place


def test_a_forecast_counts_only_from_the_minute_it_was_made():
    vol = np.full(30, 0.1)
    table = inputs(UP, vol)
    assert table.shape == (2, 30, 4)
    assert np.isnan(table[:, :9]).all()
    assert (table[0, 9:19] == table[0, 9]).all() and not np.isnan(table[:, 9:]).any()
    minute = 0.1 / np.sqrt(MINUTES_A_YEAR)
    want = [0.001 / minute / 15**0.5, 0.002 / minute / 60**0.5, 0.3, 0.004 / minute / 60**0.5]
    assert table[0, 9] == pytest.approx(want, rel=1e-5)
    assert table[1, 9] == pytest.approx([-want[0], -want[1], -want[2], want[3]], rel=1e-5)
    assert table[0, 19, 0] < 0


def test_the_two_kinds_of_pair_do_not_load_as_each_other(tmp_path):
    place = save(tmp_path)
    with pytest.raises(ValueError):
        Pair.load(place / kronos.FILE)
    assert KronosPair.load(place / kronos.FILE).name == "kronos-test"


def test_it_buys_when_chosen_but_never_in_mixed(tmp_path):
    save(tmp_path)
    made = Player(tmp_path, tmp_path / "trades", shelf(tmp_path), models=("kronos",))
    made.start(made.shelf.load(DAY))
    chosen = made.desk.models.chosen
    assert chosen == {"buy": f"buy-{KRONOS}", "sell": f"sell-{KRONOS}"}
    run(made, 9 * 60, 30)
    assert not made.window.account.orders  # no forecast yet
    run(made, 14 * 60, 5)
    order = made.window.account.orders[0]
    assert order.contract.side == "call" and "Kronos" in order.by
    made.desk.choose_model("buy", MIXED)
    assert all(m.id != f"buy-{KRONOS}" for m in made.desk.models.active("buy", "NIFTY"))


def test_without_forecasts_for_the_day_it_is_not_offered(tmp_path):
    place = save(tmp_path)
    (place / FOLDER / f"{DAY}.json").unlink()
    made = Player(tmp_path, tmp_path / "trades", shelf(tmp_path), models=("kronos",))
    with pytest.raises(CollectorError):
        made.start(made.shelf.load(DAY))
    assert f"buy-{KRONOS}" not in {o["id"] for o in Models().options("buy")}
