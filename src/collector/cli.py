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
from time import sleep

import httpx
import pyarrow as pa
import websockets

from . import config as settings
from . import market
from .backup import Backup, install_models
from .config import CollectorError, Config
from .dayreport import check_day
from .dhan.api import DhanApi
from .dhan.history import History
from .indexes import INDEXES
from .storage import LiveStore, SingleInstance, write_parquet
from .upstox.api import UpstoxApi, UpstoxAuthError, open_upstox
from .upstox.instruments import Universe
from .upstox.option_history import DAY_IS_COMPLETE, OptionHistory
from .upstox.proto import MarketDataFeedV3_pb2 as pb
from .upstox.recorder import Recorder, subscribe_message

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


def universes_from(rows: list[dict], config: Config, day: date) -> dict[str, Universe]:
    return {name: Universe(rows, day, config.recorder, i) for name, i in INDEXES.items()}


async def load_universes(
    api: UpstoxApi, config: Config, day: date, deadline: datetime
) -> dict[str, Universe]:
    """One for each index, by its id.

    The contract file is essential, so keep trying until the market closes.
    """
    while True:
        try:
            return universes_from(await api.instruments(), config, day)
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

    universes = await load_universes(api, config, day, session.end)
    store = LiveStore(config.live_dir, day)
    rows = [vars(c) for u in universes.values() for c in u.contracts]
    write_parquet(pa.Table.from_pylist(rows), store.contracts_file)
    for universe in universes.values():
        if universe.missing_stocks:
            log.warning("These shares were not found: %s", ", ".join(universe.missing_stocks))
        name, expiry = universe.index.name, universe.expiries[0]
        log.info("Recording %s. Expiry %s, lot size %s.", name, expiry, universe.lot_size)
    log.info("Recording until %s. Leave this window open.", f"{session.end:%H:%M}")
    await Recorder(api, config, list(universes.values()), store, session).run()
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
    print("Contract file read.")
    for universe in universes_from(await api.instruments(), config, today).values():
        name, expiry = universe.index.name, universe.expiries[0]
        print(f"  {name}: next expiry {expiry}, lot size {universe.lot_size}.")
        if universe.missing_stocks:
            print(f"  Shares not found: {', '.join(universe.missing_stocks)}.")
    waiting = {index.key: index.name for index in INDEXES.values()}
    async with websockets.connect(await api.feed_url(), max_size=None) as socket:
        await socket.send(subscribe_message(list(waiting)))
        try:
            async with asyncio.timeout(20):
                while waiting:
                    message = pb.FeedResponse.FromString(await socket.recv())
                    for key in waiting.keys() & message.feeds.keys():
                        price = message.feeds[key].fullFeed.indexFF.ltpc.ltp
                        print(f"Live feed works. {waiting.pop(key)}: {price:,.2f}.")
        except TimeoutError:
            raise CollectorError(
                f"The live feed connected but sent no {' or '.join(waiting.values())} price "
                "in 20 seconds."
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


def save_options(config: Config) -> None:
    """Keep the real one-minute prices of options that will expire soon."""
    if config.mock:
        raise CollectorError("Option history is only saved from real Upstox prices.")
    # The contract file and these prices are public, so no token is sent.
    instruments = asyncio.run(UpstoxApi("").instruments())
    print(OptionHistory(config.history_dir, market.now()).save(instruments))


def save_options_after_close(config: Config) -> None:
    """The recorder stops a few minutes before Upstox's prices for the day are final."""
    now = market.now()
    ready = market.at(now.date(), *DAY_IS_COMPLETE)
    if now < market.at(now.date(), 15, 30):
        return  # a holiday, or stopped early
    if now < ready:
        log.info("Waiting until %s to save the day's one-minute option prices.", f"{ready:%H:%M}")
        sleep((ready - now).total_seconds())
    log.info("Saving one-minute option prices. This takes a few minutes. Leave this window open.")
    save_options(config)


def dhan_histories(config: Config, online: bool) -> list[History]:
    api = None
    if online:
        api = DhanApi(*config.require_dhan(), config.history.requests_per_second)
    today = market.now().date()
    return [History(api, config.history_dir, i, config.history, today) for i in INDEXES.values()]


def save_to_github(config: Config) -> None:
    result = Backup(config).save(market.now())
    print(f"\nSaved. {len(result.moved)} files were new or changed.")
    show_differences(result.differ)


def get_from_github(config: Config) -> None:
    for name in install_models(config.home):
        print(f"Added the trained model {name}")
    result = Backup(config).get()
    print(f"\nFetched {len(result.moved)} files.")
    show_differences(result.differ)
    if any(path.startswith("history/options/") for path in result.moved):
        print("Grouping the option prices by contract. This takes a few minutes.")
        for history in dhan_histories(config, online=False):
            print(history.build())


def show_differences(paths: list[str]) -> None:
    if paths:
        print(
            f"\n{len(paths)} files were changed both here and on another laptop. Nothing was done "
            "with them, and both versions are still there:"
        )
        print("\n".join(paths[:20]))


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
    parser = argparse.ArgumentParser(
        prog="collector", description="Nifty 50 and Bank Nifty data collector"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("test-upstox", help="check the Upstox token and live feed")
    commands.add_parser("record", help="record today's live prices until the market closes")
    day = commands.add_parser("check", help="look for gaps in a recorded day")
    day.add_argument("day", nargs="?", type=date.fromisoformat, help="YYYY-MM-DD, default today")
    commands.add_parser("save-options", help="save real option prices before they expire")
    commands.add_parser("test-dhan", help="small test download that shows what Dhan offers")
    commands.add_parser("download-history", help="download the option history, or resume it")
    commands.add_parser("build-history", help="regroup the downloaded history by contract")
    commands.add_parser("save-to-github", help="save prices, recordings and models on GitHub")
    commands.add_parser("get-from-github", help="fetch them, for example on a new laptop")
    return parser.parse_args(arguments)


def run(options: argparse.Namespace, config: Config) -> int:
    if options.command == "test-upstox":
        asyncio.run(test_upstox(config))
    elif options.command == "record":
        with SingleInstance(config.live_dir / "recorder.lock"), keep_awake():
            asyncio.run(record(config))
            if not config.mock:
                save_options_after_close(config)
    elif options.command == "save-options":
        with keep_awake():
            save_options(config)
    elif options.command == "check":
        return 0 if asyncio.run(check(config, options.day or market.now().date())) else 1
    elif options.command == "test-dhan":
        for history in dhan_histories(config, online=True):
            print(history.probe())
    elif options.command == "download-history":
        with keep_awake():
            histories = dhan_histories(config, online=True)
            # Both indexes get what training needs before either gets the rest.
            for essential in (True, False):
                for history in histories:
                    print(history.download(essential))
                    print(history.build())
    elif options.command == "build-history":
        for history in dhan_histories(config, online=False):
            print(history.build())
    elif options.command == "save-to-github":
        with keep_awake():
            save_to_github(config)
    elif options.command == "get-from-github":
        with keep_awake():
            get_from_github(config)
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
