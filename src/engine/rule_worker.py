"""Tests your own rules in a process of its own, so that live prices never wait for it.

It reads one request a line and answers in lines, both as JSON. The past days stay in memory
between tests. Run by the rules page: `python -m engine.rule_worker <home folder>`.
"""

import json
import logging
import sys
import traceback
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

    days = None
    for line in sys.stdin:
        try:
            asked = json.loads(line)
            chosen = settings.load(home, NIFTY)
            if days is None:
                data = home / "data"
                days = rule_days.load(
                    RealSource(data, NIFTY),
                    IndexBars(data / "history").days(NIFTY.id),
                    data / "engine" / NIFTY.id / "rule-days",
                    chosen,
                    lambda done, count: say(done=done, count=count),
                )
            if days is None:
                raise CollectorError(NO_PRICES)
            rule = own_rules.read(asked["rule"])
            say(report=rule_test.run(rule, days, chosen, asked["newest"], asked["tried"]))
        except CollectorError as error:
            say(problem=str(error))
        except Exception:
            traceback.print_exc()
            say(problem="The test stopped with a fault. The black window shows why.")


if __name__ == "__main__":
    main()
