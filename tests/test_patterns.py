"""Chart patterns: how they are found, and what the screen says about them and the trend."""

import json
from dataclasses import replace
from datetime import timedelta

import numpy as np
import pytest
from test_auto import Hands
from test_display import SPOT
from test_replay import player

from collector.config import CollectorError
from collector.indexes import INDEXES
from display import patterns
from display.patterns import NAMES, Patterns, expects, name_of, story
from display.record import Recorder
from display.server import PAPER, SIGNALS, Screen
from engine.patterns import Line, Pattern, find, records, sure
from replay.player import ReplayScreen


def path(*knots):
    """One-minute candles along straight lines between (minute, price) knots."""
    minutes, prices = zip(*knots, strict=True)
    close = np.interp(np.arange(minutes[-1] + 1), minutes, prices)
    first = np.concatenate([[close[0]], close[:-1]])
    return np.column_stack([first, np.maximum(first, close), np.minimum(first, close), close])


# An ordinary day before, whose five-minute candles are about 10 points tall.
BEFORE = path(*[(15 * n, 1000 + 30 * (n % 2)) for n in range(26)])[:375]
TWO_TOPS = [(0, 1005), (20, 1060), (40, 1020), (60, 1060), (90, 1000), (110, 960)]


def of(found, kind, forming=False):
    return [p for p in found if p.kind == kind and p.forming == forming]


def test_a_double_top_forms_and_completes_when_a_candle_closes_below_it():
    bars = path(*TWO_TOPS)
    found = find(bars, BEFORE)
    forming, done = of(found, "double", True)[0], of(found, "double")[0]
    assert (forming.form, forming.way, done.way) == ("top", -1, -1)
    assert forming.minute < done.minute and done.broken.at(0) == pytest.approx(1020)
    assert bars[done.minute, 3] < 1020 <= bars[done.minute - 5, 3]
    assert [m for m, _ in done.points] == [20, 40, 60]
    assert done.aim == pytest.approx(980)


def test_upside_down_prices_give_the_opposite_pattern():
    bars = path(*[(m, 2000 - p) for m, p in TWO_TOPS])
    done = of(find(bars, BEFORE), "double")[0]
    assert (done.form, done.way) == ("bottom", 1) and done.aim == pytest.approx(1020)


def test_head_and_shoulders():
    knots = [(0, 1000), (20, 1050), (35, 1020), (60, 1090), (85, 1020), (100, 1050), (130, 980)]
    done = of(find(path(*knots), BEFORE), "head")[0]
    assert done.way == -1 and len(done.points) == 5


def test_nothing_is_named_with_later_prices():
    random = np.random.default_rng(4)
    close = 1000 + 25 * np.sin(np.arange(375) / 9) + np.cumsum(random.normal(0, 2, 375))
    first = np.concatenate([[1000], close[:-1]])
    bars = np.column_stack([first, np.maximum(first, close), np.minimum(first, close), close])
    for before in (BEFORE, None):
        everything = find(bars, before)
        assert len({p.kind for p in everything}) > 4
        for cut in range(10, 375, 5):
            assert find(bars[:cut], before) == [p for p in everything if p.minute < cut]


def test_it_starts_later_without_yesterday_and_copes_with_missing_minutes():
    bars = path(*TWO_TOPS)
    bars[50:53] = np.nan
    assert of(find(bars), "double") and not of(find(bars), "yesterday_break")
    assert find(np.full((100, 4), np.nan)) == [] and find(bars[:3]) == []


def test_a_price_that_stands_still_has_no_patterns():
    still = np.full((200, 4), 25_300.0)
    assert find(still) == [] and find(still, still) == []
    moves = np.concatenate([still, still + 1, still])
    assert all(p.minute >= 200 for p in find(moves))


def test_a_pattern_fails_when_the_price_closes_back_over_the_line():
    done = of(find(path(*TWO_TOPS), BEFORE), "double")[0]
    closes = path(*TWO_TOPS)[:, 3]
    assert not done.failed(closes)
    closes[-1] = 1050
    assert (len(closes) - 1 - done.minute) % 5 or done.failed(closes)
    assert done.failed(np.concatenate([closes[: done.minute + 1], np.full(10, 1050.0)]))


def test_every_index_has_a_record_for_every_pattern():
    known = records()
    assert set(known) == set(INDEXES)
    kinds = {kind for kind, _ in NAMES} | {"rectangle", "triangle", "wedge", "channel"}
    for found in known.values():
        assert {name.split("-")[0].rstrip("+") for name in found["complete"]} == kinds
        assert all(0 <= r["right"] <= r["times"] for r in found["complete"].values())


def test_a_share_near_half_is_called_chance():
    assert [sure(51, 100), sure(700, 1000), sure(300, 1000), sure(0, 0)] == [0, 1, -1, 0]


# The panel


def made(way, minute=24, kind="double", forming=False, form="top"):
    lines = Line(0, SPOT - 500), Line(0, SPOT + 500)
    points = ((3, SPOT + 40.0), (10, SPOT - 20.0), (17, SPOT + 41.0))
    return Pattern(kind, form, "small", way, minute, forming, points, *lines, 1000.0)


class Watched(Hands):
    """A paper call is held, and the patterns found are the ones in `found`."""

    def __init__(self, folder, monkeypatch, auto=False):
        super().__init__(folder, on=auto)
        self.found, self.rows = [], folder / "patterns.jsonl"
        monkeypatch.setattr(patterns, "find", lambda bars, before: self.found)
        self.patterns = Patterns(self.desk, self.paper, note=Recorder(self.rows))

    def hold(self):
        self.walk(20, 0, SPOT)
        assert not self.patterns.snapshot(self.now).get("id")
        self.order("buy")
        self.walk(26, 0, self.spot)
        return self

    def see(self, *found):
        self.found = list(found)
        self.patterns._found = None
        self.patterns.update(self.now)
        return self.patterns.snapshot(self.now)

    def press(self, do, key):
        self.patterns.act({"do": do, "id": key}, self.now)

    def fills(self):
        for _ in range(2):
            self.tick(self.time + 0.05, self.spot)

    def saved(self):
        return [json.loads(line) for line in self.rows.read_text().splitlines()]


def test_a_pattern_against_the_trade_suggests_selling_and_you_follow(tmp_path, monkeypatch):
    m = Watched(tmp_path, monkeypatch).hold()
    assert m.see()["name"] == "No clear pattern now"
    state = m.see(made(-1))
    assert (state["name"], state["suggests"]) == ("Double top", "sell")
    assert "%" in state["record"]["text"] and state["record"]["verdict"] and state["caution"]
    json.dumps(state, allow_nan=False)
    m.patterns.update(m.now)
    assert m.account.holding and len(m.account.orders) == 1  # nothing happens by itself
    m.press("follow", state["id"])
    m.fills()
    assert m.account.holding is None and m.desk.trades[0]["seller"] == "you"
    assert m.patterns.snapshot(m.now)["suggests"] == "down"  # it goes on informing
    assert [(r["did"], r["suggests"]) for r in m.saved()] == [
        ("shown", "sell"),
        ("followed", "sell"),
    ]


def test_an_ignored_pattern_stays_quiet_until_another_one_comes(tmp_path, monkeypatch):
    m = Watched(tmp_path, monkeypatch).hold()
    m.press("ignore", m.see(made(-1))["id"])
    assert m.see(made(-1))["ignored"] and m.account.holding
    assert not m.see(made(-1, kind="triple"))["ignored"]
    assert [r["did"] for r in m.saved()] == ["shown", "ignored", "shown"]


def test_a_press_on_an_older_pattern_sells_nothing(tmp_path, monkeypatch):
    m = Watched(tmp_path, monkeypatch).hold()
    old = m.see(made(-1))["id"]
    hold = m.see(made(1, form="bottom"))
    assert hold["suggests"] == "hold"
    for do, key in (("follow", old), ("follow", hold["id"]), ("buy", old), ("ignore", None)):
        with pytest.raises(CollectorError):
            m.press(do, key)
    m.see()
    with pytest.raises(CollectorError):
        m.press("follow", old)
    assert len(m.account.orders) == 1


def test_auto_mode_does_not_act_on_patterns(tmp_path, monkeypatch):
    m = Watched(tmp_path, monkeypatch, auto=True).hold()
    m.see(made(-1))
    m.walk(27, 0, m.spot)
    assert m.account.holding and len(m.account.orders) == 1


def test_which_pattern_comes_first_and_which_no_longer_count(tmp_path, monkeypatch):
    m = Watched(tmp_path, monkeypatch).hold()
    level = made(1, kind="level_break", form="flat")
    state = m.see(made(-1, 14), level, made(0, 24, "triangle", True, "symmetrical"))
    assert state["name"] == "Double top"  # a shape comes before a level
    assert [o["suggests"] for o in state["others"]] == ["hold", "watch"]
    assert m.see(level)["name"] == "Break above a level"
    broken = replace(made(-1, 14), lower=Line(0, SPOT - 5000), slack=1.0)
    assert m.see(broken)["name"] == "No clear pattern now"
    m.walk(46, 0, m.spot)
    assert m.see(made(-1, 14))["name"] == "No clear pattern now"


def test_every_pattern_has_words(tmp_path):
    forms = {"rectangle": ["flat"], "triangle": ["ascending", "descending", "symmetrical"]}
    forms |= dict.fromkeys(("wedge", "channel"), ["rising", "falling"])
    five = tuple((n, 1000.0 + n) for n in range(5))
    kinds = [(kind, "flat") for kind, _ in NAMES] + [(k, f) for k in forms for f in forms[k]]
    for kind, form in kinds:
        for way in (1, -1):
            p = replace(made(way, kind=kind, form=form), points=five)
            text = f"{name_of(p)}: {story(p, 'Nifty 50')} {expects(p, 24)}"
            assert "None" not in text and text.count("Nifty 50") == 1
        still = replace(p, forming=True, way=0 if kind in forms else p.way)
        assert "closes" in expects(still, 24) or "close outside" in expects(still, 24)


def test_the_screen_passes_the_buttons_on(tmp_path, monkeypatch):
    m = Watched(tmp_path, monkeypatch).hold()
    screen = Screen(m.desk, m.paper, clock=lambda: m.now, patterns=m.patterns)
    key = m.see(made(-1))["id"]
    assert json.loads(screen._state(SIGNALS))["patterns"]["id"] == key
    assert "patterns" not in json.loads(screen._state(PAPER))
    screen._act(SIGNALS, {"type": "pattern", "do": "follow", "id": key})
    m.fills()
    assert m.account.holding is None


def test_patterns_in_a_replay_match_the_past_day(tmp_path):
    made_player = player(tmp_path)
    made_player.move(60 * 40)
    while made_player.now < made_player.past.session.start + timedelta(minutes=40):
        made_player.move(60)
    board = made_player.desk.live[made_player.desk.index].board
    act = {"type": "buy", "side": "call", "strike": board.strike(0), "lots": 1, "limit": None}
    made_player.window.act(act, made_player.now)
    made_player.move(60)
    state = json.loads(ReplayScreen(made_player)._state(SIGNALS))
    assert state["position"] and state["patterns"]["name"]


def test_before_a_buy_it_informs_and_offers_nothing(tmp_path, monkeypatch):
    m = Watched(tmp_path, monkeypatch)
    assert m.see()["trend"]["text"] == "Not known yet"
    m.walk(26, 0, SPOT)
    assert m.see()["trend"] | {"reasons": ""} == {
        "way": 0, "text": "No clear direction", "reasons": "",
    }  # fmt: skip
    for way, points in ((1, "up"), (-1, "down")):
        state = m.see(made(way))
        assert state["suggests"] == points and "not a signal" in state["advice"]
        assert not state["ignored"] and not state["caution"] and state["chart"]["bought"] is None
        for do in ("follow", "ignore"):
            with pytest.raises(CollectorError):
                m.press(do, state["id"])
    assert [(r["did"], r["suggests"], r["side"]) for r in m.saved()] == [
        ("shown", "up", None),
        ("shown", "down", None),
    ]
    assert not m.account.orders


def test_the_trend_in_words_follows_the_index(tmp_path, monkeypatch):
    m = Watched(tmp_path, monkeypatch)
    m.walk(10, 0, SPOT)
    m.walk(25, 12, m.spot)
    up = m.see()["trend"]
    assert (
        up["way"] == 1 and "up" in up["text"].lower() and "Rising over 5 minutes" in up["reasons"]
    )
    m.walk(45, -14, m.spot)
    assert m.see()["trend"]["way"] == -1


def test_a_real_trade_gets_the_information_without_buttons(tmp_path, monkeypatch):
    m = Watched(tmp_path, monkeypatch).hold()
    m.desk.follow_app("zerodha")
    state = m.see(made(-1))
    assert state["suggests"] == "down" and not state["caution"]
    with pytest.raises(CollectorError):
        m.press("follow", state["id"])


def test_the_switch_turns_it_off_and_is_remembered(tmp_path, monkeypatch):
    m, file = Watched(tmp_path, monkeypatch).hold(), tmp_path / "patterns.json"
    m.patterns = Patterns(m.desk, m.paper, note=Recorder(m.rows), file=file)
    key = m.see(made(-1))["id"]
    m.patterns.act({"do": "switch", "value": False}, m.now)
    assert m.see(made(-1, kind="triple")) == {"on": False} and len(m.saved()) == 1
    with pytest.raises(CollectorError):
        m.press("follow", key)
    with pytest.raises(CollectorError):
        m.patterns.act({"do": "switch", "value": "yes"}, m.now)
    assert not Patterns(m.desk, m.paper, file=file).on
    m.patterns.act({"do": "switch", "value": True}, m.now)
    assert Patterns(m.desk, m.paper, file=file).on and m.see(made(-1))["on"]
    file.write_text("[]")
    assert Patterns(m.desk, m.paper, file=file).on


def test_it_says_from_when_to_when_a_pattern_is_there(tmp_path, monkeypatch):
    m = Watched(tmp_path, monkeypatch)
    m.walk(26, 0, SPOT)
    clock = m.desk.live[m.desk.index].board
    first, done = (m.patterns._clock(clock, n) for n in (3, 25))
    state = m.see(made(-1), made(1, 24, "yesterday_break", form="flat"), made(0, 24, "wedge", True))
    assert state["when"] == f"{first} to {done}"
    assert state["until"] == m.patterns._clock(clock, 55)
    assert state["chart"]["span"] == [3, 25, first[:-3], done[:-3]]
    assert [o["when"] for o in state["others"]] == [f"{first} to {done}", f"{first} to now"]
    forming = m.see(made(-1, forming=True))
    assert forming["when"] == f"{first} to now" and not forming["until"]
    breaks = replace(made(1, kind="yesterday_break", form="flat"), points=())
    state = m.see(breaks)
    assert state["when"] == f"at {done}" and state["chart"]["span"] is None
    opening = m.see(replace(breaks, kind="opening_break"))
    assert opening["when"] == f"{m.patterns._clock(clock, 0)} to {done}"
    assert [r["from_bar"] for r in m.saved()] == [3, 3, None, 0]
