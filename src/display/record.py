"""Keep every minute, signal and trade in one file a day, for the training engine to learn from.

Signals nobody acted on are kept too. Learning only from the trades someone chose would teach
the engine that person's taste, not what the market did.
"""

import json
import tomllib
from pathlib import Path

from collector.config import CollectorError


class Recorder:
    def __init__(self, file: Path):
        self._file = file

    def __call__(self, row: dict) -> None:
        self._file.parent.mkdir(parents=True, exist_ok=True)
        with self._file.open("a", encoding="utf-8") as out:
            out.write(json.dumps(row, allow_nan=False) + "\n")


def untested_signals(home: Path) -> bool:
    return _switch(home, "untested_signals_in_paper", True)


def let_winners_run(home: Path) -> bool:
    return _switch(home, "let_winners_run_in_paper", False)


def _switch(home: Path, name: str, usual: bool) -> bool:
    """A switch in config.toml. The file has already been read once, so it can be parsed."""
    path = home / "config.toml"
    if not path.exists():
        return usual
    values = tomllib.loads(path.read_text(encoding="utf-8-sig")).get("display", {})
    chosen = values.get(name, usual)
    if type(chosen) is not bool:
        raise CollectorError(f"In config.toml, {name} must be true or false.")
    return chosen
