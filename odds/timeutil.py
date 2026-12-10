"""Dates and times. Everything the site shows is in US Eastern time."""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")


def now_et() -> datetime:
    return datetime.now(timezone.utc).astimezone(ET)


def ms_to_et(ms: float) -> datetime:
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).astimezone(ET)


def et_date_of_ms(ms: float) -> date:
    return ms_to_et(ms).date()


class PeriodCalendar:
    """Maps ESPN scoring periods (one per day) to calendar dates.

    ESPN numbers each day of the fantasy season. We learn the numbering from
    the NHL schedule: period N's games are all on the same Eastern date.
    """

    def __init__(self, sp_dates: dict):
        # sp_dates: {scoring_period: date of that period's games}
        offsets = Counter((d - date(2000, 1, 1)).days - sp for sp, d in sp_dates.items())
        if not offsets:
            raise ValueError("No NHL games found to line up ESPN's days with dates.")
        self._base = offsets.most_common(1)[0][0]

    def date_of(self, sp: int) -> date:
        return date(2000, 1, 1) + timedelta(days=self._base + sp)

    def sp_of(self, d: date) -> int:
        return (d - date(2000, 1, 1)).days - self._base


def short_day(d: date) -> str:
    return d.strftime("%a %b ") + str(d.day)


def fmt_time(dt: datetime) -> str:
    """'7:05 PM' style, without a leading zero."""
    return dt.strftime("%I:%M %p").lstrip("0")


def fmt_stamp(dt: datetime) -> str:
    return f"{dt.strftime('%a %b')} {dt.day}, {fmt_time(dt)} ET"
