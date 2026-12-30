"""Engine settings from config.toml, and where the engine keeps its files."""

import hashlib
import json
import tomllib
from dataclasses import dataclass
from pathlib import Path

from collector.config import CollectorError
from collector.indexes import BANKNIFTY, INDEXES, Index

from .day import EXIT_BAR, FIRST_SIGNAL, LAST_SIGNAL

# These are the same for every index. The rest go under [engine.NIFTY] or [engine.BANKNIFTY].
SHARED = ("capital", "lots", "delay_minutes")
PER_INDEX = (
    "lot_size",
    "target_points",
    "stop_points",
    "max_premium",
    "min_delta",
    "slippage_points",
)


@dataclass(frozen=True)
class Settings:
    """How to trade one index. The defaults are for Bank Nifty; `load` fills in either one."""

    capital: float = 20_000
    lots: int = 1
    lot_size: int = BANKNIFTY.lot_size
    target_points: float = BANKNIFTY.target_points
    stop_points: float = BANKNIFTY.stop_points
    max_premium: float = BANKNIFTY.max_premium
    min_delta: float = BANKNIFTY.min_delta
    slippage_points: float = BANKNIFTY.slippage_points
    delay_minutes: int = 1
    index: Index = BANKNIFTY

    def __post_init__(self):
        for name in SHARED + PER_INDEX:
            value = getattr(self, name)
            if value < 0 or (
                value == 0 and name not in ("slippage_points", "delay_minutes", "min_delta")
            ):
                raise CollectorError(f"In config.toml, {name} for the engine must be above zero.")

    @property
    def trade_key(self) -> str:
        """Changes when a setting that alters what a trade earns changes."""
        values = {name: getattr(self, name) for name in (*PER_INDEX, "delay_minutes")}
        values["index"] = self.index.id
        values["hours"] = [FIRST_SIGNAL, LAST_SIGNAL, EXIT_BAR]
        return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()[:12]


def load(home: Path, index: Index) -> Settings:
    path = home / "config.toml"
    values = {}
    if path.exists():
        try:
            values = tomllib.loads(path.read_text(encoding="utf-8-sig")).get("engine", {})
        except tomllib.TOMLDecodeError as error:
            raise CollectorError(f"config.toml could not be read ({error}).") from None
    own = {name: values.pop(name, {}) for name in INDEXES}
    _check(values, SHARED, "engine")
    for name, table in own.items():
        _check(table, PER_INDEX, f"engine.{name}")
    usual = {name: getattr(index, name) for name in PER_INDEX}
    return Settings(index=index, **(usual | values | own[index.id]))


def _check(values: dict, known: tuple[str, ...], where: str) -> None:
    for name in values:
        if name in PER_INDEX and name not in known:
            raise CollectorError(
                f"In config.toml, move {name} from [{where}] to [engine.NIFTY] or "
                "[engine.BANKNIFTY], because each index has its own."
            )
        if name not in known:
            raise CollectorError(f"config.toml has a setting under [{where}] I do not know: {name}")
