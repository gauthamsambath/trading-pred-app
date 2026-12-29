"""Engine settings from config.toml, and where the engine keeps its files."""

import hashlib
import json
import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path

from collector.config import CollectorError


@dataclass(frozen=True)
class Settings:
    capital: float = 20_000
    lots: int = 1
    lot_size: int = 30
    target_points: float = 39
    stop_points: float = 26
    max_premium: float = 600
    min_delta: float = 0.45
    slippage_points: float = 2
    delay_minutes: int = 1

    def __post_init__(self):
        for name, value in asdict(self).items():
            if value < 0 or (
                value == 0 and name not in ("slippage_points", "delay_minutes", "min_delta")
            ):
                raise CollectorError(f"In config.toml, {name} under [engine] must be above zero.")

    @property
    def trade_key(self) -> str:
        """Changes when a setting that alters what a trade earns changes."""
        values = asdict(self)
        for name in ("capital", "lots"):
            values.pop(name)
        return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()[:12]


def load(home: Path) -> Settings:
    path = home / "config.toml"
    if not path.exists():
        return Settings()
    try:
        values = tomllib.loads(path.read_text(encoding="utf-8-sig")).get("engine", {})
        return Settings(**values)
    except tomllib.TOMLDecodeError as error:
        raise CollectorError(f"config.toml could not be read ({error}).") from None
    except TypeError as error:
        raise CollectorError(f"config.toml has an engine setting I do not know: {error}") from None
