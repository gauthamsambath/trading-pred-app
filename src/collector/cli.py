"""Command line entry point: `collector <command>`."""

import argparse
import asyncio
import contextlib
import logging
import os
import sys
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from logging.handlers import RotatingFileHandler

import httpx
import pyarrow as pa
import websockets

from . import config as settings
from . import market
from .config import CollectorError, Config
from .dayreport import check_day
from .dhan.api import DhanApi
from .dhan.history import History
from .storage import LiveStore, SingleInstance, write_parquet
from .upstox.api import UpstoxApi, UpstoxAuthError, open_upstox
from .upstox.instruments import Universe
from .upstox.proto import MarketDataFeedV3_pb2 as pb
from .upstox.recorder import INDEX_KEY, Recorder, subscribe_message

log = logging.getLogger("collector")

START_EARLY = timedelta(minutes=10)
RETRY_SECONDS = 30


@contextlib.contextmanager
def keep_awake(screen: bool = False) -> Iterator[None]:
    """Stop Windows from going to sleep. The screen may still turn off, unless `screen` is set.

    Closing the lid still puts the computer to sleep. On battery, many laptops ignore the
    request soon after the screen turns off.
    """
    if os.name != "nt":
        yield
        return
    import ctypes

    continuous, system_required, display_required = 0x80000000, 0x00000001, 0x00000002
    wanted = continuous | system_required | (display_required if screen else 0)
    ctypes.windll.kernel32.SetThreadExecutionState(wanted)
    try:
        yield
    finally:
        ctypes.windll.kernel32.SetThreadExecutionState(continuous)


async def find_session(api: UpstoxApi, day: date) -> market.Session | None:
    try:
        return await api.session(day)
    except UpstoxAuthError:
        raise
    except (httpx.HTTPError, KeyError, ValueError) as error:
        log.warning(
            "Could not read today's trading hours (%s), so normal hours are assumed.",
            type(error).__name__,
        )
        return market.session_for(day) if day.weekday() < 5 else None


async def load_universe(api: UpstoxApi, config: Config, day: date, deadline: datetime) -> Universe:
    """The contract file is essential, so keep trying until the market closes."""
    while True:
        try:
            return Universe(await api.instruments(), day, config.recorder)
        except (httpx.HTTPError, OSError, ValueError) as error:
            if market.now() >= deadline:
                raise CollectorError("Could not download today's contract file.") from None
            log.warning("Contract file not available yet (%s), trying again", type(error).__name__)
            await asyncio.sleep(RETRY_SECONDS)


def finish_earlier_days(config: Config, today: date) -> None:
    """Merge days that a crash or a shutdown left as small files."""
    for folder in sorted((config.live_dir / "parts").glob("????-??-??")):
        day = date.fromisoformat(folder.name)
        if day < today:
            log.info("Tidying up the recording of %s", day)
            LiveStore(config.live_dir, day).finish()


async def announce_source(api: UpstoxApi, config: Config) -> None:
    """Make practice mode obvious, and stop at once if the practice server is not running."""
    if not config.mock:
        return
    try:
        await api.session(market.now().date())
    except httpx.TransportError:
        raise CollectorError(
            "The practice market is not running. Double-click scripts\\practice-market.bat "
            "first, or set UPSTOX_SOURCE to real to use Upstox."
        ) from None
    log.warning("PRACTICE MODE: prices are invented. Recordings go to %s.", config.live_dir)


async def record(config: Config) -> None:
    api = open_upstox(config)
    await announce_source(api, config)
    day = market.now().date()
    await asyncio.to_thread(finish_earlier_days, config, day)
    session = await find_session(api, day)
    if session is None:
        log.info("The market is closed today, so there is nothing to record.")
        return
    if market.now() >= session.end:
        log.info("The market has already closed for today.")
        return
    wait = (session.start - START_EARLY - market.now()).total_seconds()
    if wait > 0:
        log.info("Waiting. Recording starts at %s.", f"{session.start - START_EARLY:%H:%M}")
        await asyncio.sleep(wait)

    universe = await load_universe(api, config, day, session.end)
    store = LiveStore(config.live_dir, day)
    rows = [vars(c) for c in universe.contracts]
    write_parquet(pa.Table.from_pylist(rows), store.contracts_file)
    if universe.missing_stocks:
        log.warning("These shares were not found: %s", ", ".join(universe.missing_stocks))
    log.info(
        "Recording Bank Nifty until %s. Expiry %s, lot size %s. Leave this window open.",
        f"{session.end:%H:%M}",
        universe.expiries[0],
        universe.lot_size,
    )
    await Recorder(api, config, universe, store, session).run()
    await asyncio.to_thread(store.finish)
    print(check_day(store, session).text())


async def test_upstox(config: Config) -> None:
    """Check the token, the contract file and the live feed without recording."""
    api = open_upstox(config)
    await announce_source(api, config)
    today = market.now().date()
    session = await api.session(today)
    hours = f"{session.start:%H:%M} to {session.end:%H:%M}" if session else "closed"
    print(f"Token accepted. Market today: {hours}.")
    universe = Universe(await api.instruments(), today, config.recorder)
    print(f"Contract file read. Next expiry {universe.expiries[0]}, lot size {universe.lot_size}.")
    if universe.missing_stocks:
        print(f"Shares not found: {', '.join(universe.missing_stocks)}. Check config.toml.")
    async with websockets.connect(await api.feed_url(), max_size=None) as socket:
        await socket.send(subscribe_message([INDEX_KEY]))
        try:
            async with asyncio.timeout(20):
                while True:
                    message = pb.FeedResponse.FromString(await socket.recv())
                    if INDEX_KEY in message.feeds:
                        price = message.feeds[INDEX_KEY].fullFeed.indexFF.ltpc.ltp
                        print(f"Live feed works. Bank Nifty: {price:,.2f}.")
                        return
        except TimeoutError:
            raise CollectorError(
                "The live feed connected but sent no Bank Nifty price in 20 seconds."
            ) from None


async def check(config: Config, day: date) -> bool:
    session = market.session_for(day)
    if config.mock or config.upstox_token:
        session = await find_session(open_upstox(config), day) or session
    now = market.now()
    until = now if day == now.date() else None
    report = check_day(LiveStore(config.live_dir, day), session, until)
    print(report.text())
    return report.complete


def dhan_history(config: Config, online: bool) -> History:
    api = None
    if online:
        api = DhanApi(*config.require_dhan(), config.history.requests_per_second)
    return History(api, config.history_dir, config.history, market.now().date())


def set_up_logging(config: Config) -> None:
    folder = config.home / "data" / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    handlers = [
        logging.StreamHandler(),
        RotatingFileHandler(
            folder / "collector.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8"
        ),
    ]
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s  %(message)s", datefmt="%H:%M:%S", handlers=handlers
    )
    # These libraries log full addresses, and the feed address contains a key.
    for name in ("httpx", "httpcore", "websockets"):
        logging.getLogger(name).setLevel(logging.WARNING)


def parse(arguments: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="collector", description="Bank Nifty data collector")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("test-upstox", help="check the Upstox token and live feed")
    commands.add_parser("record", help="record today's live prices until the market closes")
    day = commands.add_parser("check", help="look for gaps in a recorded day")
    day.add_argument("day", nargs="?", type=date.fromisoformat, help="YYYY-MM-DD, default today")
    commands.add_parser("test-dhan", help="small test download that shows what Dhan offers")
    commands.add_parser("download-history", help="download the option history, or resume it")
    commands.add_parser("build-history", help="regroup the downloaded history by contract")
    return parser.parse_args(arguments)


def run(options: argparse.Namespace, config: Config) -> int:
    if options.command == "test-upstox":
        asyncio.run(test_upstox(config))
    elif options.command == "record":
        with SingleInstance(config.live_dir / "recorder.lock"), keep_awake():
            asyncio.run(record(config))
    elif options.command == "check":
        return 0 if asyncio.run(check(config, options.day or market.now().date())) else 1
    elif options.command == "test-dhan":
        print(dhan_history(config, online=True).probe())
    elif options.command == "download-history":
        with keep_awake():
            history = dhan_history(config, online=True)
            print(history.download())
            print(history.build())
    elif options.command == "build-history":
        print(dhan_history(config, online=False).build())
    return 0


def main(arguments: list[str] | None = None) -> int:
    options = parse(arguments)
    try:
        config = settings.load()
        set_up_logging(config)
        return run(options, config)
    except CollectorError as error:
        print(f"\nStopped: {error}", file=sys.stderr)
    except (httpx.HTTPError, OSError, websockets.WebSocketException) as error:
        print(f"\nStopped: the connection failed ({type(error).__name__}).", file=sys.stderr)
    except KeyboardInterrupt:
        print("\nStopped by you. Everything recorded so far is saved.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
