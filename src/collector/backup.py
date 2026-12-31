"""Keeps prices, recordings and models in a private GitHub repository, for a second laptop.

It uses plain git with its own folder, `data/store.git`, and `data` itself as the working folder,
so nothing is copied twice. Files are never deleted, on either side. GitHub refuses files over
100 MB, so a large recording is stored in parts and put together again when it is fetched.

The prices belong to the brokers' terms, so nothing is sent to a repository that anyone can see.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, time
from pathlib import Path

import httpx

from .config import CollectorError, Config
from .storage import SingleInstance

BRANCH = "main"
REMOTE = "refs/remotes/origin/main"
GITHUB_API = "https://api.github.com"
BIG_LIST = "big-files.json"  # in the repository: how each large file was split
MB = 1_000_000
LARGEST = 90 * MB
BATCH = 250 * MB  # GitHub refuses a single push of 2 GB or more
ADVISED = 4_000 * MB  # GitHub advises to stay under 5 GB

# Only these folders are sent. Whatever can be worked out from them again is left out.
FOLDERS = (
    "history/options",
    "history/index",
    "history/upstox_index",
    "history/upstox_contracts",
    "live",
    "replay",
    "contest",
)
MODELS = ("engine/*/pair*.json", "engine/*/own-rules/**/*", "engine/*/real/*.json")
NOT_THESE = {"parts", "__pycache__"}
KINDS = {".parquet", ".json", ".jsonl", ".csv", ".txt", ".md", ".html"}
PRIVATE_NAME = re.compile(r"secret|session|token|password", re.IGNORECASE)


@dataclass
class Result:
    moved: list[str] = field(default_factory=list)
    differ: list[str] = field(default_factory=list)  # changed here and on GitHub


class Backup:
    def __init__(
        self,
        config: Config,
        address: str | None = None,
        transport: httpx.BaseTransport | None = None,
    ):
        self._home, self._data = config.home, config.home / "data"
        self._git_dir = self._data / "store.git"
        self._name = config.backup.repository
        self._address = address or f"https://github.com/{self._name}.git"
        self._transport = transport
        self._seen_file = self._git_dir / "seen.json"
        self._keys = [
            key
            for key in (
                config.upstox_token,
                config.dhan_token,
                config.zerodha_key,
                config.zerodha_secret,
            )
            if len(key) >= 8
        ]

    # The two commands

    def save(self, now: datetime) -> Result:
        """Send what is new or changed here."""
        if now.weekday() < 5 and time(9, 0) <= now.time() < time(15, 55):
            raise CollectorError(
                "Run this after 3:55 pm, so that it doesn't slow down the live prices."
            )
        self._check_private()
        with self._alone():
            self._open()
            result, theirs, ours = self._compare()
            wanted = [p for p, known in ours.items() if known != theirs.get(p)]
            wanted = [p for p in wanted if p not in result.differ and p not in result.moved]
            self._check_no_keys(wanted)
            self._index_from(REMOTE if theirs else None)
            batches = list(self._batches(wanted))
            for number, batch in enumerate(batches, 1):
                print(f"Sending part {number} of {len(batches)}: {len(batch)} files", flush=True)
                self._commit_and_push(batch, ours, now)
            result.moved = wanted
            self._warn_when_large()
        return result

    def get(self) -> Result:
        """Fetch what is missing here, or changed on GitHub only."""
        with self._alone():
            self._open()
            result, theirs, _ = self._compare()
            if not theirs:
                raise CollectorError(f"There is nothing in {self._name} yet. Save there first.")
        return result

    # What changed where

    def _compare(self) -> tuple[Result, dict[str, str], dict[str, str]]:
        """Fetch, bring in files that changed only on GitHub, and find what each side has."""
        there = self._git("ls-remote", "--heads", "origin", BRANCH)
        theirs, big = {}, {}
        if there.stdout.strip():
            wanted = f"+refs/heads/{BRANCH}:{REMOTE}"
            if self._show("fetch", "--depth=1", "--progress", "origin", wanted):
                raise CollectorError("GitHub did not send the files. The reason is above.")
            theirs, big = self._stored()
        seen = json.loads(self._seen_file.read_text("utf-8")) if self._seen_file.exists() else {}
        ours = self._ours(seen)
        result = Result()
        for path, known in theirs.items():
            before = seen.get(path, {}).get("id")
            if ours.get(path) == known:
                continue
            if path not in ours or ours[path] == before:
                result.moved.append(path)
            elif known != before:
                result.differ.append(path)
        self._write_files(result.moved, big)
        for path in result.moved:
            ours[path] = theirs[path]
        # Remember only what both sides agree on.
        agreed = [p for p, known in ours.items() if theirs.get(p) == known]
        self._remember({p: seen[p] for p in seen if p in ours}, agreed, ours)
        return result, theirs, ours

    def _files(self) -> Iterator[Path]:
        for name in FOLDERS:
            yield from (self._data / name).rglob("*")
        for pattern in MODELS:
            yield from self._data.glob(pattern)

    def _ours(self, seen: dict) -> dict[str, str]:
        found, small, ids = set(), [], {}
        for file in self._files():
            path = file.relative_to(self._data).as_posix()
            if path in found or not file.is_file() or file.suffix not in KINDS:
                continue
            if NOT_THESE & set(path.split("/")):
                continue
            found.add(path)
            if [*_stamp(file)] == seen.get(path, {}).get("stamp"):
                ids[path] = seen[path]["id"]
            elif file.stat().st_size > LARGEST:
                ids[path] = _sha256(file)
            else:
                small.append(path)
        if small:
            answer = self._git("hash-object", "--no-filters", "--stdin-paths", text=_lines(small))
            ids.update(zip(small, answer.stdout.split(), strict=True))
        return ids

    def _stored(self) -> tuple[dict[str, str], dict]:
        ids = {}
        for row in self._git("ls-tree", "-r", "-z", REMOTE).stdout.split("\0"):
            if row:
                about, path = row.split("\t", 1)
                ids[path] = about.split()[2]
        big = {}
        if BIG_LIST in ids:
            big = json.loads(self._git("cat-file", "blob", ids.pop(BIG_LIST)).stdout)
        ids = {path: known for path, known in ids.items() if not path.startswith("big/")}
        ids.update({path: about["sha256"] for path, about in big.items()})
        for path in ids:  # a name must never lead outside the data folder
            if not (self._data / path).resolve().is_relative_to(self._data.resolve()):
                raise CollectorError(f"The repository has a file with a strange name: {path}")
        return ids, big

    def _remember(self, seen: dict, paths: Iterable[str], ids: dict[str, str]) -> None:
        for path in paths:
            seen[path] = {"stamp": [*_stamp(self._data / path)], "id": ids[path]}
        fresh = self._seen_file.with_suffix(".new")
        fresh.write_text(json.dumps(seen), "utf-8")
        fresh.replace(self._seen_file)

    # Files to and from git

    def _write_files(self, paths: list[str], big: dict) -> None:
        small = [p for p in paths if p not in big]
        if small:
            print(f"Writing {len(small)} files", flush=True)
            self._index_from(REMOTE)
            self._git("checkout-index", "-f", "-z", "--stdin", text="\0".join(small) + "\0")
        for path in (p for p in paths if p in big):
            print(f"Putting {path} together", flush=True)
            file = self._data / path
            file.parent.mkdir(parents=True, exist_ok=True)
            fresh = file.with_name(file.name + ".new")
            with fresh.open("wb") as target:
                for part in big[path]["parts"]:
                    target.flush()
                    self._run(["cat-file", "blob", part], stdout=target)
            if _sha256(fresh) != big[path]["sha256"]:
                fresh.unlink()
                raise CollectorError(f"{path} did not arrive in one piece. Run this again.")
            fresh.replace(file)

    def _batches(self, paths: list[str]) -> Iterator[list[str]]:
        batch, size = [], 0
        for path in paths:
            batch.append(path)
            size += (self._data / path).stat().st_size
            if size >= BATCH:
                yield batch
                batch, size = [], 0
        if batch:
            yield batch

    def _commit_and_push(self, paths: list[str], ids: dict[str, str], now: datetime) -> None:
        stamps = {p: _stamp(self._data / p) for p in paths}
        small = [p for p in paths if stamps[p][0] <= LARGEST]
        if small:
            text = "\0".join(small) + "\0"
            self._git("add", "-f", "--pathspec-from-file=-", "--pathspec-file-nul", text=text)
        large = [p for p in paths if stamps[p][0] > LARGEST]
        if large:
            stored = self._git("cat-file", "blob", f":{BIG_LIST}", check=False)
            big = json.loads(stored.stdout) if stored.returncode == 0 else {}
            for path in large:
                big[path] = {"sha256": ids[path], "parts": self._add_parts(path)}
            listed = self._hash(json.dumps(big, indent=1, sort_keys=True).encode())
            self._cache(listed, BIG_LIST)
        if any(_stamp(self._data / p) != stamps[p] for p in paths):
            raise CollectorError("A file changed while it was being sent. Run this again later.")
        self._git("commit", "-q", "--allow-empty", "-m", f"Data saved {now:%d %b %Y %H:%M}")
        if self._show("push", "--progress", "origin", f"HEAD:refs/heads/{BRANCH}"):
            raise CollectorError(
                "GitHub did not take the files. The reason is above.\n"
                "What was sent before is safe. Run this again to continue."
            )
        self._git("update-ref", REMOTE, "HEAD")
        seen = json.loads(self._seen_file.read_text("utf-8"))
        self._remember(seen, paths, ids)

    def _add_parts(self, path: str) -> list[str]:
        parts = []
        with (self._data / path).open("rb") as source:
            while piece := source.read(LARGEST):
                parts.append(self._hash(piece))
                self._cache(parts[-1], f"big/{path}.{len(parts):02}")
        return parts

    def _hash(self, content: bytes) -> str:
        done = self._run(["hash-object", "-w", "--stdin"], input=content, stdout=subprocess.PIPE)
        return done.stdout.decode().strip()

    def _cache(self, blob: str, path: str) -> None:
        self._git("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}")

    # Safety

    def _check_private(self) -> None:
        """Ask GitHub without signing in. A private repository does not exist for strangers."""
        try:
            with httpx.Client(timeout=30, transport=self._transport) as client:
                code = client.get(f"{GITHUB_API}/repos/{self._name}").status_code
        except httpx.HTTPError:
            raise CollectorError("GitHub did not answer. Check the internet connection.") from None
        if code == 200:
            raise CollectorError(
                f"Nothing was sent: {self._name} is public. The brokers don't allow their prices "
                "to be published. Make the repository private on GitHub first."
            )
        if code != 404:
            raise CollectorError(
                f"Nothing was sent: GitHub did not say whether {self._name} is private "
                f"(HTTP {code}). Try again later."
            )

    def _check_no_keys(self, paths: list[str]) -> None:
        for path in paths:
            if PRIVATE_NAME.search(path):
                raise CollectorError(f"Nothing was sent: {path} looks like a private file.")
            if path.endswith(".parquet"):
                continue
            text = (self._data / path).read_text("utf-8", errors="replace")
            if any(key in text for key in self._keys):
                raise CollectorError(f"Nothing was sent: {path} contains one of your keys.")

    def _warn_when_large(self) -> None:
        about = self._git("count-objects", "-v").stdout
        size = sum(int(n) for n in re.findall(r"^size(?:-pack)?: (\d+)", about, re.MULTILINE))
        print(f"The saved data takes about {size * 1024 / 1e9:.1f} GB.")
        if size * 1024 > ADVISED:
            print("GitHub advises to stay under 5 GB. Move old recordings elsewhere soon.")

    # Git

    def _alone(self) -> SingleInstance:
        return SingleInstance(self._data / "store.lock", "Saving or fetching is already running.")

    def _open(self) -> None:
        if not self._name:
            raise CollectorError("config.toml has no repository under [backup].")
        if not shutil.which("git"):
            raise CollectorError("Git is not installed. Get it from https://git-scm.com.")
        if not (self._git_dir / "HEAD").exists():
            self._data.mkdir(parents=True, exist_ok=True)
            self._run(["init", "-q", "--bare", str(self._git_dir)], plain=True)
        settings = {
            "core.bare": "false",
            "core.autocrlf": "false",
            "core.longpaths": "true",
            "core.compression": "1",  # Parquet files are compressed already
            "gc.auto": "0",
            "http.postBuffer": "524288000",
            "remote.origin.url": self._address,
        }
        for name, value in settings.items():
            self._git("config", name, value)
        if not self._git("config", "user.email", check=False).stdout.strip():
            self._git("config", "user.email", "trading-pred-app@localhost")
            self._git("config", "user.name", "trading-pred-app")

    def _index_from(self, tree: str | None) -> None:
        """Start from what GitHub has, so that nothing saved by another laptop is lost."""
        if tree:
            self._git("read-tree", tree)
            self._git("update-ref", "HEAD", tree)
        else:
            self._git("read-tree", "--empty")

    def _show(self, *arguments: str) -> int:
        """Let git print its progress, because this can take many minutes."""
        return self._run(arguments, check=False).returncode

    def _git(self, *arguments: str, text: str = "", check: bool = True):
        done = self._run(
            arguments,
            check=False,
            input=text.encode(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        done.stdout, done.stderr = (
            s.decode("utf-8", "replace") for s in (done.stdout, done.stderr)
        )
        if check and done.returncode:
            raise CollectorError(f"Git stopped: {_last(done.stderr)}")
        return done

    def _run(self, arguments: Iterable[str], plain: bool = False, check: bool = True, **options):
        places = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        if not plain:
            places |= {"GIT_DIR": str(self._git_dir), "GIT_WORK_TREE": str(self._data)}
            places["GIT_LITERAL_PATHSPECS"] = "1"
        try:
            return subprocess.run(
                ["git", *arguments], cwd=self._data, env=places, check=check, **options
            )
        except subprocess.CalledProcessError:
            raise CollectorError("Git stopped. Is the disk full?") from None


def install_models(home: Path) -> list[str]:
    """Put the trained models that come with the code where the app reads them."""
    added = []
    for file in sorted((home / "models").glob("*/pair*.json")):
        target = home / "data" / "engine" / file.parent.name / file.name
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as fresh:
                fresh.write(file.read_bytes())
            Path(fresh.name).replace(target)
            added.append(f"{file.parent.name} {file.name}")
    return added


def _stamp(file: Path) -> tuple[int, int]:
    about = file.stat()
    return about.st_size, about.st_mtime_ns


def _sha256(file: Path) -> str:
    with file.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _lines(paths: list[str]) -> str:
    return "\n".join(paths) + "\n"


def _last(text: str) -> str:
    return next((line.strip() for line in reversed(text.splitlines()) if line.strip()), "no reason")
