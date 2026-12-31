"""Command line entry point: `replay`."""

import argparse
import asyncio
import logging
import sys
from collections.abc import Sequence
from datetime import date
from pathlib import Path

from collector import config as collector_config
from collector.cli import keep_awake
from collector.config import CollectorError
from collector.upstox.api import UpstoxApi
from display.cli import open_window

from .lessons import report
from .player import CHOICES, PORT, Player, ReplayScreen
from .shelf import Shelf


def open_shelf(home: Path) -> Shelf:
    data = home / "data"
    return Shelf(data / "replay" / "days", data / "live", data=data)


async def show(
    day: date | None,
    window: bool,
    models: Sequence[str] = (),
    play: bool = False,
    by_hand: bool = False,
) -> None:
    config = collector_config.load()
    folder = config.home / "data" / "replay"
    # Practice recordings have invented prices, so this is always the folder with real ones.
    shelf = open_shelf(config.home)
    print("Opening the day. A new one takes up to half a minute.")
    past = await asyncio.to_thread(shelf.load, day) if day else await asyncio.to_thread(
        shelf.latest
    )  # fmt: skip
    player = Player(config.home, folder / "trades", shelf, UpstoxApi(""), models, by_hand)
    player.start(past)
    if play:
        player.act({"do": "play"})

    def ready(url: str) -> None:
        open_window(url)
        if models:
            open_window(f"{url}/paper")

    await ReplayScreen(player).run(ready if window else lambda url: None)


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="replay", description="Play a past market day again")
    parser.add_argument("--day", type=date.fromisoformat, help="YYYY-MM-DD, default the latest")
    parser.add_argument(
        "--no-window", action="store_true", help="serve the page, but do not open it"
    )
    parser.add_argument(
        "--models",
        nargs="*",
        default=(),
        choices=tuple(CHOICES),
        help="start with auto mode on and the first of these chosen. A button plays the next",
    )
    parser.add_argument(
        "--by-hand",
        action="store_true",
        help="only show signals: auto mode starts off, and you do the trading",
    )
    parser.add_argument(
        "--my-sells",
        action="store_true",
        help="compare the sells you made by hand with holding on, and open nothing",
    )
    parser.add_argument("--play", action="store_true", help="start playing at once")
    options = parser.parse_args(arguments)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(message)s", datefmt="%H:%M:%S")
    for name in ("httpx", "httpcore", "websockets"):
        logging.getLogger(name).setLevel(logging.WARNING)
    try:
        if options.my_sells:
            home = collector_config.load().home
            print(report(home, open_shelf(home)))
            return 0
        with keep_awake(screen=True):
            asyncio.run(
                show(
                    options.day,
                    not options.no_window,
                    options.models,
                    options.play,
                    options.by_hand,
                )
            )
    except CollectorError as error:
        print(f"\nStopped: {error}", file=sys.stderr)
    except OSError as error:
        print(
            f"\nStopped: {error}. If the replay is already open, use that window "
            f"(http://127.0.0.1:{PORT}).",
            file=sys.stderr,
        )
    except KeyboardInterrupt:
        print("\nClosed.", file=sys.stderr)
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
