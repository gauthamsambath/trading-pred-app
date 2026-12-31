"""The list of what the screen recommended today, and whether it was acted on."""

import json

from test_display import SPOT
from test_paper import Both

from display import review
from display.desk import Desk
from display.recommended import Recommended


def rising(folder, **options):
    m = Both(folder, capital=80_000, **options)
    m.act(type="index", value="BANKNIFTY")
    m.walk(10, 0, SPOT)
    m.walk(24, 15, SPOT)
    return m


def listed(state):
    return state["recommended"]


def counts(state):
    return tuple(listed(state)[k] for k in ("count", "acted", "missed", "showing"))


def test_a_buy_is_on_screen_then_acted_on(tmp_path):
    m = rising(tmp_path)
    state = m.tick(m.time + 0.05, m.spot)
    assert counts(state) == (1, 0, 0, 1)
    (row,) = listed(state)["rows"]
    assert (row["action"], row["side"], row["until"], row["done"]) == ("buy", "call", None, None)
    assert "confidence" in row["why"] and row["strike"] and row["price"]
    state = m.order("buy", strike=63_200.0)
    assert counts(state) == (1, 1, 0, 0)
    done = listed(state)["rows"][0]["done"]
    assert (done["strike"], done["by"]) == (63_200.0, "you")


def test_a_buy_that_was_left_alone_is_missed(tmp_path):
    m = rising(tmp_path)
    state = m.walk(45, -30, m.spot)
    missed = [r for r in listed(state)["rows"] if r["side"] == "call"]
    assert len(missed) == 1 and missed[0]["until"] and missed[0]["done"] is None
    # A trade long afterwards does not count for it.
    state = m.order("buy", strike=63_300.0)
    assert [r for r in listed(state)["rows"] if r["side"] == "call"][0]["done"] is None


def test_a_sell_names_the_option_held(tmp_path):
    m = rising(tmp_path)
    m.order("buy", strike=63_000.0)
    state = m.tick(m.time + 0.5, m.spot - 200)  # through the stop
    m.spot -= 200
    row = listed(state)["rows"][0]
    assert (row["action"], row["strike"], row["done"]) == ("sell", 63_000.0, None)
    assert row["price"] == state["position"]["bid"]
    state = m.order("sell", strike=63_000.0)
    assert counts(state)[:3] == (2, 2, 0)


def test_the_list_is_the_same_after_a_restart(tmp_path):
    m = rising(tmp_path)
    m.order("buy")
    with m.record.open("a") as file:
        file.write('{"type": "min')  # the computer stopped while writing
    again = Recommended.read(m.record)
    assert again.listed("BANKNIFTY", "paper") == listed(m.tick(m.time + 0.05, m.spot))
    desk = Desk(m.boards(), True, m.file, m.account, recommended=again)
    assert desk._recommended.listed("BANKNIFTY")["acted"] == 1
    assert Recommended.read(tmp_path / "none.jsonl").all == []


def screen(minute, shown, **more):
    call = {"shown": shown, "strike": 25_000, "price": 100.0}
    put = {"shown": "OFF", "strike": 25_100, "price": 100.0}
    row = {"type": "minute", "time_ms": minute * 60_000, "index": "NIFTY", "following": "paper"}
    return row | {"call": call, "put": put} | more


def fill(minute, action="buy", asked=None, **more):
    contract = {"index": "NIFTY", "side": "call", "strike": 25_000}
    row = {"type": "fill", "app": "paper", "action": action, "time_ms": int(minute * 60_000)}
    asked = int(asked * 60_000) if asked else None
    return row | {"contract": contract, "price": 101.0, "asked_ms": asked} | more


def result(*rows):
    log = Recommended()
    for row in rows:
        log.add(row)
    return log.listed("NIFTY")


def test_what_counts_as_acting_on_it():
    shown = [screen(10, "WAIT"), screen(11, "BUY"), screen(12, "BUY"), screen(13, "WAIT")]
    assert result(*shown, fill(14.5))["acted"] == 1  # a moment late, because it is done by hand
    assert result(*shown, fill(15.5))["acted"] == 0
    assert result(*shown, fill(20, asked=12))["acted"] == 1  # a limit order that filled later
    assert result(*shown, fill(12, app="zerodha"))["acted"] == 0
    assert result(*shown[:1], fill(10.5), *shown[1:])["acted"] == 0  # bought before it
    assert result(*shown, fill(12, auto=True))["rows"][0]["done"]["by"] == "auto"


def test_one_that_was_showing_when_the_app_closed_ends_there():
    log = result(screen(10, "BUY"), screen(11, "BUY"), screen(40, "WAIT"))
    assert log["rows"][0]["until"].endswith(":41")  # 5:30 ahead of UTC
    assert log["missed"] == 1


def test_older_files_do_not_say_which_option_a_sell_was_for():
    log = result(screen(1, "BUY"), fill(1), screen(2, "HOLD"), screen(3, "SELL"))
    assert (log["rows"][0]["strike"], log["rows"][0]["price"]) == (25_000, None)


def test_the_closed_market_page_lists_them_even_without_trades(tmp_path):
    (tmp_path / "signals").mkdir()
    rows = [screen(10, "BUY"), screen(12, "WAIT")]
    text = "".join(json.dumps(row) + "\n" for row in rows)
    (tmp_path / "signals" / "2026-12-31.jsonl").write_text(text)
    page = review.page(tmp_path / "journal")
    assert "31 December 2026" in page
    assert "Recommended on Nifty 50: 1. Acted on 0, not acted on 1." in page
    assert "Buy call 25,000 at 100.00" in page


def test_the_page_can_load_the_list():
    from display.server import PAGES

    assert PAGES["/signals.js"][0].exists()
