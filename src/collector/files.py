"""Save files on Windows, where nobody can replace a file while another program is reading it.

Virus scanners, backup tools and people open files at any moment, usually for a blink.
"""

import json
import logging
import time
from pathlib import Path

log = logging.getLogger("files")

PAUSE_SECONDS = 0.02
AGAIN_SECONDS = 2


def swap(temporary: Path, file: Path, patience: float = 3) -> None:
    """Put a finished temporary file in place, trying for `patience` seconds if it is in use."""
    end = time.monotonic() + patience
    while True:
        try:
            temporary.replace(file)
            return
        except PermissionError:
            if time.monotonic() >= end:
                raise
            time.sleep(PAUSE_SECONDS)


def write_text(file: Path, text: str, patience: float = 3) -> None:
    """Write to a temporary name first, so a crash never leaves a half-written file."""
    file.parent.mkdir(parents=True, exist_ok=True)
    temporary = file.with_suffix(".tmp")
    temporary.write_text(text, encoding="utf-8")
    swap(temporary, file, patience)


class Saver:
    """Saves for the running app, which must never stop because a file is in use.

    What cannot be saved now is kept, and `retry` tries again. The newest version wins.
    """

    def __init__(self):
        self._unsaved: dict[Path, str] = {}
        self._next = 0.0

    def save(self, file: Path, values: dict) -> bool:
        text = json.dumps(values, indent=1)
        # Short, because prices and buttons wait meanwhile.
        return self._write(file, text, patience=0.2)

    def retry(self) -> None:
        """Call this often. It does nothing unless something is still unsaved."""
        if self._unsaved and time.monotonic() >= self._next:
            for file, text in list(self._unsaved.items()):
                self._write(file, text, patience=0)

    def _write(self, file: Path, text: str, patience: float) -> bool:
        try:
            write_text(file, text, patience)
        except OSError as error:
            if file not in self._unsaved:
                log.warning("%s could not be saved, so it is tried again: %s", file.name, error)
            self._unsaved[file] = text
            self._next = time.monotonic() + AGAIN_SECONDS
            return False
        if self._unsaved.pop(file, None) is not None:
            log.info("%s is saved now", file.name)
        return True
