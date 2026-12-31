"""Keep every minute, signal and trade in one file a day, for the training engine to learn from.

Signals nobody acted on are kept too. Learning only from the trades someone chose would teach
the engine that person's taste, not what the market did.
"""

import json
import logging
import tomllib
from dataclasses import dataclass
from pathlib import Path

from collector.config import CollectorError
from collector.indexes import INDEXES

log = logging.getLogger("display")


class Recorder:
    def __init__(self, file: Path):
        self._file = file
        self._unsaved = ""

    def __call__(self, row: dict) -> None:
        self._unsaved += json.dumps(row, allow_nan=False) + "\n"
        try:
            self._file.parent.mkdir(parents=True, exist_ok=True)
            with self._file.open("a", encoding="utf-8") as out:
                out.write(self._unsaved)
        except OSError as error:
            # Another program has it open. The next row, within a minute, takes these along.
            log.warning("%s could not be saved, so it is tried again: %s", self._file.name, error)
            return
        self._unsaved = ""


def untested_signals(home: Path) -> bool:
    return _switch(home, "untested_signals_in_paper", True)


def let_winners_run(home: Path) -> bool:
    return _switch(home, "let_winners_run_in_paper", False)


def trial_rules(home: Path) -> bool:
    return _switch(home, "trial_rules_in_paper", False)


@dataclass(frozen=True)
class Exits:
    """Where a paper trade is sold at once, in premium points from the price paid."""

    stop: float
    target: float | None = None


def paper_exits(home: Path) -> dict[str, Exits]:
    """By index. An index that is not in config.toml keeps the engine's stop, sold by hand."""
    where, result = "display.paper_exits", {}
    table = _display(home).get("paper_exits", {})
    if type(table) is not dict or not table.keys() <= INDEXES.keys():
        raise CollectorError(f"In config.toml, [{where}] may only have {' and '.join(INDEXES)}.")
    for name, values in table.items():
        known = {"stop_points", "target_points"}
        if type(values) is not dict or "stop_points" not in values or not values.keys() <= known:
            raise CollectorError(
                f"In config.toml, {name} under [{where}] needs stop_points, and may have "
                "target_points."
            )
        if any(type(v) not in (int, float) or not 0 < v < 1e6 for v in values.values()):
            raise CollectorError(f"In config.toml, the points under [{where}] must be above zero.")
        result[name] = Exits(values["stop_points"], values.get("target_points"))
    return result


def _switch(home: Path, name: str, usual: bool) -> bool:
    chosen = _display(home).get(name, usual)
    if type(chosen) is not bool:
        raise CollectorError(f"In config.toml, {name} must be true or false.")
    return chosen


def _display(home: Path) -> dict:
    """[display] in config.toml. The file has already been read once, so it can be parsed."""
    path = home / "config.toml"
    if not path.exists():
        return {}
    return tomllib.loads(path.read_text(encoding="utf-8-sig")).get("display", {})
