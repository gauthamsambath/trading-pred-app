"""The scanner page: live lists of shares and indexes, ready-made scans and your own, and what
happened after a scan in the past.

The candles come from Upstox's public addresses, which need no token. One share after another is
read again, slowly enough to stay below Upstox's limits. In the live app the newest prices come
from its price feed as well, while the page is open.
"""

import asyncio
import io
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx
import numpy as np
from websockets import ConnectionClosed
from websockets.asyncio.server import ServerConnection

from collector import market
from collector.config import CollectorError, Config
from collector.files import swap, write_text
from collector.indexes import BANKNIFTY, NIFTY
from collector.upstox.api import UpstoxApi, open_upstox
from collector.upstox.instruments import Instrument
from engine.parts import catalogue
from engine.shares import (
    MOST_PARTS,
    READY,
    Prices,
    Scan,
    bars,
    found,
    levels,
    on_days_only,
    past,
    read,
    technicals,
    words,
)
from engine.track import DAY

log = logging.getLogger("display")

LIVE = "/scanner/live"
SECTORS = (
    "Nifty Next 50", "NIFTY MIDCAP 100", "NIFTY SMLCAP 100", "Nifty Auto", "Nifty Energy",
    "Nifty Fin Service", "Nifty FMCG", "Nifty Infra", "Nifty IT", "Nifty Media", "Nifty Metal",
    "Nifty Pharma", "Nifty PSU Bank", "Nifty Pvt Bank", "Nifty Realty",
)  # fmt: skip
YEARS, MINUTE_DAYS = 9, 27  # Upstox sends at most ten years of days and a month of minutes
# Upstox allows 2,000 requests in 30 minutes. This leaves room for the first download.
PAUSE_SECONDS, FIRST_PAUSE, BLOCKED_SECONDS = 1.5, 0.3, 60
AWAKE_SECONDS = 120  # goes on reading for this long after the page was closed
SHOW_SECONDS = 1
TELL_MS = 30_000  # alerts of one scan are put together for this long
MOST_LISTS, MOST_IN_LIST, MOST_SCANS, MOST_EXTRA = 10, 50, 30, 80
SUMMARY_SIZES = (5, 15, 60, DAY)
CHART_SIZES = (5, 15, 60, DAY)


@dataclass(frozen=True)
class News:
    title: str
    text: str
    more: str = ""


class SavedScans:
    """Your lists and scans, in one small file. Another open window may change it too."""

    def __init__(self, home: Path):
        folder = home / "data" / "engine" / "scanner"
        self._file, self._tests = folder / "scanner.json", folder / "tested.json"

    def _read(self, file: Path) -> dict:
        try:
            values = json.loads(file.read_text(encoding="utf-8"))
            return values if isinstance(values, dict) else {}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            log.warning("%s could not be read", file.name)
            return {}

    def lists(self) -> dict[str, list[str]]:
        lists = self._read(self._file).get("lists")
        if not isinstance(lists, dict):
            return {"My list": []}
        return {
            str(name): [s for s in symbols if isinstance(s, str)][:MOST_IN_LIST]
            for name, symbols in lists.items()
            if isinstance(symbols, list)
        } or {"My list": []}

    def scans(self) -> list[Scan]:
        scans = []
        for values in self._read(self._file).get("scans", []):
            try:
                scans.append(read(values))
            except CollectorError:
                log.warning("A saved scan could not be read, so it is left out")
        return scans

    def alerts(self) -> list[str]:
        """The scans that tell you when a share is new in them."""
        wanted = self._read(self._file).get("alerts", [])
        known = {scan.id for scan in [*READY, *self.scans()]}
        return [id for id in wanted if id in known]

    def _write(self, **changes) -> None:
        values = {
            "lists": self.lists(),
            "scans": [_plain(scan) for scan in self.scans()],
            "alerts": self.alerts(),
        } | changes
        write_text(self._file, json.dumps(values, indent=1))

    def save(self, scan: Scan) -> str:
        if not scan.name:
            raise CollectorError("Give the scan a name.")
        others = self.scans()
        if len(others) >= MOST_SCANS:
            raise CollectorError(f"You can keep {MOST_SCANS} scans. Remove one first.")
        if any(s.name.casefold() == scan.name.casefold() for s in [*READY, *others]):
            raise CollectorError("There already is a scan with that name.")
        id = f"c{time.time_ns() // 1_000_000}"
        self._write(scans=[_plain(s) for s in others] + [_plain(scan) | {"id": id}])
        return id

    def remove(self, id: str) -> None:
        self._write(
            scans=[_plain(s) for s in self.scans() if s.id != id],
            alerts=[a for a in self.alerts() if a != id],
        )

    def alert(self, id: str, on: bool) -> None:
        others = [a for a in self.alerts() if a != id]
        if on and id not in {scan.id for scan in [*READY, *self.scans()]}:
            raise CollectorError("That scan is not there any more.")
        self._write(alerts=[*others, id] if on else others)

    def change(self, name: str, symbol: str, on: bool) -> None:
        lists = self.lists()
        if name not in lists:
            raise CollectorError("That list is not there any more.")
        rest = [s for s in lists[name] if s != symbol]
        if on and len(rest) >= MOST_IN_LIST:
            raise CollectorError(f"A list holds at most {MOST_IN_LIST} shares.")
        self._write(lists=lists | {name: [*rest, symbol] if on else rest})

    def new_list(self, name) -> None:
        name, lists = str(name or "").strip(), self.lists()
        if not 1 <= len(name) <= 30:
            raise CollectorError("Give the list a name of 30 letters or fewer.")
        if name.casefold() in {n.casefold() for n in lists}:
            raise CollectorError("You already have a list with that name.")
        if len(lists) >= MOST_LISTS:
            raise CollectorError(f"You can keep {MOST_LISTS} lists.")
        self._write(lists=lists | {name: []})

    def remove_list(self, name: str) -> None:
        self._write(lists={n: s for n, s in self.lists().items() if n != name})

    def tested(self) -> int:
        marks = self._read(self._tests).get("marks", [])
        return len(marks) if isinstance(marks, list) else 0

    def count(self, scan: Scan) -> int:
        marks = self._read(self._tests).get("marks", [])
        mark = json.dumps(scan.parts, sort_keys=True)
        if mark not in marks:
            marks = [*marks, mark]
            write_text(self._tests, json.dumps({"marks": marks}))
        return len(marks)


def _plain(scan: Scan) -> dict:
    return {"name": scan.name, "parts": list(scan.parts), "id": scan.id}


class Scanner:
    def __init__(
        self,
        api: UpstoxApi,
        folder: Path,
        saved: SavedScans,
        source: str,
        clock: Callable[[], datetime] = market.now,
    ):
        """`folder` keeps the past candles until the next day."""
        self._api, self._folder, self._clock = api, folder, clock
        self.saved, self.source = saved, source
        self.known: dict[str, Instrument] = {}  # every share and index that can be added
        self.names: dict[str, str] = {}
        self.groups: dict[str, list[str]] = {}
        self.prices: dict[str, Prices] = {}
        self.hits: dict[str, dict[str, int]] = {}  # scan, symbol, and since when
        self.news: list[News] = []
        self.note = ""
        self._quotes: dict[str, dict] = {}
        self._live: dict[str, tuple[float, int]] = {}  # from the price feed: price and time
        self._read_at: dict[str, float] = {}
        self._complete: set[str] = set()  # read after the market closed
        self._day: date | None = None
        self._asked = -AWAKE_SECONDS
        self._looked: dict[str, set[str]] = {}  # scan, and the symbols it was asked about
        self._told: dict[str, set[str]] = {}
        self._waiting: dict[str, tuple[int, list[str]]] = {}
        self._scans: list[Scan] = []
        self._alerts: list[str] = []
        self._next_look = 0.0
        self._wanted: list[str] = []

    # What is read

    def awake(self) -> None:
        """The page is open."""
        self._asked = time.monotonic()

    @property
    def open(self) -> bool:
        return time.monotonic() - self._asked < AWAKE_SECONDS

    def _look(self) -> None:
        """Your lists and scans, which another window may have changed."""
        if time.monotonic() < self._next_look:
            return
        self._next_look = time.monotonic() + 3
        self._alerts = self.saved.alerts()
        self._scans = [*READY, *self.saved.scans()]
        mine = [s for symbols in self.saved.lists().values() for s in symbols if s in self.known]
        fixed = [s for symbols in self.groups.values() for s in symbols]
        extra = [s for s in dict.fromkeys(mine) if s not in set(fixed)][:MOST_EXTRA]
        self._wanted = list(dict.fromkeys([*fixed, *extra]))

    def changed(self) -> None:
        self._next_look = 0.0
        self._look()
        for scan in self._scans:
            if scan.id not in self._looked:
                for symbol in self.prices:
                    self._ask(scan, symbol)

    def feed_wants(self) -> list[Instrument]:
        """What the price feed of the live app should follow for the page."""
        return [self.known[s] for s in self._wanted] if self.open else []

    def feed(self, rows: list[dict], now: datetime) -> None:
        keys = {self.known[s].key: s for s in self._wanted} if self.open else {}
        for row in rows:
            if row["price"] and row["key"] in keys:
                self._live[keys[row["key"]]] = float(row["price"]), int(now.timestamp() * 1000)

    async def run(self) -> None:
        while True:
            self._look()
            if not self.open and not self._alerts:
                await asyncio.sleep(1)
                continue
            try:
                pause = await self._step()
                self.note = ""
            except httpx.HTTPStatusError as error:
                if error.response.status_code != 429:
                    log.info("The scanner got no answer (%s)", error.response.status_code)
                self.note = "Upstox did not send some prices. Trying again."
                pause = BLOCKED_SECONDS
            except (httpx.HTTPError, CollectorError, OSError, KeyError, ValueError) as error:
                log.info("The scanner could not read prices (%s)", type(error).__name__)
                self.note = "Upstox did not send some prices. Trying again."
                pause = 10
            except Exception:  # the live app runs in the same place, and must never stop for this
                log.exception("The scanner had a problem")
                self.note = "The scanner had a problem. Trying again."
                pause = 30
            self._send_news()
            await asyncio.sleep(pause)

    async def _step(self) -> float:
        now = self._clock()
        if self._day != now.date():
            await self._new_day(now.date())
            self._next_look = 0.0
            self._look()
        for symbol in self._wanted:
            if symbol not in self.prices:
                try:
                    asked = await self._load(symbol, now.date())
                    await self._refresh(symbol, now)
                except httpx.HTTPStatusError as error:
                    if error.response.status_code == 429:
                        raise
                    log.info("There are no prices of %s", symbol)  # new, or not traded
                    self.prices[symbol] = Prices([], np.zeros((0, 5)), [])
                    self._complete.add(symbol)
                    asked = True
                return FIRST_PAUSE if asked else 0.02
        open_ = now.weekday() < 5 and market.at(now.date(), 9, 15) <= now
        left = [s for s in self._wanted if s not in self._complete] if open_ else []
        if not left:
            return 2
        oldest = min(left, key=lambda s: self._read_at.get(s, 0))
        await self._refresh(oldest, now)
        return PAUSE_SECONDS

    async def _new_day(self, today: date) -> None:
        rows = await self._api.instruments()
        known, names = {}, {}
        for row in rows:
            segment, kind = row.get("segment"), row.get("instrument_type")
            symbol, key = row.get("trading_symbol"), row.get("instrument_key")
            if segment == "NSE_EQ" and kind in ("EQ", "BE"):
                known[symbol] = Instrument(key, symbol, "EQ")
                names[symbol] = row.get("short_name") or row.get("name") or symbol
            elif segment == "NSE_INDEX" and "VIX" not in key:
                name = key.split("|")[1]
                known[name] = Instrument(key, name, "INDEX")
                names[name] = name
        for index in (NIFTY, BANKNIFTY):  # the practice file has no indexes
            name = index.key.split("|")[1]
            known.setdefault(name, Instrument(index.key, name, "INDEX"))
            names[name] = index.name
        nifty, bank = (i.key.split("|")[1] for i in (NIFTY, BANKNIFTY))
        self.groups = {
            "Nifty 50 shares": [s for s in NIFTY.stocks if s in known],
            "Bank shares": [s for s in BANKNIFTY.stocks if s in known],
            "Indexes": [s for s in (nifty, bank, *SECTORS) if s in known],
        }
        self.known, self.names, self._day = known, names, today
        self.prices, self._quotes, self._live, self._read_at = {}, {}, {}, {}
        self.hits, self._looked, self._told, self._waiting = {}, {}, {}, {}
        self._complete = set()

    async def _load(self, symbol: str, today: date) -> bool:
        """The past candles, from this computer if they were read today. False if they were."""
        key = self.known[symbol].key
        file = self._folder / f"{''.join(c if c.isalnum() else '_' for c in key)}.npz"
        stored = await asyncio.to_thread(_stored, file, today)
        asked = stored is None
        if stored is None:
            last = today - timedelta(days=1)
            daily = await self._api.candles(key, "days", today - timedelta(days=365 * YEARS), last)
            first = today - timedelta(days=MINUTE_DAYS)
            minutes = await self._api.candles(key, "minutes", first, last)
            daily = sorted(row for row in daily if min(row[1:5]) > 0)
            stored = [t.date() for t, *_ in daily], [row[1:] for row in daily], minutes
            await asyncio.to_thread(_store, file, today, *stored)
        self.prices[symbol] = await asyncio.to_thread(Prices, *stored)
        return asked

    async def _refresh(self, symbol: str, now: datetime) -> None:
        self._read_at[symbol] = time.monotonic()
        minutes = await self._api.candles_today(self.known[symbol].key)
        prices = self.prices[symbol]
        prices.today([m for m in minutes if m[0].date() == now.date() and min(m[1:5]) > 0])
        if now >= market.at(now.date(), 15, 50) or now.weekday() > 4:
            self._complete.add(symbol)
        self._quotes.pop(symbol, None)
        if quote := prices.quote():
            self._quotes[symbol] = quote
            for scan in self._scans:
                self._ask(scan, symbol)

    # Scans

    def _ask(self, scan: Scan, symbol: str) -> None:
        if symbol not in self._quotes:
            return
        now_ms = int(self._clock().timestamp() * 1000)
        hits = self.hits.setdefault(scan.id, {})
        looked = self._looked.setdefault(scan.id, set())
        true = self._found(scan, symbol)
        if not true:
            hits.pop(symbol, None)
        elif symbol not in hits:
            hits[symbol] = now_ms if symbol in looked else 0  # 0: it was so from the start
            told = self._told.setdefault(scan.id, set())
            if symbol in looked and scan.id in self._alerts and symbol not in told:
                told.add(symbol)
                self._waiting.setdefault(scan.id, (now_ms, []))[1].append(symbol)
        looked.add(symbol)

    def _found(self, scan: Scan, symbol: str) -> bool:
        try:
            return found(self.prices[symbol], scan)
        except (ValueError, IndexError) as error:  # too few candles for what it asks
            log.debug("%s could not be asked about %s: %s", scan.name, symbol, error)
            return False

    def _send_news(self) -> None:
        now_ms = int(self._clock().timestamp() * 1000)
        names = {scan.id: scan.name for scan in self._scans}
        for id, (since, symbols) in list(self._waiting.items()):
            if now_ms - since < TELL_MS:
                continue
            del self._waiting[id]
            told = [f"{s} at ₹{self._quotes[s]['price']:,.2f}" for s in symbols[:3]]
            more = f" and {len(symbols) - 3} more" if len(symbols) > 3 else ""
            if id in names:
                self.news.append(News(f"Scan: {names[id]}", f"{', '.join(told)}{more}."))
        self.news = self.news[-20:]  # nobody listens on the page without the app

    def check(self, scan: Scan) -> list[str]:
        """The symbols it is true for now, for a scan that is not saved."""
        return [symbol for symbol in list(self._quotes) if self._found(scan, symbol)]

    # For the page

    def quotes(self) -> dict[str, dict]:
        out = {}
        for symbol, quote in self._quotes.items():
            price, _ = self._live.get(symbol, (quote["price"], 0))
            row = quote | {
                "price": price,
                "high": max(quote["high"], price),
                "low": min(quote["low"], price),
                "change": 100 * (price / quote["before"] - 1),
            }
            out[symbol] = {k: round(v, 4) if isinstance(v, float) else v for k, v in row.items()}
        return out

    def snapshot(self, now: datetime) -> dict:
        ready = sum(s in self.prices for s in self._wanted)
        ages = [self._read_at[s] for s in self._wanted if s in self._read_at]
        return {
            "time": f"{now:%I:%M:%S %p}".lstrip("0").lower(),
            "source": self.source,
            "note": self.note,
            "ready": ready,
            "count": len(self._wanted),
            "oldest": round(time.monotonic() - min(ages)) if ages else None,
            "finished": bool(self._wanted) and self._complete.issuperset(self._wanted),
            "quotes": self.quotes(),
            "hits": self.hits,
        }

    def picture(self, symbol: str, size: int) -> dict | None:
        """One share for its own panel: chart, summary and levels."""
        prices = self.prices.get(symbol)
        if prices is None or symbol not in self._quotes:
            return None
        return {
            "symbol": symbol,
            "name": self.names.get(symbol, symbol),
            "size": size,
            "bars": bars(prices, size),
            "technicals": [technicals(prices, s) for s in SUMMARY_SIZES],
            "levels": levels(prices),
        }


def own_scanner(config: Config) -> Scanner:
    """For the app, or for the rules page without it."""
    # The token is not needed here, and it stays free for the price feed.
    api = open_upstox(config) if config.mock else UpstoxApi("")
    source = "Simulated prices" if config.mock else "Upstox prices"
    return Scanner(api, config.live_dir / "shares", SavedScans(config.home), source)


def _stored(file: Path, today: date) -> tuple | None:
    try:
        with np.load(file) as saved:
            if int(saved["day"]) != today.toordinal():
                return None
            days = [date.fromordinal(int(n)) for n in saved["days"]]
            times = [datetime.fromtimestamp(t, market.IST) for t in saved["times"].tolist()]
            rows = [(t, *row) for t, row in zip(times, saved["minutes"].tolist(), strict=True)]
            return days, saved["daily"], rows
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError):
        log.info("%s could not be read, so it is fetched again", file.name)
        return None


def _store(file: Path, today: date, days: list[date], daily: list, minutes: list[tuple]) -> None:
    memory = io.BytesIO()
    np.savez_compressed(
        memory,
        day=today.toordinal(),
        days=np.array([day.toordinal() for day in days], int),
        daily=np.array(daily, float).reshape(-1, 5),
        times=np.array([int(t.timestamp()) for t, *_ in minutes], np.int64),
        minutes=np.array([row for _, *row in minutes], float).reshape(-1, 5),
    )
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        temporary = file.with_suffix(".tmp")
        temporary.write_bytes(memory.getvalue())
        swap(temporary, file)
    except OSError as error:
        log.info("%s could not be saved (%s)", file.name, error)


class ScannerPage:
    """Browser windows talk to `serve`."""

    def __init__(self, scanner: Scanner, clock=market.now, can_alert: bool = False):
        self._scanner, self._clock, self._can_alert = scanner, clock, can_alert

    def _state(self) -> dict:
        saved = self._scanner.saved
        return {
            "lists": saved.lists(),
            "mine": [_shown(scan) for scan in saved.scans()],
            "alerts": saved.alerts(),
            "tested": saved.tested(),
        }

    def _groups(self) -> dict:
        return {"groups": self._scanner.groups, "names": self._shown_names()}

    def _shown_names(self) -> dict[str, str]:
        return {s: self._scanner.names[s] for s in self._scanner.prices if s in self._scanner.names}

    async def serve(self, socket: ServerConnection) -> None:
        picked: dict = {"symbol": None, "size": DAY}
        scanner = self._scanner

        async def send(**message) -> None:
            await socket.send(json.dumps(message, allow_nan=False))

        async def show() -> None:
            sent_names, sent_picture = None, None
            while True:
                scanner.awake()
                if not socket.transport.get_write_buffer_size():  # a page that sleeps gets none
                    message = {"live": scanner.snapshot(self._clock())}
                    if sent_names != (names := (len(scanner.prices), len(scanner.groups))):
                        sent_names = names
                        message |= self._groups()
                    wanted = (*picked.values(), scanner._read_at.get(picked["symbol"]))
                    if picked["symbol"] and sent_picture != wanted:
                        picture = await asyncio.to_thread(scanner.picture, *picked.values())
                        if picture:
                            sent_picture = wanted
                            message["picture"] = picture
                    await send(**message)
                await asyncio.sleep(SHOW_SECONDS)

        showing = None
        try:
            await send(
                ready=[_shown(scan) for scan in READY], parts=catalogue(shares=True),
                most=MOST_PARTS, can_alert=self._can_alert, **self._state(),
            )  # fmt: skip
            showing = asyncio.create_task(show())
            async for text in socket:
                try:
                    await self._act(json.loads(text), picked, send)
                except CollectorError as error:
                    await send(problem=str(error))
                except (ValueError, AttributeError, TypeError, KeyError):
                    log.warning("The scanner page sent something unreadable")
        except ConnectionClosed:
            pass
        finally:
            if showing:
                showing.cancel()

    async def _act(self, action: dict, picked: dict, send) -> None:
        kind, scanner = action.get("type"), self._scanner
        saved = scanner.saved
        if kind == "pick":
            symbol, size = action.get("symbol"), action.get("size")
            picked["symbol"] = symbol if symbol in scanner.known else None
            picked["size"] = size if size in CHART_SIZES else DAY
        elif kind == "draft":  # while you are still changing it
            try:
                scan = read(action.get("scan"))
            except CollectorError as error:
                await send(draft={"problem": str(error)})
                return
            hits = await asyncio.to_thread(scanner.check, scan)
            await send(draft={"words": scan.text(), "hits": hits, "days": on_days_only(scan)})
        elif kind == "past":
            scan = read(action.get("scan"))
            group = scanner.groups.get("Nifty 50 shares", [])
            shares = {s: scanner.prices[s] for s in group if s in scanner.prices}
            if len(shares) < len(group):
                raise CollectorError("The prices of some shares are still being read. Wait a bit.")
            report = await asyncio.to_thread(past, shares, scan)
            tried = saved.count(scan)
            await send(past=report | {"tried": tried, "words": scan.text()})
        elif kind == "find":
            await send(matches=self._find(str(action.get("text") or "")))
        else:
            self._change(kind, action, saved)
            scanner.changed()
            await send(**self._state())

    def _change(self, kind: str, action: dict, saved: SavedScans) -> None:
        if kind == "save":
            saved.save(read(action.get("scan")))
        elif kind == "remove":
            saved.remove(str(action.get("id")))
        elif kind == "alert":
            saved.alert(str(action.get("id")), action.get("on") is True)
        elif kind == "list":
            symbol = action.get("symbol")
            if symbol not in self._scanner.known:
                raise CollectorError("That share is not known.")
            saved.change(str(action.get("name")), symbol, action.get("on") is True)
        elif kind == "new_list":
            saved.new_list(action.get("name"))
        elif kind == "remove_list":
            saved.remove_list(str(action.get("name")))
        else:
            raise CollectorError("That button no longer applies.")

    def _find(self, text: str) -> list[dict]:
        text = text.strip().casefold()
        if not text:
            return []
        rows = [(s, self._scanner.names[s]) for s in self._scanner.known]
        fits = [r for r in rows if text in r[0].casefold() or text in r[1].casefold()]
        fits.sort(key=lambda r: (not r[0].casefold().startswith(text), len(r[0]), r[0]))
        return [{"symbol": s, "name": n} for s, n in fits[:12]]


def _shown(scan: Scan) -> dict:
    return _plain(scan) | {
        "about": scan.about,
        "group": scan.group,
        "words": [words(part) for part in scan.parts],
        "days": on_days_only(scan),
    }
