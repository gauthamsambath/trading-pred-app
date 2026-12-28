"""Command line entry point: `mock-upstox`."""

import argparse
import asyncio
import logging
import sys
import webbrowser

from collector import market
from collector.cli import keep_awake
from collector.config import MOCK_PORT

from .hours import OpenNow, RealHours
from .server import MockUpstox
from .simulator import MOODS, START_PRICE


def parse(arguments: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="mock-upstox", description="Practice Upstox server with invented prices"
    )
    hours = parser.add_mutually_exclusive_group()
    hours.add_argument(
        "--real-hours", action="store_true", help="open 9:15 to 15:40 on weekdays only"
    )
    hours.add_argument(
        "--close-after", type=float, metavar="MINUTES", help="close the market after this long"
    )
    parser.add_argument("--mood", choices=MOODS, default="normal")
    parser.add_argument("--price", type=float, default=START_PRICE, help="starting Bank Nifty")
    parser.add_argument("--seed", type=int, help="repeat the same random moves")
    parser.add_argument("--port", type=int, default=MOCK_PORT)
    parser.add_argument("--open", action="store_true", help="show the control page")
    options = parser.parse_args(arguments)
    if not 20_000 <= options.price <= 95_000:
        parser.error("--price must be between 20000 and 95000")
    if options.close_after is not None and options.close_after <= 0:
        parser.error("--close-after must be above zero")
    return options


async def serve(options: argparse.Namespace) -> None:
    hours = RealHours() if options.real_hours else OpenNow(market.now(), options.close_after)
    server = MockUpstox(hours, port=options.port, price=options.price, seed=options.seed)
    server.simulator.mood = options.mood
    async with server.running():
        print(f"Practice market running at {server.url}. All prices are invented.")
        print("Leave this window open. Press Ctrl+C to stop.")
        if options.open:
            webbrowser.open(server.url)
        await asyncio.Event().wait()


def main(arguments: list[str] | None = None) -> int:
    options = parse(arguments)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("websockets").setLevel(logging.WARNING)
    try:
        with keep_awake():
            asyncio.run(serve(options))
    except KeyboardInterrupt:
        print("\nPractice market stopped.")
        return 0
    except OSError:
        print(
            f"\nStopped: port {options.port} is in use. The practice market may already be "
            "running in another window.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
