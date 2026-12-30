"""Indian market time, trading sessions and index expiry rules."""

import calendar
from bisect import bisect_left
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from .indexes import Index

IST = ZoneInfo("Asia/Kolkata")

# NSE's closing times on a normal day, newest first: the first day they applied, when derivatives
# stop, and when F&O shares stop trading freely because their closing auction starts.
# Checked on 29 December 2026 against the trades in Upstox's one-minute prices.
CLOSING_TIMES = (
    (date(2026, 12, 7), time(15, 45), time(15, 30)),
    (date(2026, 8, 3), time(15, 40), time(15, 15)),
    (date.min, time(15, 30), time(15, 30)),
)
# Index options stop earlier on the day they expire. Between August and December 2026 it was 15:40.
EXPIRING_CLOSE = time(15, 30)
# Weekly Nifty 50 options expired on Thursdays before this day, and on Tuesdays since.
TUESDAY_EXPIRY_FROM = date(2025, 9, 1)
# Holidays with only an hour of Diwali trading, on what would be an expiry day. Nothing expires
# on them. Checked against prices: options ended at 5 paise on 20 October 2025.
NO_EXPIRY = {date(2025, 10, 21)}
# Month and day of the holidays that always close the exchange, for expiries still to come.
FIXED_HOLIDAYS = {(1, 26), (5, 1), (8, 15), (10, 2), (12, 25)}
# Dhan's monthly Bank Nifty prices follow the last expiry in a calendar month. In these months
# that was a weekly contract. Checked against prices: the usual day had time value left.
LAST_EXPIRY_OF_MONTH = {
    date(2024, 1, 25): date(2024, 1, 31),
    date(2024, 4, 24): date(2024, 4, 30),
}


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
    """Hours for `day`. `start` and `end` are what the broker says, if it was asked."""
    start = start or at(day, 9, 15)
    _, usual_end, usual_cash_end = next(row for row in CLOSING_TIMES if row[0] <= day)
    usual_end = datetime.combine(day, usual_end, IST)
    if end is None:
        end = usual_end
    elif not at(day, 15, 30) <= end <= at(day, 16, 30):
        return Session(day, start, end, end)  # a special session, such as Diwali evening
    # A broker's calendar can lag behind a change, or be ahead of the table above. Recording a
    # few minutes too long is harmless, and stopping early loses prices, so the later one wins.
    return Session(day, start, max(end, usual_end), datetime.combine(day, usual_cash_end, IST))


def option_close(session: Session, expiry: date) -> datetime:
    """When the options that expire on `expiry` stop trading on this session's day."""
    late = session.cash_end < session.end and session.day >= CLOSING_TIMES[0][0]
    if expiry == session.day and late:
        return min(session.end, datetime.combine(session.day, EXPIRING_CLOSE, IST))
    return session.end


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


def _last_open(days: list[date], day: date) -> date:
    """`day` itself, or else the last day before it on which options could expire."""
    while (
        day in NO_EXPIRY
        or (day.month, day.day) in FIXED_HOLIDAYS
        or (days[0] <= day <= days[-1] and day not in days)
    ):
        day -= timedelta(days=1)
    return day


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
        day = _last_open(days, LAST_EXPIRY_OF_MONTH.get(day, day))
        expiries.append(day)
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return expiries


def weekly_expiries(trading_days: Iterable[date]) -> list[date]:
    """Weekly Nifty 50 expiries covering `trading_days`, plus the five weeks after them.

    The last one of a month is also the monthly expiry. Holidays work as for monthly ones.
    """
    days = sorted(set(trading_days))
    if not days:
        return []
    expiries = []
    monday = days[0] - timedelta(days=days[0].weekday())
    while monday <= days[-1] + timedelta(days=35):
        late = monday >= TUESDAY_EXPIRY_FROM
        day = monday + timedelta(days=calendar.TUESDAY if late else calendar.THURSDAY)
        day = _last_open(days, day)
        if day >= days[0]:
            expiries.append(day)
        monday += timedelta(days=7)
    return expiries


def expiries(index: Index, trading_days: Iterable[date]) -> list[date]:
    return weekly_expiries(trading_days) if index.weekly else monthly_expiries(trading_days)


def expiry_for(day: date, code: int, expiries: list[date]) -> date:
    """Expiry that was near (code 1) or next (code 2) on `day`."""
    return expiries[bisect_left(expiries, day) + code - 1]


def trading_expiry(index: Index, day: date, expiries: list[date]) -> date:
    """The contract to trade on `day`: the nearest, or the one after it on some expiry days."""
    nearest = expiry_for(day, 1, expiries)
    if nearest == day and index.skip_expiry_day:
        return expiry_for(day, 2, expiries)
    return nearest
