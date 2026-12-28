"""Indian market time, trading sessions and Bank Nifty expiry rules."""

import calendar
from bisect import bisect_left, bisect_right
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

# From this day NSE trades derivatives until 15:40, and F&O shares stop continuous
# trading at 15:15 for the closing auction.
LATE_CLOSE_FROM = date(2026, 8, 3)


@dataclass(frozen=True)
class Session:
    """One trading day. `cash_end` is when the shares behind the index stop trading freely."""

    day: date
    start: datetime
    end: datetime
    cash_end: datetime


def at(day: date, hour: int, minute: int) -> datetime:
    return datetime.combine(day, time(hour, minute), IST)


def session_for(day: date, start: datetime | None = None, end: datetime | None = None) -> Session:
    start = start or at(day, 9, 15)
    end = end or at(day, 15, 30)
    cash_end = end
    if day >= LATE_CLOSE_FROM and end in (at(day, 15, 30), at(day, 15, 40)):
        # Broker calendars can still list the old 15:30 close, so apply the rule here.
        end, cash_end = at(day, 15, 40), at(day, 15, 15)
    return Session(day, start, end, cash_end)


def now() -> datetime:
    return datetime.now(IST)


def from_ms(milliseconds: int) -> datetime:
    return datetime.fromtimestamp(milliseconds / 1000, IST)


def expiry_weekday(year: int, month: int) -> int:
    """Weekday of the monthly Bank Nifty expiry (Monday is 0).

    Last Thursday until February 2024, last Wednesday from March 2024, last Thursday from
    January 2025, last Tuesday from September 2025.
    """
    period = (year, month)
    if period >= (2025, 9):
        return calendar.TUESDAY
    if period >= (2025, 1):
        return calendar.THURSDAY
    if period >= (2024, 3):
        return calendar.WEDNESDAY
    return calendar.THURSDAY


def monthly_expiries(trading_days: Iterable[date]) -> list[date]:
    """Monthly expiries covering `trading_days`, plus the three months after them.

    An expiry that falls on a holiday moves to the trading day before it.
    """
    days = sorted(set(trading_days))
    if not days:
        return []
    expiries = []
    year, month = days[0].year, days[0].month
    last = days[-1] + timedelta(days=92)
    while (year, month) <= (last.year, last.month):
        day = date(year, month, calendar.monthrange(year, month)[1])
        while day.weekday() != expiry_weekday(year, month):
            day -= timedelta(days=1)
        if days[0] <= day <= days[-1]:
            day = days[bisect_right(days, day) - 1]
        expiries.append(day)
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return expiries


def expiry_for(day: date, code: int, expiries: list[date]) -> date:
    """Expiry that was near (code 1) or next (code 2) on `day`."""
    return expiries[bisect_left(expiries, day) + code - 1]
