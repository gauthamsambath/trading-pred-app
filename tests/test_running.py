"""Your saved rules trading at the same time on paper accounts of their own, and the alerts."""

import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace

import httpx
import pytest
from test_models import replay
from test_own_rules import NEVER, rule
from test_replay import run
from test_trial import START

from collector.config import CollectorError
from display.alerts import Alerts
from display.phone import Phone
from display.recommended import Recommended
from display.running import running_rules
from display.trial import Trials
from engine.own_rules import MOST_RUNNING, Shelf

UP = [{"what": "average", "way": "up", "value": 0}]
TREND = {
    "what": "compare",
    "left": {"of": [{"id": "ema", "length": 5, "candle": 1, "style": "usual", "back": 0}]},
    "is": "crosses_above",
    "right": {"of": [{"id": "ema", "length": 15, "candle": 1, "style": "usual", "back": 0}]},
}


def started(folder, *rules):
    """A replay in which these rules run."""
    shelf = Shelf(folder)
    for one in rules:
        shelf.run(shelf.save(one).id, True)
    return replay(folder, NEVER), shelf


def minutes(account, board):
    return [
        (f.action, f.contract.side, f.contract.strike, (f.time_ms // 1000 - T0(board)) // 60)
        for f in account.fills
    ]


def T0(board):
    return int(board.session.start.timestamp())


def test_rules_run_side_by_side_with_their_own_money(tmp_path):
    one = rule(name="One", side="both", when=UP, first=20, last=200, most=2, hold=10)
    two = rule(name="Two", side="call", when=[TREND], first=30, last=200, stop=8, target=6)
    made, shelf = started(tmp_path, one, two)
    run(made, 75 * 60, 5)
    trials = [trial for trial in made.trials.all if trial.rule.id.startswith("own-")]
    assert [trial.rule.name for trial in trials] == ["One", "Two"]
    assert all(trial.account.fills for trial in trials)
    assert len(trials[0].account.fills) == 4  # two trades at most
    assert not made.window.account.fills  # your own account is not touched
    shown = [row for row in made.trials.snapshot(made.now) if row.get("own")]
    assert [row["name"] for row in shown] == ["One", "Two"] and not shown[0]["stopping"]


@pytest.mark.parametrize(
    "changes",
    [
        {"stop": 5, "target": 6},
        {"stop": 15, "trail": 4, "trail_after": 3},
        {"unit": "percent", "stop": 4, "flip": True},
        {"strike": {"by": "place", "place": -1}, "hold": 7},
    ],
)
def test_it_trades_as_the_rule_does_when_it_is_chosen_in_both_lists(tmp_path, changes):
    mine = rule(name="Mine", side="both", when=[TREND], first=20, last=250, **changes)
    made, shelf = started(tmp_path, mine)
    for kind in ("buy", "sell"):
        made.desk.choose_model(kind, shelf.rules()[0].id)
    made.auto.switch(True)
    run(made, 75 * 60, 5)
    (trial,) = [t for t in made.trials.all if t.rule.id.startswith("own-")]
    board = made.boards[0]
    alone, chosen = minutes(trial.account, board), minutes(made.window.account, board)
    assert len(alone) >= 3 and alone == chosen


def test_a_stopped_rule_sells_what_it_holds_and_then_leaves(tmp_path, monkeypatch):
    monkeypatch.setattr("display.running.LOOK_SECONDS", 0)
    made, shelf = started(tmp_path, rule(name="One", side="both", when=UP, first=20, hold=30))
    run(made, 25 * 60, 5)
    (trial,) = [t for t in made.trials.all if t.rule.id.startswith("own-")]
    assert trial.account.holding
    shelf.run(trial.rule.id, False)
    run(made, 30 * 60, 5)
    assert trial in made.trials.all and trial.stopping and trial.account.holding
    run(made, 60 * 60, 5)
    assert not trial.account.holding and len(trial.account.fills) == 2
    assert trial not in made.trials.all
    shelf.run(trial.rule.id, True)
    assert any(t.rule.id == trial.rule.id for t in made.trials.all)


def test_a_restart_keeps_the_best_price_of_a_trailing_stop(tmp_path):
    mine = rule(name="One", side="both", when=UP, first=20, stop=40, trail=30)
    made, shelf = started(tmp_path, mine)
    run(made, 40 * 60, 5)
    (trial,) = [t for t in made.trials.all if t.rule.id.startswith("own-")]
    assert trial.account.holding and trial._best >= trial.account.holding.price
    folder = trial._state.parents[2]
    board, depth = made.boards[0], lambda contract: None
    again = Trials([board], folder, depth, rules=(), own=running_rules(tmp_path))
    assert again.all[0]._best == trial._best and again.all[0].account.holding


def test_what_the_list_of_running_rules_allows(tmp_path):
    shelf = Shelf(tmp_path)
    ids = [shelf.save(rule(name=f"R{n}", stop=5 + n)).id for n in range(MOST_RUNNING + 1)]
    for id in ids[:-1]:
        shelf.run(id, True)
    shelf.run(ids[0], True)  # twice is once
    assert len(shelf.running()) == MOST_RUNNING
    with pytest.raises(CollectorError, match="At most"):
        shelf.run(ids[-1], True)
    with pytest.raises(CollectorError, match="not here"):
        shelf.run("own-gone", True)
    shelf.remove(ids[0])
    assert ids[0] not in shelf.running() and len(shelf.running()) == MOST_RUNNING - 1


def test_alerts_tell_each_trade_once(tmp_path):
    made, _ = started(tmp_path, rule(name="One", side="both", when=UP, first=20, most=1, hold=5))
    alerts = Alerts(made.desk, made.trials, tmp_path / "alerts.json")
    for _ in range(5, 40 * 60, 5):
        made.move(5)
        alerts.update(made.now)
    told = [(alert.title, alert.text) for alert in alerts.recent]
    assert [title for title, _ in told] == ["One", "One"]
    assert told[0][1].startswith("Bought ") and told[1][1].startswith("Sold ")
    (trial,) = [t for t in made.trials.all if t.rule.id.startswith("own-")]
    made_money = trial.account.cash - trial.account.opening
    assert f"₹{abs(made_money):,.0f}." in told[1][1]
    # Opened again later, it does not tell the same trades a second time.
    later = Alerts(made.desk, made.trials)
    later.update(made.now)
    assert later.recent == []
    json.dumps(alerts.snapshot(), allow_nan=False)


def test_alerts_of_the_screen_are_off_until_you_want_them(tmp_path):
    desk, trials = SimpleNamespace(recommended=Recommended()), SimpleNamespace(all=[])
    off, on = Alerts(desk, trials), Alerts(desk, trials, tmp_path / "a.json")
    on.switch("screen", True)

    def show(minute, call):
        now = START + timedelta(minutes=minute)
        side = {"strike": 25_000.0, "price": 101.5, "held": [25_000.0, 99.0]}
        row = {"type": "minute", "index": "NIFTY", "following": "paper"}
        row |= {"time_ms": int(now.timestamp() * 1000), "call": side | {"shown": call}}
        desk.recommended.add(row | {"put": side | {"shown": ""}})
        off.update(now)
        on.update(now)

    for minute, call in enumerate(("", "BUY", "BUY", "", "BUY", "", "EXIT", "SELL", "", "BUY")):
        show(minute, call)
    assert off.recent == []
    assert [alert.text for alert in on.recent] == [
        "BUY call 25,000 at about ₹101.50.",  # and not again three minutes later
        "SELL call 25,000 at about ₹99.00.",
        "BUY call 25,000 at about ₹101.50.",
    ]
    ids = [alert.id for alert in on.recent]
    assert ids == sorted(set(ids))
    assert Alerts(desk, trials, tmp_path / "a.json").wants["screen"]
    for wrong in (("other", True), ("rules", "yes")):
        with pytest.raises(CollectorError):
            on.switch(*wrong)


def phone(folder, *answers):
    """A phone whose messages end in `sent`, with the answers of the server."""
    sent, left = [], list(answers)

    def server(request):
        sent.append(json.loads(request.content))
        status = left.pop(0) if left else 200
        if status is None:
            raise httpx.ConnectError("no internet")
        return httpx.Response(status)

    http = httpx.AsyncClient(transport=httpx.MockTransport(server))
    return Phone(folder / "phone.json", http), sent


def deliver(made):
    async def play():
        task = asyncio.create_task(made.run())
        for _ in range(50):
            await asyncio.sleep(0.001)
        task.cancel()

    asyncio.run(play())


def test_the_phone_gets_messages_without_your_money(tmp_path):
    made, sent = phone(tmp_path)
    made.send("One", "Nothing may leave before you switch it on.")
    desk, alerts_of = SimpleNamespace(recommended=Recommended()), SimpleNamespace(all=[])
    alerts = Alerts(desk, alerts_of, tmp_path / "a.json", made)
    alerts.switch("phone", True)
    alerts._tell("rules", "One", "Sold call 25,000 on paper at ₹99.00.", START, " It made +₹640.")
    alerts.switch("test", True)
    deliver(made)
    assert [message["title"] for message in sent] == ["One", "Test"]
    assert sent[0]["message"] == "Sold call 25,000 on paper at ₹99.00."
    assert "640" in alerts.recent[0].text and made.says.startswith("Last sent")
    name = made.topic
    assert len(name) == 23 and {message["topic"] for message in sent} == {name}
    shown = alerts.snapshot()["phone"]
    assert shown["code"].startswith("<svg") and shown["topic"] == name
    # The same name after a restart, and after switching it off and on.
    again, _ = phone(tmp_path)
    assert again.on and again.topic == name
    again.switch(False)
    assert again.snapshot() == {"on": False}
    again.switch(True)
    assert again.topic == name


def test_a_message_is_tried_again_when_the_internet_is_gone(tmp_path, monkeypatch):
    monkeypatch.setattr("display.phone.TRIES", (0, 0, 0))
    made, sent = phone(tmp_path, None, 503, 200, 429, None, None, None)
    made.switch(True)
    for title in ("One", "Two", "Three"):
        made.send(title, "text")
        deliver_one = len(sent)
        fresh = httpx.AsyncClient(transport=made._http._transport)
        deliver(made)
        made._http = fresh
        if title == "One":
            assert len(sent) - deliver_one == 3 and made.says.startswith("Last sent")
        if title == "Two":
            assert len(sent) - deliver_one == 1 and "250 a day" in made.says
    assert "could not be reached" in made.says
    for n in range(30):  # nothing is sent meanwhile, and only the newest are kept
        made.send(str(n), "text")
    deliver(made)
    assert [message["title"] for message in sent[-20:]] == [str(n) for n in range(10, 30)]
