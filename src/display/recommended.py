"""Every BUY, SELL and EXIT the screen showed today, and whether a trade followed it.

It is worked out from the rows that `record` keeps, so it also covers what was shown before the
app was closed and opened again.
"""

import json
import logging
from dataclasses import dataclass
from pathlib import Path

from collector.market import from_ms

log = logging.getLogger("display")

SIDES = ("call", "put")
LATE_MS = 2 * 60_000  # buying by hand takes a moment, so a trade this soon after still counts
GAP_MS = 90_000  # a row comes every minute, so a longer gap means the app was closed


@dataclass
class Recommendation:
    action: str  # buy, sell or exit; an exit is only a suggestion
    app: str  # whose trades the screen followed
    index: str
    side: str
    strike: float | None
    price: float | None
    why: str
    from_ms: int
    until_ms: int | None = None  # when it left the screen; None while it is still there
    done: dict | None = None  # the first trade that followed it


class Recommended:
    def __init__(self):
        self.all: list[Recommendation] = []
        self._seen: dict[str, int] = {}  # the last row of each index
        self._bought: dict[tuple, float] = {}  # strikes, for rows that do not say what is held

    @classmethod
    def read(cls, file: Path) -> "Recommended":
        result = cls()
        try:
            lines = file.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return result
        except (OSError, ValueError) as error:
            log.warning("%s could not be read, so its signals are not listed: %s", file.name, error)
            return result
        for line in lines:
            try:
                result.add(json.loads(line))
            except (ValueError, KeyError, TypeError):
                continue  # a line that was cut off when the computer stopped
        return result

    def add(self, row: dict) -> None:
        if row["type"] in ("minute", "signal"):
            self._screen(row)
        elif row["type"] == "fill":
            self._fill(row)

    def _screen(self, row: dict) -> None:
        index, now = row["index"], row["time_ms"]
        before = self._seen.get(index, now)
        self._seen[index] = now
        ended = before if now - before > GAP_MS else now
        for side in SIDES:
            shown, app = row[side]["shown"], row["following"]
            here = [
                r for r in self.all if r.until_ms is None and (r.index, r.side) == (index, side)
            ]
            for old in here:
                if (old.action.upper(), old.app) != (shown, app):
                    old.until_ms = ended
            if shown in ("BUY", "SELL", "EXIT") and not any(r.until_ms is None for r in here):
                strike, price = row[side]["strike"], row[side]["price"]
                if shown != "BUY":
                    unknown = [self._bought.get((app, index, side)), None]
                    strike, price = row[side].get("held", unknown)
                self.all.append(
                    Recommendation(
                        shown.lower(),
                        app,
                        index,
                        side,
                        strike,
                        price,
                        row[side].get("why", ""),
                        now,
                    )  # fmt: skip
                )

    def _fill(self, row: dict) -> None:
        contract, asked = row["contract"], row.get("asked_ms") or row["time_ms"]
        wanted = (row["action"], row["app"], contract["index"], contract["side"])
        if row["action"] == "buy":
            self._bought[wanted[1:]] = contract["strike"]
        for r in reversed(self.all):
            if ("buy" if r.action == "buy" else "sell", r.app, r.index, r.side) != wanted:
                continue
            in_time = r.until_ms is None or asked <= r.until_ms + LATE_MS
            if r.done is None and r.from_ms <= asked and in_time:
                r.done = {
                    "time_ms": row["time_ms"],
                    "strike": contract["strike"],
                    "price": row["price"],
                    "by": row.get("by") or ("auto" if row.get("auto") else "you"),
                }
            return  # an earlier one was already over when this one came

    def listed(self, index: str, app: str | None = None) -> dict:
        """The list for one index, newest first, with the counts above it."""
        chosen = [r for r in self.all if r.index == index and app in (None, r.app)]
        acted = sum(r.done is not None for r in chosen)
        showing = sum(r.done is None and r.until_ms is None for r in chosen)
        return {
            "count": len(chosen),
            "acted": acted,
            "missed": len(chosen) - acted - showing,
            "showing": showing,
            "rows": [_row(r) for r in reversed(chosen)],
        }


def _row(r: Recommendation) -> dict:
    done = r.done and {**r.done, "time": _clock(r.done["time_ms"])}
    return {
        "action": r.action,
        "side": r.side,
        "strike": r.strike,
        "price": r.price,
        "why": r.why,
        "from": _clock(r.from_ms),
        "until": _clock(r.until_ms) if r.until_ms else None,
        "done": done,
    }


def _clock(milliseconds: int) -> str:
    return from_ms(milliseconds).strftime("%I:%M").lstrip("0")
