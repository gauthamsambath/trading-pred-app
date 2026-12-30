"""Today's option trades from Zerodha, for the signal screen to follow.

It only ever asks for the list of orders. Zerodha ends every sign-in at 6 am, so you sign in once
a day, on Zerodha's own page. Your password never reaches this program.
"""

import asyncio
import csv
import hashlib
import io
import json
import logging
import os
import secrets
from collections.abc import Callable
from contextlib import suppress
from dataclasses import asdict, replace
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode

import httpx

from collector import market
from collector.config import CollectorError
from collector.files import Saver
from paper.account import charges
from paper.fills import BUY, SELL, Contract, Fill

log = logging.getLogger("zerodha")

API = "https://api.kite.trade"
LOGIN = "https://kite.zerodha.com/connect/login"
EVERY_SECONDS = 2
ENDED = ("COMPLETE", "CANCELLED", "REJECTED")  # nothing more can fill after these
SIDES = {"CE": "call", "PE": "put"}


class SignInError(Exception):
    """Zerodha no longer accepts the sign-in."""


class Reader:
    """A `TradeSource`. `known` finds the contract the screen follows, or None for any other."""

    def __init__(
        self,
        home: Path,
        folder: Path,
        day: date,
        key: str,
        secret: str,
        known: Callable[[str, str, float, str], Contract | None],
        api: str = API,
    ):
        self._key, self._secret, self._known = key, secret, known
        self._session = home / "data" / "zerodha-session.json"
        self._file = folder / f"{day}.json"
        self._day = day
        self._saver = Saver()
        self._http = httpx.AsyncClient(base_url=api, timeout=10, headers={"X-Kite-Version": "3"})
        self._contracts: dict[str, tuple[Contract | None, int]] | None = None
        self._state: str | None = None  # proves that a sign-in was started from this app
        self._token = self._saved_token()
        self._wake = asyncio.Event()
        self.trouble = ""
        self.fills: list[Fill] = []
        self.linked = False  # today's trades have been read at least once
        self.left_out = 0  # trades today that the screen cannot follow
        self._done: list[str] = []  # orders already dealt with
        self._owned: dict[str, int] = {}  # lots bought today and not yet sold
        self._written: dict[str, int] = {}  # lots sold first, which a later buy closes
        self._load()
        self._saved = len(self._done), self.linked

    # Signing in

    @property
    def signed_in(self) -> bool:
        return self._token is not None

    def login_url(self) -> str:
        self._state = secrets.token_urlsafe(16)
        extra = urlencode({"state": self._state})
        return f"{LOGIN}?{urlencode({'v': 3, 'api_key': self._key, 'redirect_params': extra})}"

    async def finish_login(self, answer: dict[str, str]) -> None:
        """Zerodha sends the browser back with a code that works once, for a few minutes."""
        expected, self._state = self._state, None
        given = answer.get("state", "")
        if not expected or not secrets.compare_digest(given.encode(), expected.encode()):
            raise CollectorError("This sign-in was not started from the app. Please try again.")
        code = answer.get("request_token", "")
        if answer.get("status") != "success" or not code:
            raise CollectorError("Zerodha did not complete the sign-in. Please try again.")
        proof = hashlib.sha256((self._key + code + self._secret).encode()).hexdigest()
        form = {"api_key": self._key, "request_token": code, "checksum": proof}
        try:
            reply = await self._http.post("/session/token", data=form)
            token = reply.json()["data"]["access_token"] if reply.is_success else None
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            raise CollectorError("Zerodha could not be reached. Please try again.") from None
        if not token:
            raise CollectorError(
                "Zerodha refused the sign-in. Check api_key and api_secret in secrets.toml."
            )
        self._token, self.trouble = token, ""
        saved = {"access_token": token, "api_key": self._key, "ends": self._ends().isoformat()}
        try:
            self._session.parent.mkdir(parents=True, exist_ok=True)
            self._session.write_text(json.dumps(saved), encoding="utf-8")
            os.chmod(self._session, 0o600)
        except OSError:
            log.warning("The sign-in works, but was not saved for the next time the app opens")
        self._wake.set()

    @staticmethod
    def _ends() -> datetime:
        now = market.now()
        six = now.replace(hour=6, minute=0, second=0, microsecond=0)
        return six if now < six else six + timedelta(days=1)

    def _saved_token(self) -> str | None:
        try:
            saved = json.loads(self._session.read_text(encoding="utf-8"))
            good = saved["api_key"] == self._key
            return (
                saved["access_token"]
                if good and market.now() < datetime.fromisoformat(saved["ends"])
                else None
            )
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _forget(self) -> None:
        self._token = None
        with suppress(OSError):  # Zerodha refuses an old token again, so it can wait
            self._session.unlink(missing_ok=True)

    # Reading

    async def run(self) -> None:
        while True:
            self._wake.clear()
            if self._token:
                try:
                    await self.read()
                    self.trouble = ""
                except SignInError:
                    self._forget()
                except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
                    if not self.trouble:
                        log.warning("Zerodha's trades could not be read (%s)", type(error).__name__)
                    self.trouble = "Zerodha is not answering. Trying again."
            try:
                async with asyncio.timeout(EVERY_SECONDS):
                    await self._wake.wait()
            except TimeoutError:
                pass

    async def _get(self, path: str) -> list[dict]:
        headers = {"Authorization": f"token {self._key}:{self._token}"}
        reply = await self._http.get(path, headers=headers)
        if reply.status_code == 403:
            raise SignInError
        reply.raise_for_status()
        return reply.json()["data"] or []

    async def read(self) -> None:
        if self._contracts is None:
            await self._read_contracts()
        found = []
        for order in await self._get("/orders"):
            if order["order_id"] in self._done or order["status"] not in ENDED:
                continue
            found.append((order, self._time(order)))
        for order, moment in sorted(found, key=lambda pair: pair[1]):
            price = await self._price(order)
            self._take(order, moment, price)
            self._done.append(order["order_id"])
        self.linked = True
        if self._saved != (len(self._done), True):
            self._save()

    async def _price(self, order: dict) -> float:
        """Zerodha promises an average only for complete orders, so work out the others."""
        if not order["filled_quantity"] or order["average_price"]:
            return order["average_price"]
        trades = await self._get(f"/orders/{order['order_id']}/trades")
        units = sum(t["quantity"] for t in trades)
        return sum(t["quantity"] * t["average_price"] for t in trades) / units

    @staticmethod
    def _time(order: dict) -> datetime:
        names = ("exchange_update_timestamp", "exchange_timestamp", "order_timestamp")
        text = next(order[name] for name in names if order.get(name))
        return datetime.fromisoformat(text).replace(tzinfo=market.IST)

    async def _read_contracts(self) -> None:
        """Zerodha's own list says which option each trading symbol is."""
        reply = await self._http.get("/instruments/NFO", timeout=60)
        reply.raise_for_status()
        contracts = {}
        for row in csv.DictReader(io.StringIO(reply.text)):
            side = SIDES.get(row["instrument_type"])
            contract = side and self._known(row["name"], side, float(row["strike"]), row["expiry"])
            if contract:
                contracts[row["tradingsymbol"]] = (contract, int(row["lot_size"]))
        if not contracts:
            raise ValueError("Zerodha's list has none of today's options")
        self._contracts = contracts

    def _take(self, order: dict, moment: datetime, price: float) -> None:
        units, symbol = order["filled_quantity"], order["tradingsymbol"]
        if not units:
            return
        contract, lot = self._contracts.get(symbol, (None, 0))
        if contract is None or order["exchange"] != "NFO":
            self.left_out += 1
            return
        lots, buying = units // lot, order["transaction_type"] == "BUY"
        # A sale of something not bought today, such as option writing, is not a trade this screen
        # can follow. Neither is the purchase that closes it.
        first, other = (self._written, self._owned) if buying else (self._owned, self._written)
        matched = min(lots, first.get(symbol, 0))
        rest = lots - matched
        if matched:
            first[symbol] -= matched
        if rest:
            other[symbol] = other.get(symbol, 0) + rest
        shown = rest if buying else matched
        if shown < lots:
            self.left_out += 1
        if shown:
            action = BUY if buying else SELL
            asked = datetime.fromisoformat(order["order_timestamp"]).replace(tzinfo=market.IST)
            fee = charges(action, price, units) * shown / lots
            fill = Fill(
                f"zerodha-{order['order_id']}", _ms(moment), action, contract, shown, price, fee,
                _ms(asked),
            )  # fmt: skip
            self.fills.append(fill)

    # Kept on disk, so that a restart does not count anything twice

    def _save(self) -> None:
        values = {
            "done": self._done,
            "owned": self._owned,
            "written": self._written,
            "left_out": self.left_out,
            "fills": [asdict(fill) for fill in self.fills],
        }
        if self._saver.save(self._file, values):
            self._saved = len(self._done), self.linked  # otherwise the next reading tries again

    def _load(self) -> None:
        if not self._file.exists():
            return
        saved = json.loads(self._file.read_text(encoding="utf-8"))
        self._done, self.left_out = saved["done"], saved["left_out"]
        self._owned, self._written = saved["owned"], saved["written"]
        fills = [Fill(**row) for row in saved["fills"]]
        self.fills = [replace(f, contract=Contract(**f.contract)) for f in fills]
        self.linked = True


def _ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)
