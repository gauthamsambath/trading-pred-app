"""Settings, private keys and folder locations."""

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

# The practice server in `mock_upstox`. Its token is not a secret and opens nothing else.
MOCK_PORT = 8765
MOCK_TOKEN = "practice-token"


class CollectorError(Exception):
    """A problem the person can act on. The message is shown without a traceback."""


@dataclass(frozen=True)
class RecorderConfig:
    near_expiry_strikes: int = 20
    next_expiry_strikes: int = 5
    flush_seconds: float = 30
    stale_seconds: float = 15


@dataclass(frozen=True)
class HistoryConfig:
    years: int = 5
    near_expiry_strikes: int = 10
    next_expiry_strikes: int = 3
    requests_per_second: float = 4
    workers: int = 4


@dataclass(frozen=True)
class BackupConfig:
    repository: str = ""  # a private one on GitHub, as owner/name


@dataclass(frozen=True)
class Config:
    home: Path
    recorder: RecorderConfig = field(default_factory=RecorderConfig)
    history: HistoryConfig = field(default_factory=HistoryConfig)
    backup: BackupConfig = field(default_factory=BackupConfig)
    mock: bool = False  # take prices from the practice server instead of Upstox
    upstox_token: str = field(default="", repr=False)
    dhan_client_id: str = field(default="", repr=False)
    dhan_token: str = field(default="", repr=False)
    zerodha_key: str = field(default="", repr=False)
    zerodha_secret: str = field(default="", repr=False)

    @property
    def live_dir(self) -> Path:
        """Practice recordings get their own folder, which the training engine never reads."""
        data = self.home / "data"
        return data / "mock" / "live" if self.mock else data / "live"

    @property
    def history_dir(self) -> Path:
        return self.home / "data" / "history"

    def require_upstox(self) -> str:
        if not self.upstox_token:
            raise CollectorError(
                "The Upstox token is missing. Put the Analytics Token in secrets.toml "
                "under [upstox], as described in the README."
            )
        return self.upstox_token

    def require_dhan(self) -> tuple[str, str]:
        if not (self.dhan_client_id and self.dhan_token):
            raise CollectorError(
                "The Dhan keys are missing. Put client_id and access_token in secrets.toml "
                "under [dhan], as described in the README."
            )
        return self.dhan_client_id, self.dhan_token


def _read_toml(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        # utf-8-sig: Windows Notepad can save a byte order mark, which TOML rejects.
        return tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except tomllib.TOMLDecodeError as error:
        # The error text can quote the file, so do not echo it for the secrets file.
        detail = "" if path.name == "secrets.toml" else f" ({error})"
        raise CollectorError(
            f"{path.name} could not be read{detail}. Check that each value is inside "
            "straight double quotes."
        ) from None


def default_home() -> Path:
    override = os.environ.get("COLLECTOR_HOME")
    return Path(override) if override else Path(__file__).resolve().parents[2]


def use_mock() -> bool:
    """The UPSTOX_SOURCE environment variable switches between real and practice prices."""
    source = os.environ.get("UPSTOX_SOURCE", "").strip().lower() or "real"
    if source not in ("real", "mock"):
        raise CollectorError(f'UPSTOX_SOURCE must be "real" or "mock", not "{source}".')
    return source == "mock"


def load(home: Path | None = None) -> Config:
    home = home or default_home()
    settings = _read_toml(home / "config.toml")
    secrets = _read_toml(home / "secrets.toml")
    try:
        recorder = RecorderConfig(**settings.get("recorder", {}))
        history = HistoryConfig(**settings.get("history", {}))
        backup = BackupConfig(**settings.get("backup", {}))
    except TypeError as error:
        raise CollectorError(f"config.toml has a setting I do not know: {error}") from None
    upstox, dhan = secrets.get("upstox", {}), secrets.get("dhan", {})
    zerodha = secrets.get("zerodha", {})
    return Config(
        home=home,
        recorder=recorder,
        history=history,
        backup=backup,
        mock=use_mock(),
        upstox_token=str(upstox.get("analytics_token", "")).strip(),
        dhan_client_id=str(dhan.get("client_id", "")).strip(),
        dhan_token=str(dhan.get("access_token", "")).strip(),
        zerodha_key=str(zerodha.get("api_key", "")).strip(),
        zerodha_secret=str(zerodha.get("api_secret", "")).strip(),
    )
