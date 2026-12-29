"""Reading trades from a stand-in Zerodha server, and the screen following them."""

import asyncio
import hashlib
import json
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fakes import http_server
from test_display import DAY, SPOT, START, Market

from collector import market
from collector.config import CollectorError
from display.cli import known
from display.desk import Desk
from display.server import Screen
from engine.costs import round_trip
from zerodha.reader import Reader

KEY, SECRET, TOKEN = "app-key", "app-secret", "day-token"
CALL, PUT = "BANKNIFTY27JAN63300CE", "BANKNIFTY27JAN63600PE"
HEADINGS = "instrument_token,exchange_token,tradingsymbol,name,last_price,expiry,strike,tick_size"
LIST = f"""{HEADINGS},lot_size,instrument_type,segment,exchange
1,1,{CALL},BANKNIFTY,0,2027-01-25,63300,0.05,30,CE,NFO-OPT,NFO
2,2,{PUT},BANKNIFTY,0,2027-01-25,63600,0.05,30,PE,NFO-OPT,NFO
3,3,BANKNIFTY27FEB63300CE,BANKNIFTY,0,2027-02-22,63300,0.05,30,CE,NFO-OPT,NFO
4,4,BANKNIFTY27JANFUT,BANKNIFTY,0,2027-01-25,0,0.05,30,FUT,NFO-FUT,NFO
"""


class FakeZerodha:
    def __init__(self):
        self.orders, self.trades, self.paths = [], {}, []
        self.token, self.broken = TOKEN, False

    def http(self, method, path, headers, body):
        self.paths.append((method, path))
        if path == "/session/token":
            form = {k: v[0] for k, v in parse_qs(body.decode()).items()}
            proof = hashlib.sha256(f"{KEY}{form['request_token']}{SECRET}".encode()).hexdigest()
            if form["checksum"] != proof or form["request_token"] != "once":
                return 403, {"status": "error", "error_type": "TokenException"}
            return 200, {"status": "success", "data": {"access_token": self.token}}
        if self.broken:
            return 502, b"<html>Bad gateway</html>"
        if path == "/instruments/NFO":
            return 200, LIST.encode()
        if headers.get("Authorization") != f"token {KEY}:{self.token}":
            return 403, {"status": "error", "error_type": "TokenException"}
        if path == "/orders":
            return 200, {"status": "success", "data": self.orders}
        return 200, {"status": "success", "data": self.trades[path.split("/")[2]]}

    def order(self, action, minutes, price, symbol=CALL, units=30, status="COMPLETE", **other):
        text = f"{START + timedelta(minutes=minutes):%Y-%m-%d %H:%M:%S}"
        order = {
            "order_id": str(len(self.orders) + 1), "status": status, "exchange": "NFO",
            "tradingsymbol": symbol, "transaction_type": action, "quantity": units,
            "filled_quantity": units, "average_price": price, "order_timestamp": text,
            "exchange_timestamp": text, "exchange_update_timestamp": text,
        }  # fmt: skip
        self.orders.append(order | other)


class Following(Market):
    def __init__(self, folder, url):
        super().__init__(folder, mock=False)
        self.folder, self.url = folder, url
        self.restart()

    def restart(self):
        self.reader = Reader(
            self.folder, self.folder / "zerodha", DAY, KEY, SECRET,
            lambda *option: known([self.board], *option), self.url,
        )  # fmt: skip
        self.desk = Desk([self.board], False, self.file, zerodha=self.reader)

    def sign_in(self):
        query = parse_qs(urlsplit(self.reader.login_url()).query)
        state = parse_qs(query["redirect_params"][0])["state"][0]
        answer = {"state": state, "status": "success", "request_token": "once"}
        asyncio.run(self.with_client(lambda: self.reader.finish_login(answer)))

    async def with_client(self, work):
        """Each asyncio.run needs a connection pool of its own."""
        self.reader._http = httpx.AsyncClient(base_url=self.url)
        async with self.reader._http:
            return await work()

    def read(self):
        asyncio.run(self.with_client(self.reader.read))
        self.time += 0.01
        return self.tick(self.time, SPOT)


@pytest.fixture
def zerodha():
    return FakeZerodha()


@pytest.fixture
def m(tmp_path, zerodha):
    with http_server(zerodha.http) as url:
        following = Following(tmp_path, url)
        following.tick(20, SPOT)
        yield following


def test_a_trade_shows_by_itself_with_charges(m, zerodha):
    assert m.desk.snapshot(START)["zerodha"]["sign_in"] is True
    m.sign_in()
    zerodha.order("BUY", 5, 820.0)
    zerodha.order("BUY", 6, 0, status="REJECTED", filled_quantity=0)
    zerodha.order("BUY", 7, 0, status="OPEN", filled_quantity=0)
    state = m.read()
    assert (state["position"]["strike"], state["position"]["entry"]) == (63_300, 820)
    assert state["automatic"] and state["sides"]["call"]["status"] == "HOLD"
    assert "not shown" not in state["zerodha"]["text"]
    zerodha.order("SELL", 9, 850.0)
    state = m.read()
    assert state["position"] is None
    assert state["trades"][0]["bars"] == [5, 9]
    assert state["day"]["result"] == pytest.approx(900 - float(round_trip(820, 850, 30)))
    m.read()
    m.restart()
    state = m.read()
    assert len(state["trades"]) == 1 and state["zerodha"]["sign_in"] is False


def test_it_only_ever_reads(m, zerodha):
    m.sign_in()
    zerodha.order("BUY", 5, 820.0)
    m.read()
    assert [p for p in zerodha.paths if p[0] != "GET"] == [("POST", "/session/token")]


def test_several_options_at_once(m, zerodha):
    m.sign_in()
    zerodha.order("BUY", 5, 825.0)
    zerodha.order("BUY", 6, 960.0, symbol=PUT, units=60)
    state = m.read()
    assert state["others"] == ["Bank Nifty call 63,300"]
    # The put, bought second, is past its stop, so it is the one that must be on screen.
    assert state["position"]["side"] == "put" and state["sides"]["put"]["status"] == "SELL"
    zerodha.order("SELL", 8, 920.0, symbol=PUT, units=30)
    zerodha.order("SELL", 9, 910.0, symbol=PUT, units=30)
    state = m.read()
    assert state["position"]["side"] == "call" and state["others"] == []
    assert [t["lots"] for t in state["trades"]] == [1, 1]
    paid = sum(o["average_price"] * o["filled_quantity"] for o in zerodha.orders[1:2])
    got = sum(o["average_price"] * o["filled_quantity"] for o in zerodha.orders[2:])
    assert state["day"]["result"] < got - paid


def test_what_it_cannot_follow_is_counted_and_never_shown_as_held(m, zerodha):
    m.sign_in()
    zerodha.order("SELL", 3, 820.0)  # sold first
    zerodha.order("BUY", 4, 810.0)  # and this closes it
    zerodha.order("BUY", 5, 500.0, symbol="BANKNIFTY27FEB63300CE")
    zerodha.order("BUY", 6, 1700.0, symbol="HDFCBANK", exchange="NSE", units=1)
    state = m.read()
    assert state["position"] is None and state["trades"] == []
    assert "4 other orders are not shown" in state["zerodha"]["text"]


def test_a_partly_filled_order_uses_its_trades_for_the_price(m, zerodha):
    m.sign_in()
    zerodha.trades["1"] = [
        {"quantity": 30, "average_price": 820.0},
        {"quantity": 30, "average_price": 822.0},
    ]
    zerodha.order("BUY", 5, 0, status="CANCELLED", units=60, quantity=90)
    state = m.read()
    assert (state["position"]["lots"], state["position"]["entry"]) == (2, 821)


def test_zerodhas_record_replaces_typed_trades(m, zerodha):
    m.act(type="buy", side="call", strike=63_300.0, price=819.0, lots=1)
    m.sign_in()
    zerodha.order("BUY", 5, 820.0)
    state = m.read()
    assert state["position"]["entry"] == 820 and state["others"] == []
    with pytest.raises(CollectorError):
        m.act(type="sell", price=830.0)
    assert m.act(type="capital", value=30_000)["day"]["capital"] == 30_000


def test_an_ended_sign_in_asks_again_and_keeps_the_trades(m, zerodha):
    m.sign_in()
    zerodha.order("BUY", 5, 820.0)
    m.read()
    zerodha.token = "tomorrow"

    async def one_round():
        task = asyncio.create_task(m.reader.run())
        await asyncio.sleep(0.3)
        task.cancel()

    asyncio.run(m.with_client(one_round))
    state = m.tick(m.time + 0.01, SPOT)
    assert state["zerodha"]["sign_in"] is True and state["position"]["entry"] == 820
    assert not (m.folder / "data" / "zerodha-session.json").exists()


def test_a_broken_answer_is_reported_and_retried(m, zerodha):
    m.sign_in()
    zerodha.broken = True

    async def two_rounds():
        task = asyncio.create_task(m.reader.run())
        await asyncio.sleep(0.3)
        assert "not answering" in m.reader.trouble
        zerodha.broken = False
        m.reader._wake.set()
        await asyncio.sleep(0.3)
        assert m.reader.linked and not m.reader.trouble
        task.cancel()

    asyncio.run(m.with_client(two_rounds))


def test_the_saved_sign_in_ends_at_six(m, zerodha, monkeypatch):
    m.sign_in()
    m.restart()
    assert m.reader.signed_in
    later = datetime.now(market.IST) + timedelta(days=1)
    monkeypatch.setattr(market, "now", lambda: later)
    m.restart()
    assert not m.reader.signed_in


def test_a_sign_in_from_elsewhere_is_refused(m, zerodha):
    """Otherwise a web page could sign this app in to someone else's account."""
    asyncio.run(_foreign_sign_in(m))
    assert not m.reader.signed_in and zerodha.paths == []


async def _foreign_sign_in(m):
    ready = asyncio.get_running_loop().create_future()
    screen = Screen(m.desk, port=8781, zerodha=m.reader)
    task = asyncio.create_task(screen.run(ready.set_result))
    url = await ready
    async with httpx.AsyncClient() as client:
        answer = "status=success&request_token=once"
        assert "not started from the app" in (await client.get(f"{url}/zerodha?{answer}")).text
        reply = await client.get(f"{url}/zerodha/login")
        assert reply.status_code == 302
        assert reply.headers["location"].startswith("https://kite.zerodha.com/connect/login?v=3")
        page = await client.get(f"{url}/zerodha?{answer}&state=guess")
        assert "Not signed in" in page.text and SECRET not in page.text
    task.cancel()


def test_keys_stay_out_of_what_is_shown_and_saved(m, zerodha):
    m.sign_in()
    zerodha.order("BUY", 5, 820.0)
    text = json.dumps(m.read())
    text += "".join(p.read_text() for p in m.folder.rglob("*.json") if "session" not in p.name)
    assert not any(word in text for word in (KEY, SECRET, TOKEN))
