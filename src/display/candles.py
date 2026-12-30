"""One-minute candles of today, built from live prices, for the price chart."""

from datetime import datetime

from collector.market import Session

MINUTE = 60_000

# Start of the candle in milliseconds, open, high, low, close, and the units traded in it.
Bar = tuple[int, float, float, float, float, float]


def ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


class Candles:
    def __init__(self, session: Session):
        self._start, self._end = ms(session.start), ms(session.end)
        self._bars: dict[str, dict[int, Bar]] = {}
        self._traded: dict[str, float] = {}  # units traded today, as last reported

    def add(self, key: str, now: datetime, price: float, traded: float | None = None) -> None:
        """One price. `traded` is the day's total volume so far, for what has a volume."""
        moment = ms(now)
        if not self._start <= moment < self._end:
            return
        start = moment - moment % MINUTE
        units = 0.0
        if traded:
            # Opened in the middle of the day, the first total says nothing about this minute.
            known = self._traded.get(key, 0 if moment < self._start + MINUTE else traded)
            units = max(traded - known, 0)
            self._traded[key] = traded
        bars = self._bars.setdefault(key, {})
        if start in bars:
            _, first, high, low, _, volume = bars[start]
            bars[start] = (start, first, max(high, price), min(low, price), price, volume + units)
        else:
            bars[start] = (start, price, price, price, price, units)

    def fill(self, key: str, candles: list[Bar], now: datetime) -> None:
        """Take over the broker's candles, which are complete even if this app was closed."""
        bars = self._bars.setdefault(key, {})
        running = ms(now) - ms(now) % MINUTE
        for bar in candles:
            start = bar[0]
            if not self._start <= start < self._end or start > running:
                continue
            own = bars.get(start)
            if start == running and own:
                _, first, high, low, last, volume = bar
                last = own[4]  # what arrived here is newer
                bar = (start, first, max(high, own[2]), min(low, own[3]), last, max(volume, own[5]))
            bars[start] = bar

    def bars(self, key: str) -> list[Bar]:
        bars = self._bars.get(key, {})
        return [bars[start] for start in sorted(bars)]

    def recent(self, key: str, count: int) -> list[Bar]:
        bars = self._bars.get(key, {})
        return [bars[start] for start in sorted(bars)[-count:]]

    def before(self, key: str, moment: int) -> float | None:
        """The last price up to the minute of `moment`."""
        found = [bar for bar in self.bars(key) if bar[0] <= moment]
        return found[-1][4] if found else None
