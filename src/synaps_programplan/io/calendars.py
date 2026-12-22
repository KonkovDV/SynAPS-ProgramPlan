"""Working calendars as MS Project and Primavera files have them.

``SourceCalendar`` says what the file says about a day. What a program takes over from it is decided
in ``availability``: a program counts the working days of one calendar, which is not the file's.
"""

from __future__ import annotations

import calendar as months
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import NamedTuple

ONE_DAY = timedelta(days=1)
# Working minutes from Monday to Sunday where a file does not say: five days of eight hours.
USUAL_WEEK = (480.0,) * 5 + (0.0, 0.0)
# A recurrence is written out for these years: a program cannot start earlier or last longer.
_FROM, _TO = date(2000, 1, 1), date(2099, 12, 31)

Week = tuple[float | None, ...]


def dates(first: date, last: date) -> Iterator[date]:
    """Every day from ``first`` to ``last``, both included."""
    while first <= last:
        yield first
        first += ONE_DAY


class Spell(NamedTuple):
    """An exception of a calendar: the days from ``first`` to ``last`` have ``minutes`` of work each."""

    first: date
    last: date
    minutes: float = 0.0
    name: str = ""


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
    # Weeks that hold between two dates only.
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

    def _by_week(self, day: date) -> float:
        weekday = day.weekday()
        spans = (week[weekday] for first, last, week in self.spans if first <= day <= last)
        own = next(spans, None)
        if own is None:
            own = self.week[weekday]
        if own is not None:
            return own
        return self.base._by_week(day) if self.base is not None else USUAL_WEEK[weekday]

    def days(self, first: date, last: date) -> dict[date, Spell]:
        """The days of ``[first, last]`` the calendar makes an exception for.

        An exception of the calendar itself stands over one of its base, and both over a week
        that holds between two dates.
        """
        chain, usual = self.chain, self.usual
        found: dict[date, Spell] = {}
        for start, end in {(start, end) for row in chain for start, end, _ in row.spans}:
            for day in dates(max(first, start), min(last, end)):
                minutes = self._by_week(day)
                if (minutes > 0) != (usual[day.weekday()] > 0):
                    found[day] = Spell(day, day, minutes)
        for row in reversed(chain):
            for spell in reversed(row.spells):
                for day in dates(max(first, spell.first), min(last, spell.last)):
                    found[day] = spell
        return found

    def works(self, day: date) -> bool:
        spell = self.days(day, day).get(day)
        return (self._by_week(day) if spell is None else spell.minutes) > 0


def link_bases(calendars: dict[str, SourceCalendar], base_of: dict[str, str]) -> None:
    """Point every calendar at its base; a base that leads back to the calendar is left out."""
    for key, row in calendars.items():
        base = calendars.get(base_of.get(key, ""))
        if base is not None and all(row is not other for other in base.chain):
            row.base = base


def working_days(
    minutes: float, calendar: SourceCalendar | None, minutes_per_day: float
) -> tuple[float, bool]:
    """Working time as days of a five-day week, and whether the calendar has another week.

    A planner enters days of ``minutes_per_day``. The dates of the file follow the calendar: ten
    such days take a week in round-the-clock work. A calendar with five days of about the same
    length leaves the number as the planner entered it.
    """
    if calendar is None or minutes_per_day <= 0:
        return minutes / minutes_per_day, False
    week = calendar.usual
    total, open_days = sum(week), sum(1 for value in week if value > 0)
    if total <= 0 or (open_days == 5 and abs(total / 5 - minutes_per_day) < 0.25 * minutes_per_day):
        return minutes / minutes_per_day, False
    return minutes * 5 / total, True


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


def by_day(first: date, last: date, every: int) -> list[date]:
    """Every ``every``-th day from ``first`` on."""
    out = []
    for index, day in enumerate(dates(first, min(last, _TO))):
        if index % every == 0 and day >= _FROM:
            out.append(day)
    return out


def by_week(first: date, last: date, every: int, weekdays: frozenset[int]) -> list[date]:
    """The weekdays named (Monday is 0) of every ``every``-th week from that of ``first`` on."""
    monday = first - timedelta(days=first.weekday())
    return [
        day
        for day in dates(max(first, _FROM), min(last, _TO))
        if day.weekday() in weekdays and (day - monday).days // 7 % every == 0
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

    It is the ``day`` of the month or, with ``weekdays``, the one at ``position`` among them.
    """
    out = []
    begin = first.year * 12 + first.month - 1
    for index in range(max(begin, _FROM.year * 12), min(last, _TO).year * 12 + 12):
        year, number = index // 12, index % 12 + 1
        if (number != month) if month is not None else ((index - begin) % every != 0):
            continue
        found = _dated(year, number, day) if weekdays is None else _nth(year, number, position, weekdays)
        if first <= found <= last:
            out.append(found)
    return out
