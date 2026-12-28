"""When the practice market is open."""

from datetime import date, datetime, timedelta

from collector import market


class OpenNow:
    """Open from the moment the server starts, so it can be used in the evening or at weekends.

    It pauses at 23:59 and opens again at midnight, because one recording covers one date.
    """

    def __init__(self, started: datetime, minutes: float | None = None):
        self._started = started
        self._until = started + timedelta(minutes=minutes) if minutes else None

    def session(self, day: date) -> market.Session | None:
        if day < self._started.date():
            return None
        start = max(self._started, market.at(day, 0, 0))
        end = market.at(day, 23, 59)
        if self._until:
            end = min(end, self._until)
        return market.Session(day, start, end, end) if start < end else None


class RealHours:
    """9:15 to 15:40 on weekdays, with the shares stopping at 15:15. Holidays are not known."""

    def session(self, day: date) -> market.Session | None:
        return market.session_for(day) if day.weekday() < 5 else None
