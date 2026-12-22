"""Working calendars as MS Project and Primavera files have them.

``SourceCalendar`` says what the file says about a day. What a program takes over from it is decided
in ``availability``: a program counts the working days of one calendar, which is not the file's.
"""

from __future__ import annotations

import calendar as months
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import NamedTuple, TypeVar

ONE_DAY = timedelta(days=1)
# Working minutes from Monday to Sunday where a file does not say: five days of eight hours.
USUAL_WEEK = (480.0,) * 5 + (0.0, 0.0)
# A recurrence is written out for these years: a program cannot start earlier or last longer.
_FROM, _TO = date(2000, 1, 1), date(2099, 12, 31)

_WEEKDAYS = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")

Week = tuple[float | None, ...]
Works = Callable[[date], bool]
T = TypeVar("T")


def dates(first: date, last: date) -> Iterator[date]:
    """Every day from ``first`` to ``last``, both included."""
    while first <= last:
        yield first
        first += ONE_DAY


def runs(days: dict[date, T], works: Works) -> list[tuple[date, date, T]]:
    """The days as ranges of one value. A gap in which nobody ``works`` does not break a range."""
    out: list[tuple[date, date, T]] = []
    for day in sorted(days):
        if (
            out
            and out[-1][2] == days[day]
            and not any(map(works, dates(out[-1][1] + ONE_DAY, day - ONE_DAY)))
        ):
            out[-1] = (out[-1][0], day, days[day])
        else:
            out.append((day, day, days[day]))
    return out


# Of two exceptions for one day the first in this order stands.
SINGLE, DAILY, YEARLY, MONTHLY, WEEKLY = range(5)


class Spell(NamedTuple):
    """An exception of a calendar: the days from ``first`` to ``last`` have ``minutes`` of work each."""

    first: date
    last: date
    minutes: float = 0.0
    name: str = ""
    recurs: int = SINGLE


class Units(NamedTuple):
    """Units of a resource from ``first`` to ``last``, both included."""

    first: date
    last: date
    units: int


@dataclass
class SourceCalendar:
    """One calendar of a file; where it is silent, its base calendar speaks."""

    name: str
    # Working minutes from Monday to Sunday; None: as in the base calendar.
    week: Week = (None,) * 7
    spells: list[Spell] = field(default_factory=list)
    # Weeks that hold between two dates only, for the calendars based on this one as well.
    spans: list[tuple[date, date, Week]] = field(default_factory=list)
    base: SourceCalendar | None = None

    @property
    def chain(self) -> list[SourceCalendar]:
        """This calendar, its base, the base of that one and so on."""
        out = [self]
        while out[-1].base is not None:
            out.append(out[-1].base)
        return out

    @property
    def usual(self) -> tuple[float, ...]:
        """Working minutes from Monday to Sunday of a week without exceptions."""
        under = self.base.usual if self.base is not None else USUAL_WEEK
        return tuple(under[k] if own is None else own for k, own in enumerate(self.week))

    def days(self, first: date, last: date) -> dict[date, Spell]:
        """The days of ``[first, last]`` the calendar makes an exception for.

        An exception of the calendar itself stands over one of its base, and both over a week
        that holds between two dates.
        """
        chain, usual = self.chain, self.usual
        found: dict[date, Spell] = {}
        for start, end, week in (span for row in reversed(chain) for span in reversed(row.spans)):
            for day in dates(max(first, start), min(last, end)):
                minutes = week[day.weekday()]
                if minutes is None or (minutes > 0) == (usual[day.weekday()] > 0):
                    found.pop(day, None)
                else:
                    found[day] = Spell(day, day, minutes)
        for row in reversed(chain):
            for spell in sorted(row.spells, key=lambda spell: -spell.recurs):
                for day in dates(max(first, spell.first), min(last, spell.last)):
                    found[day] = spell
        return found

    def open_days(self, first: date, last: date) -> int:
        """How many days from ``first`` to ``last`` have working time."""
        special, usual = self.days(first, last), self.usual
        return sum(
            (special[day].minutes if day in special else usual[day.weekday()]) > 0
            for day in dates(first, last)
        )

    def is_five_days(self, minutes_per_day: float) -> bool:
        """Whether a week has five working days of about this length (or no working time at all)."""
        total, open_days = sum(self.usual), sum(1 for minutes in self.usual if minutes > 0)
        return not total or (open_days == 5 and abs(total / 5 - minutes_per_day) < minutes_per_day / 4)

    @property
    def said(self) -> str:
        """The working week in words: «пн–пт, 40 ч»."""
        days = [k for k, minutes in enumerate(self.usual) if minutes > 0]
        if not days:
            return "без рабочих дней"
        if len(days) > 2 and days == list(range(days[0], days[-1] + 1)):
            named = f"{_WEEKDAYS[days[0]]}–{_WEEKDAYS[days[-1]]}"
        else:
            named = ", ".join(_WEEKDAYS[k] for k in days)
        return f"{named}, {sum(self.usual) / 60:g} ч".replace(".", ",")


def link_bases(calendars: dict[str, SourceCalendar], base_of: dict[str, str]) -> None:
    """Point every calendar at its base; a base that leads back to the calendar is left out."""
    for key, row in calendars.items():
        base = calendars.get(base_of.get(key, ""))
        if base is not None and all(row is not other for other in base.chain):
            row.base = base


def elapsed_days(minutes: float) -> float:
    """Working days in elapsed time: it runs round the clock, and five dates of seven are working days."""
    return minutes / 1440 * 5 / 7


def working_days(minutes: float, calendar: SourceCalendar | None, minutes_per_day: float) -> float:
    """Working time as days of a five-day week.

    A planner enters days of ``minutes_per_day``, but the dates of the file follow its calendar:
    ten such days take less than a week of round-the-clock work. The number stays as it was entered
    when the calendar has five days of about that length.
    """
    if calendar is None or calendar.is_five_days(minutes_per_day):
        return minutes / minutes_per_day
    return minutes * 5 / sum(calendar.usual)


_CLOCK = re.compile(r"\s*(\d{1,2}):(\d{2})(?::\d{2}(?:\.\d+)?)?\s*([AP]M)?\s*$", re.IGNORECASE)


def _clock(text: str) -> int:
    """Minutes from midnight of ``17:00``, ``17:00:00`` or ``5:00 PM``."""
    match = _CLOCK.match(text)
    if match is None:
        raise ValueError(f"{text!r} is not a time of a day")
    hour, half = int(match[1]), (match[3] or "").upper()
    if half:
        hour = hour % 12 + (12 if half == "PM" else 0)
    return hour * 60 + int(match[2])


def is_midnight(text: str | None) -> bool:
    return _clock(text or "00:00") % 1440 == 0


def shift_minutes(start: str, end: str) -> float:
    """Minutes between two times of a day; midnight as the end is the end of the day."""
    return float((_clock(end) - _clock(start)) % 1440 or 1440)


def open_range(first: date | None, last: date | None) -> tuple[date, date]:
    """Dates of an availability row. MS Project writes 1984 and 2049 where a row has no start or end."""
    return (
        first if first is not None and first > date(1984, 1, 1) else date.min,
        last if last is not None and last < date(2049, 12, 31) else date.max,
    )


def supply(rows: list[Units], start: date | None) -> tuple[int, list[Units]]:
    """The most units from ``start`` on and the days that have fewer; days no row covers have none."""
    begin = start or date.min
    rows = sorted(row for row in rows if row.last >= begin and row.first <= row.last)
    if not rows:
        return 0, []
    marks = {begin}
    for row in rows:
        marks.add(max(begin, row.first))
        if row.last < date.max:
            marks.add(row.last + ONE_DAY)
    ordered = sorted(marks)
    most = max(row.units for row in rows)
    fewer: list[Units] = []
    for index, first in enumerate(ordered):
        last = ordered[index + 1] - ONE_DAY if index + 1 < len(ordered) else date.max
        units = max((row.units for row in rows if row.first <= first <= row.last), default=0)
        if units < most:
            if fewer and fewer[-1].units == units and fewer[-1].last + ONE_DAY == first:
                fewer[-1] = fewer[-1]._replace(last=last)
            else:
                fewer.append(Units(first, last, units))
    return most, fewer


# ---------- recurring exceptions ----------


def _nth(year: int, month: int, position: int, weekdays: frozenset[int]) -> date:
    """The day of the month at ``position`` (0 the first, 4 the last) among those of ``weekdays``."""
    size = months.monthrange(year, month)[1]
    found = [day for day in dates(date(year, month, 1), date(year, month, size)) if day.weekday() in weekdays]
    return found[-1 if position >= 4 else position]


def _dated(year: int, month: int, day: int) -> date:
    return date(year, month, min(max(day, 1), months.monthrange(year, month)[1]))


def in_order(exceptions: list[list[Spell]]) -> list[Spell]:
    """The spells of all the exceptions, by the day each begins: of two alike the later one stands."""
    began = sorted((days for days in exceptions if days), key=lambda days: days[0].first)
    return [spell for days in began for spell in days]


def by_day(first: date, last: date, every: int) -> list[date]:
    """Every ``every``-th day from ``first`` on."""
    out = []
    for index, day in enumerate(dates(first, min(last, _TO))):
        if index % every == 0 and day >= _FROM:
            out.append(day)
    return out


def by_week(first: date, last: date, every: int, weekdays: frozenset[int]) -> list[date]:
    """The weekdays named (Monday is 0) of every ``every``-th week from that of ``first`` on.

    Weeks begin on Sunday, as those of a recurrence do in MS Project.
    """
    sunday = first - timedelta(days=(first.weekday() + 1) % 7)
    return [
        day
        for day in dates(max(first, _FROM), min(last, _TO))
        if day.weekday() in weekdays and (day - sunday).days // 7 % every == 0
    ]


def by_month(
    first: date,
    last: date,
    every: int,
    *,
    month: int | None = None,
    day: int = 1,
    position: int = 0,
    weekdays: frozenset[int] | None = None,
) -> list[date]:
    """One day of every ``every``-th month, or of ``month`` of each year.

    It is the ``day`` of the month or, with ``weekdays``, the one at ``position`` among them. When
    that ``day`` is over in the first month, the count begins with the next one.
    """
    out = []
    begin = first.year * 12 + first.month - 1 + (weekdays is None and day < first.day)
    for index in range(max(begin, _FROM.year * 12), min(last, _TO).year * 12 + 12):
        year, number = index // 12, index % 12 + 1
        if (number != month) if month is not None else ((index - begin) % every != 0):
            continue
        found = _dated(year, number, day) if weekdays is None else _nth(year, number, position, weekdays)
        if first <= found <= last:
            out.append(found)
    return out
