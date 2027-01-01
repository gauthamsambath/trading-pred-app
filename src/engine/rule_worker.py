"""Tests your own rules in a process of its own, so that live prices never wait for it.

It reads one request a line and answers in lines, both as JSON. The past days stay in memory
between tests. Run by the rules page: `python -m engine.rule_worker <home folder>`.
"""

import json
import logging
import sys
import traceback
from datetime import date
from pathlib import Path

from collector.config import CollectorError
from collector.indexes import NIFTY

from . import legs, own_rules, rule_days, rule_test, settings, strategy_test
from .sources import IndexBars, RealSource

NO_PRICES = (
    "There are no past Nifty 50 option prices on this computer yet, so nothing can be tested. "
    "Run scripts\\download-history.bat first."
)


def main() -> None:
    home = Path(sys.argv[1])
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)

    def say(**message) -> None:
        print(json.dumps(message, allow_nan=False), flush=True)

    def period_of(asked: dict) -> list[date | None] | None:
        period = asked.get("period")
        return period and [date.fromisoformat(day) if day else None for day in period]

    def busy(done: int, count: int) -> None:
        say(done=done, count=count)

    # The usual days, the ones with more strikes, or the ones for strategies of several options.
    # Only one of them at a time, because together they would take a lot of memory.
    kept = {}
    for line in sys.stdin:
        try:
            asked = json.loads(line)
            chosen = settings.load(home, NIFTY)
            data = home / "data"
            if "strategy" in asked:
                strategy = legs.read(asked["strategy"])
                if not kept.get("strategies"):
                    kept.clear()
                    folder = data / "engine" / NIFTY.id / "strategy-days"
                    source = RealSource(data, NIFTY)
                    kept["strategies"] = strategy_test.load(source, folder, busy)
                if not kept["strategies"]:
                    raise CollectorError(NO_PRICES)
                days, period = kept["strategies"], period_of(asked)
                newest, tried = asked["newest"], asked["tried"]
                say(report=strategy_test.run(strategy, days, chosen, newest, tried, period))
                continue
            look = asked.get("look")  # one trade, to draw on a chart
            rule = None if look else own_rules.read(asked["rule"])
            wide = bool(look["wide"]) if look else rule.strike is not None
            if kept.get(wide) is None:
                kept.clear()
                kept[wide] = rule_days.load(
                    RealSource(data, NIFTY),
                    IndexBars(data / "history").days(NIFTY.id),
                    data / "engine" / NIFTY.id / ("rule-days-wide" if wide else "rule-days"),
                    chosen,
                    busy,
                    wide,
                )
            if kept[wide] is None:
                raise CollectorError(NO_PRICES)
            if look:
                day = date.fromisoformat(look["day"])
                say(chart=rule_test.one_day(kept[wide], day, look["side"], look["option"]))
                continue
            period, tried = period_of(asked), asked["tried"]
            say(report=rule_test.run(rule, kept[wide], chosen, asked["newest"], tried, period))
        except CollectorError as error:
            say(problem=str(error))
        except Exception:
            traceback.print_exc()
            say(problem="The test stopped with a fault. The black window shows why.")


if __name__ == "__main__":
    main()
