"""Alerts on your phone, through the free app ntfy (https://ntfy.sh).

The app on this computer sends each message to ntfy's server under a name that only you know, and
your phone listens to that name. The name is random, because anyone who knows it can read along. So
the messages have the rule, the option and the price, and never your name or your money.
"""

import asyncio
import io
import json
import logging
import secrets
from pathlib import Path

import httpx
import segno

from collector import market
from collector.files import Saver

log = logging.getLogger("display")

SERVER = "https://ntfy.sh"
LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"  # without those that look alike, as you may type it
TRIES = (0, 5, 20, 60)  # seconds to wait before each
WAITING = 20  # the most messages kept while there is no internet


class Phone:
    def __init__(self, file: Path, http: httpx.AsyncClient | None = None):
        self._file, self._http, self._saver = file, http, Saver()
        self._queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue(WAITING)
        self.on, self.topic, self.says = False, "", ""
        self._code = ""
        try:
            saved = json.loads(file.read_text(encoding="utf-8"))
            self.topic, self.on = str(saved["topic"]), saved["on"] is True
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError):
            log.warning("%s could not be read, so alerts on the phone are off", file.name)

    def switch(self, on: bool) -> None:
        if not self.topic:
            self.topic = "alerts-" + "".join(secrets.choice(LETTERS) for _ in range(16))
        self.on, self.says = on, ""
        self._saver.save(self._file, {"topic": self.topic, "on": on})

    def test(self) -> None:
        self.says = "Sending a test."
        self.send("Test", "Alerts from your app arrive on this phone.")

    def send(self, title: str, text: str) -> None:
        if not self.on:
            return
        if self._queue.full():
            self._queue.get_nowait()  # the newest ones matter most
        self._queue.put_nowait((title, text))

    async def run(self) -> None:
        """Sends one message after another. Prices and trades never wait for it."""
        http = self._http or httpx.AsyncClient(timeout=10)
        async with http:
            while True:
                title, text = await self._queue.get()
                self.says = await self._deliver(http, title, text)

    async def _deliver(self, http: httpx.AsyncClient, title: str, text: str) -> str:
        message = {"topic": self.topic, "title": title, "message": text}
        problem = ""
        for wait in TRIES:
            await asyncio.sleep(wait)
            if not self.on:
                return ""
            try:
                answer = await http.post(SERVER, json=message)
            except httpx.HTTPError as error:
                problem = f"ntfy could not be reached ({type(error).__name__})."
                continue
            if answer.is_success:
                return f"Last sent at {market.now():%H:%M}."
            problem = f"ntfy refused it ({answer.status_code})."
            if answer.status_code == 429:
                return "ntfy allows no more messages for now. Its free limit is 250 a day."
            if answer.status_code < 500:
                break
        log.warning("An alert did not reach the phone: %s", problem)
        return f"The last alert was not sent: {problem}"

    def snapshot(self) -> dict:
        self._saver.retry()
        if not self.on:
            return {"on": False}
        return {"on": True, "topic": self.topic, "code": self._picture(), "says": self.says}

    def _picture(self) -> str:
        """A code for the phone's camera. On Android it opens ntfy with the name filled in."""
        if not self._code:
            out = io.BytesIO()
            segno.make(f"ntfy://{SERVER.removeprefix('https://')}/{self.topic}").save(
                out, kind="svg", scale=4, border=3, dark="#000", light="#fff", xmldecl=False
            )
            self._code = out.getvalue().decode()
        return self._code
