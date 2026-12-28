"""Command line entry point: `engine <command>`."""

import argparse
import logging
import os
import sys
import webbrowser
from logging.handlers import RotatingFileHandler
from pathlib import Path

from collector import config as collector_config
from collector import market
from collector.cli import keep_awake
from collector.config import CollectorError, Config
from collector.storage import SingleInstance

from . import settings as engine_settings
from . import upstox_index
from .evening import GAP_DAYS, MIN_TEST_DAYS, MIN_TRAIN_DAYS, Engine, Registry
from .report import render, verdict
from .sources import EstimatedSource, RealSource

log = logging.getLogger("engine")

NEEDED = MIN_TRAIN_DAYS + GAP_DAYS + MIN_TEST_DAYS


def set_up_logging(home: Path) -> None:
    folder = home / "data" / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    file = RotatingFileHandler(
        folder / "engine.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8"
    )
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(message)s",
        datefmt="%H:%M:%S",
        handlers=[logging.StreamHandler(), file],
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)


def refresh_index(config: Config) -> None:
    today = market.now().date()
    print(upstox_index.download(config.require_upstox(), config.history_dir, today))


def choose_source(wanted: str, data: Path):
    real = RealSource(data)
    if wanted == "real":
        return real
    count = len(real.items())
    if wanted == "auto" and count >= NEEDED:
        return real
    if wanted == "auto":
        print(
            f"Real option prices: {count} of the {NEEDED} days needed. Until then the engine "
            "uses real index prices with estimated option prices."
        )
    return EstimatedSource(data)


def train(config: Config, wanted: str, show: bool) -> None:
    source = choose_source(wanted, config.home / "data")
    settings = engine_settings.load(config.home)
    folder = config.home / "data" / "engine" / source.name
    evening = Engine(source, folder, settings, market.now().date()).run()
    path = folder / "reports" / f"{evening.days[-1].date}.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render(evening), encoding="utf-8")
    print(f"\n{verdict(evening)}\nReport: {path}")
    if show:
        webbrowser.open(path.as_uri())


def status(config: Config) -> None:
    data = config.home / "data"
    print(f"Days with real option prices: {len(RealSource(data).items())} of {NEEDED} needed")
    print(f"Days with index prices: {len(EstimatedSource(data).items())}")
    registry = Registry(data / "engine" / "real")
    print(f"Live model: {registry.live['name'] if registry.live else 'none, meters neutral'}")
    print(f"On paper trial: {registry.trial['name'] if registry.trial else 'none'}")


def parse(arguments: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="engine", description="Training and backtesting engine")
    commands = parser.add_subparsers(dest="command", required=True)
    evening = commands.add_parser("evening", help="refresh index prices, then train and test")
    alone = commands.add_parser("train", help="train and test on the data already stored")
    alone.add_argument("--data", choices=["auto", "real", "estimated"], default="auto")
    for command in (evening, alone):
        command.add_argument("--open", action="store_true", help="show the report when done")
    commands.add_parser("download-index", help="fetch free index history from Upstox")
    commands.add_parser("status", help="show how much data there is and which model is live")
    return parser.parse_args(arguments)


def run(options: argparse.Namespace, config: Config) -> None:
    if options.command == "status":
        status(config)
        return
    if options.command == "download-index":
        refresh_index(config)
        return
    with _one_at_a_time(config), keep_awake():
        if options.command == "evening":
            try:
                refresh_index(config)
            except CollectorError as error:
                log.warning("Index prices were not refreshed: %s", error)
        train(config, getattr(options, "data", "auto"), options.open)


def _one_at_a_time(config: Config):
    class OneEngine(SingleInstance):
        def __enter__(self):
            try:
                return super().__enter__()
            except CollectorError:
                raise CollectorError("Training is already running in another window.") from None

    return OneEngine(config.home / "data" / "engine" / "engine.lock")


def main(arguments: list[str] | None = None) -> int:
    if os.name == "nt":
        # Old Windows consoles cannot print the rupee sign in their default encoding.
        for stream in (sys.stdout, sys.stderr):
            stream.reconfigure(errors="replace")
    options = parse(arguments)
    try:
        config = collector_config.load()
        set_up_logging(config.home)
        run(options, config)
        return 0
    except CollectorError as error:
        print(f"\nStopped: {error}", file=sys.stderr)
    except OSError as error:
        print(f"\nStopped: a file could not be read or written ({error}).", file=sys.stderr)
    except KeyboardInterrupt:
        print("\nStopped by you. Finished work is saved.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
