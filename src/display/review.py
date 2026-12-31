"""A page to look back at your trades while the market is closed. It needs no live prices.

It only reads what the app saved. Nothing can be bought, sold or changed from here.
"""

import asyncio
import html
import http
import json
import logging
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from websockets.asyncio.server import ServerConnection, serve
from websockets.datastructures import Headers
from websockets.http11 import Request, Response

from collector import market
from collector.indexes import INDEXES

from .desk import PAPER, ZERODHA, when
from .recommended import Recommended
from .server import HOST, PORT, WEB, answer

log = logging.getLogger("display")

APPS = {PAPER: "Paper", ZERODHA: "Zerodha"}
WHY = {
    "stop": "Stop was hit",
    "target": "Target reached",
    "time": "End of the day",
    "turned": "The market turned",
    "protect": "Fell back to the price paid",
    "trend": "The trend turned",
}
BY = {"you": "by you", "auto": "automatically", "close": "by the app before the close"}
OPENS = 8  # this page closes by itself at 8 am, so that it is never in the way of the live app


def days(folder: Path) -> list[date]:
    """Days with at least one saved trade or recommendation, newest first."""
    names = {f.name[:10] for app in APPS for f in folder.glob(f"????-??-??-{app}.json")}
    found = (date.fromisoformat(name) for name in names)
    traded = {day for day in found if any(_books(folder, day).values())}
    shown = {date.fromisoformat(f.stem) for f in _signals(folder).glob("????-??-??.jsonl")}
    return sorted(traded | shown, reverse=True)


def _signals(folder: Path) -> Path:
    return folder.parent / "signals"


def _recommended(folder: Path, day: date) -> str:
    """What the screen told you to do that day, and whether you did."""
    shown, result = Recommended.read(_signals(folder) / f"{day}.jsonl"), ""
    for name, index in INDEXES.items():
        listed = shown.listed(name)
        if not listed["count"]:
            continue
        rows = "".join(_recommendation(row) for row in listed["rows"])
        missed = listed["count"] - listed["acted"]
        result += (
            f"<details><summary>Recommended on {html.escape(index.name)}: {listed['count']}. "
            f"Acted on {listed['acted']}, not acted on {missed}.</summary>"
            "<table><tr><th>Shown</th><th>Recommended</th><th>Acted on</th></tr>"
            f"{rows}</table></details>"
        )
    return result or "<p>The screen recommended nothing that day.</p>"


def _recommendation(row: dict) -> str:
    until = f"–{row['until']}" if row["until"] not in (None, row["from"]) else ""
    strike = f" {row['strike']:,.0f}" if row["strike"] else ""
    price = f" at {row['price']:,.2f}" if row["price"] else ""
    done, acted = row["done"], "No"
    if done:
        verb = "bought" if row["action"] == "buy" else "sold"
        other = "" if done["strike"] == row["strike"] else f" {done['strike']:,.0f}"
        acted = f"Yes, {verb}{other} {done['time']} at {done['price']:,.2f}, {BY[done['by']]}"
    what = f"{row['action'].title()} {row['side']}{strike}{price}"
    return f"<tr><td>{row['from']}{until}</td><td>{html.escape(what)}</td><td>{acted}</td></tr>"


def _books(folder: Path, day: date) -> dict[str, dict]:
    """What was saved in each trading app, if anything was traded there."""
    result = {}
    for app in APPS:
        try:
            book = json.loads((folder / f"{day}-{app}.json").read_text(encoding="utf-8"))
            if book["trades"] or book["position"]:
                result[app] = book
        except FileNotFoundError:
            continue
        except (OSError, ValueError, KeyError, TypeError) as error:
            log.warning("The %s trades of %s could not be read (%s)", app, day, error)
    return result


def _rupees(value: float) -> str:
    whole = round(value)
    sign = "" if whole == 0 else "−" if whole < 0 else "+"
    digits = str(abs(whole))
    head, tail = digits[:-3], digits[-3:]
    while head:  # 1,23,456
        head, tail = head[:-2], f"{head[-2:]},{tail}"
    return f"{sign}₹{tail}"


def _colour(value: float) -> str:
    return "gain" if round(value) > 0 else "loss" if round(value) < 0 else ""


def _option(row: dict) -> str:
    index = INDEXES.get(row["index"])
    name = index.name if index else row["index"]
    return html.escape(f"{name} {row['side'].title()} {row['strike']:,.0f} × {row['lots']}")


def _section(app: str, book: dict) -> str:
    trades = book["trades"]
    result = sum(trade["rupees"] for trade in trades)
    won = sum(trade["rupees"] > 0 for trade in trades)
    count = f"{len(trades)} trade{'' if len(trades) == 1 else 's'}, {won} in profit"
    rows = "".join(
        f"<tr><td>{when(t['bought_ms'])}–{when(t['sold_ms'])}</td><td>{_option(t)}</td>"
        f"<td>{t['entry']:,.2f}, {t['exit']:,.2f}</td>"
        f"<td>{WHY.get(t.get('why'), '')}</td>"
        f'<td class="{_colour(t["rupees"])}">{_rupees(t["rupees"])}</td></tr>'
        for t in reversed(trades)
    )
    held = ""
    if position := book["position"]:
        paid = f"{position['entry']:,.2f}"
        held = f"<p>Not finished that day: {_option(position)}, bought at {paid}.</p>"
    table = (
        "<table><tr><th>Time</th><th>Option</th><th>Bought, sold</th><th>Why SELL showed</th>"
        f"<th>Result</th></tr>{rows}</table>"
    )
    return (
        f'<section class="book"><h2>{APPS[app]}</h2>'
        f'<div class="result"><b class="{_colour(result)}">{_rupees(result)}</b>'
        f"<span>After charges. {count}.</span></div>{held}{table if trades else ''}</section>"
    )


def page(folder: Path, wanted: str = "") -> str:
    known = days(folder)
    day = next((d for d in known if str(d) == wanted), known[0] if known else None)
    if day is None:
        body = "<p>No trades are saved yet. They show here after your first trading day.</p>"
    else:
        links = "".join(
            f'<option value="{d}"{" selected" if d == day else ""}>'
            f"{d:%A} {d.day} {d:%B %Y}</option>"
            for d in known
        )
        body = (
            f'<form><label for="which">Day</label> <select id="which" name="day" '
            f'onchange="this.form.submit()">{links}</select></form>'
        ) + "".join(_section(app, book) for app, book in _books(folder, day).items())
        body += _recommended(folder, day)
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<title>Your trades</title><link rel="stylesheet" href="/view.css">'
        "<style>form { margin: 16px 0; } select { width: auto; } .book { margin: 24px 0; }"
        " .result { margin: 6px 0 12px; }</style></head><body>"
        '<header><h1>Your trades</h1><strong class="tag">Market closed, view only</strong></header>'
        f"{body}</body></html>"
    )


def closes(now: datetime) -> datetime:
    """The next time it is 8 am."""
    today = market.at(now.date(), OPENS, 0)
    return today if now < today else today + timedelta(days=1)


async def run(folder: Path, ready: Callable[[str], None], port: int = PORT) -> None:
    def reply(_: ServerConnection, request: Request) -> Response:
        parts = urlsplit(request.path)
        if parts.path == "/view.css":
            return answer((WEB / "view.css").read_bytes(), "text/css")
        if parts.path != "/":
            return Response(http.HTTPStatus.NOT_FOUND, "Not Found", Headers(), b"")
        return answer(
            page(folder, dict(parse_qsl(parts.query)).get("day", "")).encode(), "text/html"
        )

    async def nothing(_: ServerConnection) -> None:
        """There is no live connection. Every request is answered above."""

    end = closes(market.now())
    async with serve(nothing, HOST, port, process_request=reply):
        ready(f"http://{HOST}:{port}")
        while market.now() < end:  # in short steps, because the laptop may sleep
            await asyncio.sleep(30)
