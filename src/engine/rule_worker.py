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

from . import own_rules, rule_days, rule_test, settings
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

    kept = {}  # the usual days, and the ones with more strikes
    for line in sys.stdin:
        try:
            asked = json.loads(line)
            chosen = settings.load(home, NIFTY)
            look = asked.get("look")  # one trade, to draw on a chart
            rule = None if look else own_rules.read(asked["rule"])
            wide = bool(look["wide"]) if look else rule.strike is not None
            if kept.get(wide) is None:
                kept.clear()  # both together would take a lot of memory
                data = home / "data"
                kept[wide] = rule_days.load(
                    RealSource(data, NIFTY),
                    IndexBars(data / "history").days(NIFTY.id),
                    data / "engine" / NIFTY.id / ("rule-days-wide" if wide else "rule-days"),
                    chosen,
                    lambda done, count: say(done=done, count=count),
                    wide,
                )
            if kept[wide] is None:
                raise CollectorError(NO_PRICES)
            if look:
                day = date.fromisoformat(look["day"])
                say(chart=rule_test.one_day(kept[wide], day, look["side"], look["option"]))
                continue
            period = asked.get("period")
            if period:
                period = [date.fromisoformat(day) if day else None for day in period]
            tried = asked["tried"]
            say(report=rule_test.run(rule, kept[wide], chosen, asked["newest"], tried, period))
        except CollectorError as error:
            say(problem=str(error))
        except Exception:
            traceback.print_exc()
            say(problem="The test stopped with a fault. The black window shows why.")


if __name__ == "__main__":
    main()
