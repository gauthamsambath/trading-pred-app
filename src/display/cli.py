"""Command line entry point: `display`."""

import argparse
import asyncio
import contextlib
import logging
import os
import subprocess
import sys
import webbrowser

import httpx

from collector import config as collector_config
from collector import market
from collector.cli import find_session, keep_awake, load_universes
from collector.config import CollectorError, Config
from collector.upstox.api import open_upstox
from engine import settings as engine_settings
from engine import upstox_index
from engine.own_rules import Shelf
from paper.account import Account
from paper.fills import Contract
from paper.window import Window, depth_on
from zerodha.reader import Reader

from . import review
from .alerts import Alerts
from .auto import Auto
from .board import Board
from .chart import Chart
from .desk import Desk
from .feed import Feed, earlier_today
from .guide import Choice, Guide
from .interest import follow
from .models import Models, on_this_computer
from .pair import saved_pairs
from .patterns import Patterns
from .phone import Phone
from .recommended import Recommended
from .record import Recorder, let_winners_run, paper_exits, trial_rules, untested_signals
from .running import fixed_trials, running_rules
from .scanner import own_scanner
from .server import PORT, Screen
from .strategies import Saved, Strategies
from .trial import Trials

log = logging.getLogger("display")


def open_window(url: str) -> None:
    """A window of its own on Windows, or a browser tab elsewhere."""
    log.info("The screen is at %s. Keep this window open while you use it.", url)
    if os.name == "nt":
        command = ["cmd", "/c", "start", "", "msedge", f"--app={url}"]
        if subprocess.run(command, capture_output=True).returncode == 0:
            return
    webbrowser.open(url)


@contextlib.contextmanager
def no_pause():
    """A click in the black window on Windows selects text, and that pauses the whole app until a
    key is pressed. Switch that off while the app runs."""
    if os.name != "nt":
        yield
        return
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32")
    kernel.GetStdHandle.restype = wintypes.HANDLE
    kernel.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    keyboard, mode = kernel.GetStdHandle(-10), wintypes.DWORD()
    if not kernel.GetConsoleMode(keyboard, ctypes.byref(mode)):  # there is no black window
        yield
        return
    select_by_mouse, extended = 0x40, 0x80
    kernel.SetConsoleMode(keyboard, mode.value & ~select_by_mouse | extended)
    try:
        yield
    finally:
        kernel.SetConsoleMode(keyboard, mode.value | extended)


def known(boards: list[Board], index: str, side: str, strike: float, expiry: str):
    """The contract, if one of the boards has live prices for it."""
    for board in boards:
        if (board.index.id, str(board.expiry)) == (index, expiry) and strike in board.strikes:
            return Contract(index, side, strike, expiry, board.lot_size)
    return None


def yesterday(config: Config, today) -> None:
    """The trained models compare today with the days before it, so fetch any that are missing."""
    try:
        upstox_index.download(config.upstox_token, config.history_dir, today)
    except (CollectorError, httpx.HTTPError, OSError, ValueError) as error:
        log.warning("Earlier index prices could not be fetched (%s)", type(error).__name__)


async def show(config: Config, window: bool) -> str | None:
    """Run the live app. If the market is closed, return at once and say so."""
    api, today = open_upstox(config), market.now().date()
    session = await find_session(api, today)
    if session is None:
        return "The market is closed today."
    if market.now() >= session.end:
        return "The market has closed for today."
    # The first index, Nifty 50, is on screen when the app opens.
    universes = list((await load_universes(api, config, today, session.end)).values())
    boards = []
    for universe in universes:
        options = [c for c in universe.contracts if c.kind != "FUT"]
        settings = engine_settings.load(config.home, universe.index)
        boards.append(Board(session, options, settings))
        await earlier_today(api, boards[-1])
    file = config.live_dir / "journal" / f"{today}.json"
    account = Account(
        config.live_dir / "paper", today, settings.capital, lambda c: depth_on(boards, c)
    )
    paper = Window(boards, account, config.mock)
    zerodha = None
    if config.zerodha_key and config.zerodha_secret and not config.mock:
        zerodha = Reader(
            config.home, config.live_dir / "zerodha", today, config.zerodha_key,
            config.zerodha_secret, lambda *option: known(boards, *option),
        )  # fmt: skip
    folder = config.live_dir / "paper"
    rules = Shelf(config.home).names()
    if trial_rules(config.home) or saved_pairs(config.home, "NIFTY") or rules:
        await asyncio.to_thread(yesterday, config, today)
    brains = await asyncio.to_thread(on_this_computer, config.home, boards)
    signals = config.live_dir / "signals" / f"{today}.jsonl"
    record = Recorder(signals)
    desk = Desk(
        boards,
        config.mock,
        file,
        account,
        untested_signals(config.home),
        record,
        zerodha,
        ride=let_winners_run(config.home),
        models=Models(brains, folder / "models.json", boards, config.home),
        exits=paper_exits(config.home),
        recommended=Recommended.read(signals),
    )
    chart = Chart(desk, "Simulated prices" if config.mock else "Live Upstox prices", api)
    auto = Auto(desk, paper, folder / "auto.json")
    guide = Guide(desk, paper, folder / "guide.json", Choice(on=True))
    # In practice the prices are invented, so yesterday's real ones would not fit.
    patterns = Patterns(
        desk, paper, None if config.mock else config.history_dir, record, folder / "patterns.json"
    )
    trials = Trials(
        boards,
        config.live_dir / "trials",
        lambda c: depth_on(boards, c),
        config.mock,
        own=running_rules(config.home),
        **fixed_trials(config.home),
    )
    strategies = Strategies(
        boards[0],
        config.live_dir / "strategies" / "account.json",
        Saved(config.home),
        "Simulated prices" if config.mock else "Live Upstox prices",
    )
    phone = Phone(folder / "phone.json")
    scanner = own_scanner(config)
    screen = Screen(
        desk,
        paper,
        zerodha=zerodha,
        chart=chart,
        auto=auto,
        guide=guide,
        trials=trials,
        home=config.home,
        patterns=patterns,
        alerts=Alerts(desk, trials, folder / "alerts.json", phone, strategies, scanner),
        strategies=strategies,
        scanner=scanner,
    )
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(Feed(api, universes, boards, scanner).run())
        tasks.create_task(follow(api, boards))
        tasks.create_task(phone.run())
        tasks.create_task(scanner.run())
        if zerodha:
            tasks.create_task(zerodha.run())
        tasks.create_task(screen.run(open_window if window else lambda url: None))


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="display", description="The call and put signal screen")
    parser.add_argument(
        "--no-window", action="store_true", help="serve the page, but do not open it"
    )
    options = parser.parse_args(arguments)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(message)s", datefmt="%H:%M:%S")
    for name in ("httpx", "httpcore", "websockets"):
        logging.getLogger(name).setLevel(logging.WARNING)
    code = 1
    try:
        config = collector_config.load()
        with no_pause(), keep_awake(screen=True):
            closed = asyncio.run(show(config, window=not options.no_window))
        if closed:  # outside keep_awake, so the laptop may sleep
            log.info("%s You can look back at your trades.", closed)
            ready = (lambda url: None) if options.no_window else open_window
            asyncio.run(review.run(config.live_dir / "journal", ready))
            code = 0
    except* CollectorError as group:
        print(f"\nStopped: {group.exceptions[0]}", file=sys.stderr)
    except* httpx.HTTPError as group:
        name = type(group.exceptions[0]).__name__
        print(f"\nStopped: Upstox could not be reached ({name}).", file=sys.stderr)
    except* OSError as group:
        print(
            f"\nStopped: {group.exceptions[0]}. If the app is already open, use that window "
            f"(http://127.0.0.1:{PORT}).",
            file=sys.stderr,
        )
    except* KeyboardInterrupt:
        print("\nClosed. Your trades are saved.", file=sys.stderr)
        code = 0
    return code


if __name__ == "__main__":
    sys.exit(main())
