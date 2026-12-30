"""Serve the screen to a window on this computer, and take what you type back."""

import asyncio
import html
import http
import json
import logging
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from websockets import ConnectionClosed
from websockets.asyncio.server import ServerConnection, broadcast, serve
from websockets.datastructures import Headers
from websockets.http11 import Request, Response

from collector import market
from collector.config import CollectorError
from paper.window import Window
from zerodha.reader import Reader

from .auto import Auto
from .desk import Desk

log = logging.getLogger("display")

HOST, PORT = "127.0.0.1", 8770
WEB = Path(__file__).parent / "web"
PAPER_WEB = Path(__file__).parents[1] / "paper" / "web"
PAGES = {
    "/": (WEB / "index.html", "text/html"),
    "/view.css": (WEB / "view.css", "text/css"),
    "/view.js": (WEB / "view.js", "text/javascript"),
    "/replay.js": (WEB / "replay.js", "text/javascript"),
    "/auto.js": (WEB / "auto.js", "text/javascript"),
    "/live.js": (WEB / "live.js", "text/javascript"),
    "/paper": (PAPER_WEB / "index.html", "text/html"),
    "/paper.css": (PAPER_WEB / "paper.css", "text/css"),
    "/paper.js": (PAPER_WEB / "paper.js", "text/javascript"),
}
SIGNALS, PAPER = "/live", "/paper/live"  # live connections of the two windows
SIGN_IN, SIGNED_IN = "/zerodha/login", "/zerodha"  # Zerodha sends the browser to the second
REFRESH_SECONDS = 0.5


def page(_: ServerConnection, request: Request) -> Response | None:
    if request.path in (SIGNALS, PAPER):
        return None  # carry on and open the live connection
    if request.path not in PAGES:
        return Response(http.HTTPStatus.NOT_FOUND, "Not Found", Headers(), b"")
    file, kind = PAGES[request.path]
    return answer(file.read_bytes(), kind)


def answer(body: bytes, kind: str) -> Response:
    headers = Headers(
        {
            "Content-Type": f"{kind}; charset=utf-8",
            "Content-Length": str(len(body)),
            "Cache-Control": "no-store",
            "Connection": "close",
            "Referrer-Policy": "no-referrer",
        }
    )
    return Response(http.HTTPStatus.OK, "OK", headers, body)


class Screen:
    """The signal screen and the paper trading window. Both share one live price feed."""

    def __init__(
        self,
        desk: Desk,
        paper: Window | None = None,
        port: int = PORT,
        zerodha: Reader | None = None,
        clock: Callable[[], datetime] = market.now,
        auto: Auto | None = None,
    ):
        self._own_auto = auto
        self._zerodha, self._clock = zerodha, clock
        self._parts = {SIGNALS: desk} | ({PAPER: paper} if paper else {})
        self._port = port
        self._windows: dict[str, set[ServerConnection]] = {path: set() for path in self._parts}

    async def _page(self, socket: ServerConnection, request: Request) -> Response | None:
        parts = urlsplit(request.path)
        if not self._zerodha or parts.path not in (SIGN_IN, SIGNED_IN):
            return page(socket, request)
        if parts.path == SIGN_IN:
            headers = Headers(
                {
                    "Location": self._zerodha.login_url(),
                    "Content-Length": "0",
                    "Connection": "close",
                }
            )
            return Response(http.HTTPStatus.FOUND, "Found", headers, b"")
        try:
            await self._zerodha.finish_login(dict(parse_qsl(parts.query)))
            title, text = "Signed in to Zerodha", "You can close this tab and go back to the app."
        except CollectorError as error:
            title, text = "Not signed in", str(error)
        body = (
            '<!DOCTYPE html><meta charset="utf-8"><title>Zerodha</title>'
            '<link rel="stylesheet" href="/view.css">'
            f"<h1>{html.escape(title)}</h1><p>{html.escape(text)}</p>"
        )
        return answer(body.encode(), "text/html")

    @property
    def _auto(self) -> Auto | None:
        return self._own_auto

    def _state(self, path: str) -> str:
        now = self._clock()
        state = self._parts[path].snapshot(now)
        if self._auto:
            state["auto"] = self._auto.snapshot(now)
        return json.dumps(state, allow_nan=False)

    def _act(self, path: str, action: dict) -> None:
        if action.get("type") == "auto" and self._auto:
            self._auto.switch(action.get("value"))
        else:
            self._parts[path].act(action, self._clock())

    def _refresh(self) -> None:
        for path, windows in self._windows.items():
            if windows:
                broadcast(windows, self._state(path))

    async def _window(self, socket: ServerConnection) -> None:
        path = socket.request.path
        if path not in self._parts:
            return
        self._windows[path].add(socket)
        try:
            await socket.send(self._state(path))
            async for text in socket:
                try:
                    self._act(path, json.loads(text))
                except CollectorError as error:
                    await socket.send(json.dumps({"problem": str(error)}))
                except (ValueError, AttributeError):
                    log.warning("The screen sent something unreadable")
                self._refresh()
        except ConnectionClosed:
            pass
        finally:
            self._windows[path].discard(socket)

    def _update(self) -> None:
        # Paper orders fill first, so the signal screen shows them straight away.
        for path in (PAPER, SIGNALS):
            if path in self._parts:
                self._parts[path].update(self._clock())
        if self._auto:
            self._auto.update(self._clock())

    async def run(self, ready=lambda url: None) -> None:
        # Only this app's own page may connect, not a website open in another tab.
        own = [f"http://{name}:{self._port}" for name in (HOST, "localhost")]
        async with serve(self._window, HOST, self._port, process_request=self._page, origins=own):
            ready(own[0])
            while True:
                self._update()
                self._refresh()
                await asyncio.sleep(REFRESH_SECONDS)
