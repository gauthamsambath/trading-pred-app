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
from paper.window import SIDES, Window
from zerodha.reader import Reader

from .alerts import Alerts
from .auto import Auto
from .chart import Chart
from .desk import Desk
from .guide import Guide
from .own import RULES_LIVE, RulesPage
from .patterns import Patterns
from .scanner import LIVE as SCANNER_LIVE
from .scanner import Scanner, ScannerPage
from .strategies import LIVE as STRATEGIES_LIVE
from .strategies import Strategies, StrategiesPage
from .trial import Trials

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
    "/alerts.js": (WEB / "alerts.js", "text/javascript"),
    "/models.js": (WEB / "models.js", "text/javascript"),
    "/guide.js": (WEB / "guide.js", "text/javascript"),
    "/rules": (WEB / "rules.html", "text/html"),
    "/rules.css": (WEB / "rules.css", "text/css"),
    "/rules.js": (WEB / "rules.js", "text/javascript"),
    "/strategies": (WEB / "strategies.html", "text/html"),
    "/strategies.css": (WEB / "strategies.css", "text/css"),
    "/strategies.js": (WEB / "strategies.js", "text/javascript"),
    "/parts.js": (WEB / "parts.js", "text/javascript"),
    "/scanner": (WEB / "scanner.html", "text/html"),
    "/scanner.css": (WEB / "scanner.css", "text/css"),
    "/scanner.js": (WEB / "scanner.js", "text/javascript"),
    "/trade.js": (WEB / "trade.js", "text/javascript"),
    "/exit.js": (WEB / "exit.js", "text/javascript"),
    "/patterns.js": (WEB / "patterns.js", "text/javascript"),
    "/signals.js": (WEB / "signals.js", "text/javascript"),
    "/link.js": (WEB / "link.js", "text/javascript"),
    "/live.js": (WEB / "live.js", "text/javascript"),
    "/chart": (WEB / "chart.html", "text/html"),
    "/scalp": (WEB / "scalp.html", "text/html"),
    "/scalp-chart": (WEB / "chart.html", "text/html"),  # the charts inside that page
    "/scalp.css": (WEB / "scalp.css", "text/css"),
    "/scalp.js": (WEB / "scalp.js", "text/javascript"),
    "/chart.css": (WEB / "chart.css", "text/css"),
    "/chart.js": (WEB / "chart.js", "text/javascript"),
    "/indicators.js": (WEB / "indicators.js", "text/javascript"),
    "/klinecharts.js": (WEB / "vendor" / "klinecharts.min.js", "text/javascript"),
    "/paper": (PAPER_WEB / "index.html", "text/html"),
    "/paper.css": (PAPER_WEB / "paper.css", "text/css"),
    "/paper.js": (PAPER_WEB / "paper.js", "text/javascript"),
}
SIGNALS, PAPER = "/live", "/paper/live"  # live connections of the two windows
CHART, BARS = "/chart/live", "/chart/bars"  # a chart adds ?symbol= to both
SIGN_IN, SIGNED_IN = "/zerodha/login", "/zerodha"  # Zerodha sends the browser to the second
REFRESH_SECONDS = 0.5


def page(_: ServerConnection, request: Request) -> Response | None:
    live = (SIGNALS, PAPER, CHART, RULES_LIVE, STRATEGIES_LIVE, SCANNER_LIVE)
    if urlsplit(request.path).path in live:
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


class Unsure(Exception):
    """A buy that is held back until it is confirmed."""


class Screen:
    """The signal screen, the paper trading window and the charts. All share one price feed."""

    def __init__(
        self,
        desk: Desk,
        paper: Window | None = None,
        port: int = PORT,
        zerodha: Reader | None = None,
        clock: Callable[[], datetime] = market.now,
        chart: Chart | None = None,
        auto: Auto | None = None,
        guide: Guide | None = None,
        trials: Trials | None = None,
        home: Path | None = None,
        patterns: Patterns | None = None,
        alerts: Alerts | None = None,
        strategies: Strategies | None = None,
        scanner: Scanner | None = None,
    ):
        """With a `home`, the pages for your own rules and strategies are there too."""
        self._rules = RulesPage(home, self._use_rule, scanner is not None) if home else None
        self._strategies = strategies
        self._strategies_page = (
            StrategiesPage(home, self._rules.tester, strategies, clock) if home else None
        )
        self._scanner_page = ScannerPage(scanner, clock, can_alert=True) if scanner else None
        self._chart, self._own_auto = chart, auto
        self._own_guide, self._own_trials, self._own_desk = guide, trials, desk
        self._own_patterns, self._alerts = patterns, alerts
        self._zerodha, self._clock = zerodha, clock
        self._parts = {SIGNALS: desk} | ({PAPER: paper} if paper else {})
        self._port = port
        self._windows: dict[str, set[ServerConnection]] = {}

    async def _page(self, socket: ServerConnection, request: Request) -> Response | None:
        parts = urlsplit(request.path)
        if self._chart and parts.path == BARS:
            bars = await self._chart.bars(dict(parse_qsl(parts.query)), self._clock())
            return answer(json.dumps(bars, allow_nan=False).encode(), "application/json")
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

    @property
    def _guide(self) -> Guide | None:
        return self._own_guide

    @property
    def _patterns(self) -> Patterns | None:
        return self._own_patterns

    @property
    def _trials(self) -> Trials | None:
        return self._own_trials

    @property
    def _desk(self) -> Desk:
        return self._own_desk

    def _big_chart_open(self) -> bool:
        """Whether a chart is open in a tab of its own. A tab that closes or crashes drops out."""
        charts = (urlsplit(path) for path, windows in self._windows.items() if windows)
        return any(c.path == CHART and "big" in dict(parse_qsl(c.query)) for c in charts)

    def _state(self, path: str) -> str:
        now, parts = self._clock(), urlsplit(path)
        if parts.path == CHART:
            state = self._chart.snapshot(now, dict(parse_qsl(parts.query)).get("symbol", ""))
            state["big"] = self._big_chart_open()
        else:
            state = self._parts[path].snapshot(now)
            if PAPER in self._parts:
                state["selling"] = self._parts[PAPER].selling
            if path == SIGNALS and self._guide:
                state["guide"] = self._guide.snapshot()
            if path == SIGNALS and self._patterns:
                state["patterns"] = self._patterns.snapshot(now)
            if self._auto:
                state["auto"] = self._auto.snapshot(now)
            if PAPER in self._parts:
                state["exit"] = self._desk.exit_sign(now)
                state["models"] = self._desk.model_choices(now)
            if path == PAPER:
                state["signal"] = self._desk.paper_signal()
            if self._alerts:
                state["alerts"] = self._alerts.snapshot()
            if self._trials and path == PAPER:
                state["trials"] = self._trials.snapshot(now)
        return json.dumps(state, allow_nan=False)

    def _warn(self, action: dict) -> None:
        """Hold back a buy by hand that Keep Half would sell again at once, until it is sent a
        second time as sure."""
        side, strike, lots = (action.get(name) for name in ("side", "strike", "lots"))
        if action.get("sure") or side not in SIDES or type(lots) is not int or lots < 1:
            return
        window = self._parts[PAPER].snapshot(self._clock())
        if window["holding"] or window["waiting"]:
            return
        if why := self._desk.paper_no_room(window["id"], side, strike, lots):
            raise Unsure(why)

    def _act(self, path: str, action: dict) -> None:
        if action.get("type") == "auto" and self._auto:
            self._auto.switch(action.get("value"))
        elif action.get("type") == "model" and PAPER in self._parts:
            self._desk.choose_model(action.get("kind"), action.get("value"))
        elif action.get("type") == "guide" and self._guide:
            self._guide.switch(action.get("name"), action.get("value"))
        elif action.get("type") == "alerts" and self._alerts:
            self._alerts.switch(action.get("name"), action.get("value"))
        elif action.get("type") == "pattern" and self._patterns:
            self._patterns.act(action, self._clock())
        elif action.get("type") == "sell_paper" and PAPER in self._parts:
            self._parts[PAPER].act({"type": "sell_held"}, self._clock())
        else:
            if path == PAPER and action.get("type") == "buy":
                self._warn(action)
            self._parts[path].act(action, self._clock())

    def _use_rule(self, id: str) -> None:
        """From the rules page: this rule buys, and it sells what it bought."""
        self._desk.models.look_again(at_once=True)
        for kind in ("buy", "sell"):
            self._desk.choose_model(kind, id)

    def _refresh(self) -> None:
        for path, windows in self._windows.items():
            # A page that sleeps does not read. It gets new prices later, not a pile of old ones.
            reading = [w for w in windows if not w.transport.get_write_buffer_size()]
            if reading:
                broadcast(reading, self._state(path))

    async def _window(self, socket: ServerConnection) -> None:
        path = socket.request.path
        if path == RULES_LIVE and self._rules:
            await self._rules.serve(socket)
            return
        if path == STRATEGIES_LIVE and self._strategies_page:
            await self._strategies_page.serve(socket)
            return
        if path == SCANNER_LIVE and self._scanner_page:
            await self._scanner_page.serve(socket)
            return
        is_chart = self._chart is not None and urlsplit(path).path == CHART
        if path not in self._parts and not is_chart:
            return
        self._windows.setdefault(path, set()).add(socket)
        try:
            await socket.send(self._state(path))
            async for text in socket:
                if is_chart:
                    continue  # a chart only listens
                try:
                    self._act(path, json.loads(text))
                except Unsure as why:
                    await socket.send(json.dumps({"unsure": str(why)}))
                except CollectorError as error:
                    await socket.send(json.dumps({"problem": str(error)}))
                except (ValueError, AttributeError):
                    log.warning("The screen sent something unreadable")
                self._refresh()
        except ConnectionClosed:
            pass
        finally:
            self._windows[path].discard(socket)
            if not self._windows[path]:
                del self._windows[path]

    def _update(self) -> None:
        # Paper orders fill first, so the signal screen shows them straight away.
        for path in (PAPER, SIGNALS):
            if path in self._parts:
                self._parts[path].update(self._clock())
        if self._auto:
            self._auto.update(self._clock())
        if self._guide:
            self._guide.update(self._clock())
        if self._patterns:
            self._patterns.update(self._clock())
        if self._trials:
            self._trials.update(self._clock())
        if self._strategies:
            self._strategies.update(self._clock())
        if self._alerts:
            self._alerts.update(self._clock())

    async def run(self, ready=lambda url: None) -> None:
        # Only this app's own page may connect, not a website open in another tab.
        own = [f"http://{name}:{self._port}" for name in (HOST, "localhost")]
        # No keepalive: on one computer a closed page is noticed anyway, and a sleeping page must
        # not be cut off for being slow to answer.
        async with serve(
            self._window,
            HOST,
            self._port,
            process_request=self._page,
            origins=own,
            ping_interval=None,
        ):
            ready(own[0])
            try:
                while True:
                    self._update()
                    self._refresh()
                    await asyncio.sleep(REFRESH_SECONDS)
            finally:
                if self._rules:
                    self._rules.close()
