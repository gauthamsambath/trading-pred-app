"""Serve the screen to a window on this computer, and take what you type back."""

import asyncio
import http
import json
import logging
from pathlib import Path

from websockets import ConnectionClosed
from websockets.asyncio.server import ServerConnection, broadcast, serve
from websockets.datastructures import Headers
from websockets.http11 import Request, Response

from collector import market
from collector.config import CollectorError

from .desk import Desk

log = logging.getLogger("display")

HOST, PORT = "127.0.0.1", 8770
WEB = Path(__file__).parent / "web"
PAGES = {
    "/": ("index.html", "text/html"),
    "/view.css": ("view.css", "text/css"),
    "/view.js": ("view.js", "text/javascript"),
    "/live.js": ("live.js", "text/javascript"),
}
REFRESH_SECONDS = 0.5


def page(_: ServerConnection, request: Request) -> Response | None:
    if request.path == "/live":
        return None  # carry on and open the live connection
    if request.path not in PAGES:
        return Response(http.HTTPStatus.NOT_FOUND, "Not Found", Headers(), b"")
    name, kind = PAGES[request.path]
    body = (WEB / name).read_bytes()
    headers = Headers(
        {
            "Content-Type": f"{kind}; charset=utf-8",
            "Content-Length": str(len(body)),
            "Cache-Control": "no-store",
            "Connection": "close",
        }
    )
    return Response(http.HTTPStatus.OK, "OK", headers, body)


class Screen:
    def __init__(self, desk: Desk, port: int = PORT):
        self._desk, self._port = desk, port
        self._windows: set[ServerConnection] = set()

    def _state(self) -> str:
        return json.dumps(self._desk.snapshot(market.now()), allow_nan=False)

    async def _window(self, socket: ServerConnection) -> None:
        self._windows.add(socket)
        try:
            await socket.send(self._state())
            async for text in socket:
                try:
                    self._desk.act(json.loads(text), market.now())
                except CollectorError as error:
                    await socket.send(json.dumps({"problem": str(error)}))
                except (ValueError, AttributeError):
                    log.warning("The screen sent something unreadable")
                broadcast(self._windows, self._state())
        except ConnectionClosed:
            pass
        finally:
            self._windows.discard(socket)

    async def run(self, ready=lambda url: None) -> None:
        # Only this app's own page may connect, not a website open in another tab.
        own = [f"http://{name}:{self._port}" for name in (HOST, "localhost")]
        async with serve(self._window, HOST, self._port, process_request=page, origins=own):
            ready(own[0])
            while True:
                self._desk.update(market.now())
                broadcast(self._windows, self._state())
                await asyncio.sleep(REFRESH_SECONDS)
