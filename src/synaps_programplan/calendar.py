"""Working-day calendars and the virtual working-day axis.

The axis is the key compilation trick: SynAPS works in integer minutes, and
SynAPS-ProgramPlan maps ONE kernel minute to ONE working day of the program calendar.
Closed days vanish from the axis, so a multi-day task never "straddles" a
weekend and CP-SAT domains stay small (5 years ~ 1 250 values).

Russian production calendar
---------------------------
Statutory holidays: Labour Code art. 112. Weekend transfers are fixed per year
by Government decree; years with a published decree are encoded exactly:

* 2025 - decree No 1335 of 04.10.2024 (247 working days)
* 2026 - decree No 1466 of 24.09.2025 (247 working days)
* 2027 - decree No 1187 of 17.09.2026 (247 working days)

Other years use the art. 112 part 2 rule only (a weekend that coincides with a
holiday outside 1-8 January moves to the next working day) and are reported as
``provisional`` until a decree is added.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from datetime import date, timedelta
from functools import lru_cache

from synaps_programplan.model import Calendar, CalendarBase

_STATUTORY = [(1, d) for d in range(1, 9)] + [(2, 23), (3, 8), (5, 1), (5, 9), (6, 12), (11, 4)]

# Year -> (extra days off on weekdays, working weekend days), as decreed.
_DECREED: dict[int, tuple[frozenset[date], frozenset[date]]] = {
    2025: (
        frozenset(
            date(2025, m, d)
            for m, d in [
                (1, 1),
                (1, 2),
                (1, 3),
                (1, 6),
                (1, 7),
                (1, 8),
                (5, 1),
                (5, 2),
                (5, 8),
                (5, 9),
                (6, 12),
                (6, 13),
                (11, 3),
                (11, 4),
                (12, 31),
            ]
        ),
        frozenset({date(2025, 11, 1)}),
    ),
    2026: (
        frozenset(
            date(2026, m, d)
            for m, d in [
                (1, 1),
                (1, 2),
                (1, 5),
                (1, 6),
                (1, 7),
                (1, 8),
                (1, 9),
                (2, 23),
                (3, 9),
                (5, 1),
                (5, 11),
                (6, 12),
                (11, 4),
                (12, 31),
            ]
        ),
        frozenset(),
    ),
    2027: (
        frozenset(
            date(2027, m, d)
            for m, d in [
                (1, 1),
                (1, 4),
                (1, 5),
                (1, 6),
                (1, 7),
                (1, 8),
                (2, 22),
                (2, 23),
                (3, 8),
                (5, 3),
                (5, 10),
                (6, 14),
                (11, 4),
                (11, 5),
                (12, 31),
            ]
        ),
        frozenset({date(2027, 2, 20)}),
    ),
}


def decreed_years() -> list[int]:
    return sorted(_DECREED)


@lru_cache(maxsize=64)
def _ru_year(year: int) -> tuple[frozenset[date], frozenset[date]]:
    """(days off on weekdays, working weekend days) for one year."""
    if year in _DECREED:
        return _DECREED[year]
    off: set[date] = set()
    holidays = sorted(date(year, m, d) for m, d in _STATUTORY)
    holiday_set = set(holidays)
    for day in holidays:
        if day.weekday() < 5:
            off.add(day)
    for day in holidays:
        if day.weekday() >= 5 and not (day.month == 1 and day.day <= 8):
            moved = day + timedelta(days=1)
            while moved.weekday() >= 5 or moved in holiday_set or moved in off:
                moved += timedelta(days=1)
            off.add(moved)
    return frozenset(off), frozenset()


def is_provisional(year: int) -> bool:
    return year not in _DECREED


@dataclass(frozen=True)
class WorkCalendar:
    """Day-level working calendar (``is_workday``) built from a ``Calendar`` row."""

    base: CalendarBase
    extra_holidays: frozenset[date] = field(default_factory=frozenset)
    extra_workdays: frozenset[date] = field(default_factory=frozenset)

    @classmethod
    def from_model(cls, calendar: Calendar) -> WorkCalendar:
        return cls(
            base=calendar.base,
            extra_holidays=frozenset(calendar.extra_holidays),
            extra_workdays=frozenset(calendar.extra_workdays),
        )

    def is_workday(self, day: date) -> bool:
        if day in self.extra_holidays:
            return False
        if day in self.extra_workdays:
            return True
        if self.base is CalendarBase.SEVEN_DAY:
            return True
        weekday = day.weekday() < 5
        if self.base is CalendarBase.FIVE_DAY:
            return weekday
        off, working_weekends = _ru_year(day.year)
        if day in working_weekends:
            return True
        return weekday and day not in off

    def workdays(self, start: date, end: date) -> list[date]:
        """Working days in the inclusive range ``[start, end]``."""
        out: list[date] = []
        day = start
        while day <= end:
            if self.is_workday(day):
                out.append(day)
            day += timedelta(days=1)
        return out

    def count_workdays(self, start: date, end: date) -> int:
        return len(self.workdays(start, end))


@dataclass(frozen=True)
class WorkdayAxis:
    """Ordered working days; index ``k`` is the k-th working day of the plan.

    A task with start index ``k`` and duration ``d`` occupies days ``k..k+d-1``
    and ENDS at boundary ``k+d``. Boundary ``t`` closes working day ``t-1``.
    """

    days: tuple[date, ...]

    @classmethod
    def build(cls, calendar: WorkCalendar, start: date, end: date) -> WorkdayAxis:
        days = tuple(calendar.workdays(start, end))
        if not days:
            raise ValueError(f"no working days between {start} and {end}")
        return cls(days=days)

    def __len__(self) -> int:
        return len(self.days)

    def index_on_or_after(self, day: date) -> int:
        """First working-day index whose date is >= ``day`` (len when past the end)."""
        return bisect_left(self.days, day)

    def boundary_after(self, day: date) -> int:
        """Boundary closing the last working day <= ``day`` (0 when before the axis)."""
        return bisect_right(self.days, day)

    def start_date(self, index: int) -> date:
        return self.days[min(max(index, 0), len(self.days) - 1)]

    def finish_date(self, start_index: int, end_boundary: int) -> date:
        """Finish date: the last occupied day; a milestone reports the day it closes.

        One that opens its day has the ``start_date`` of its boundary.
        """
        if end_boundary > start_index:
            return self.days[end_boundary - 1]
        if end_boundary <= 0:
            return self.days[0]
        return self.days[min(end_boundary, len(self.days)) - 1]

    def event_date(self, boundary: int) -> date:
        return self.finish_date(boundary, boundary)


_ORIGIN = date(2000, 1, 3)


@lru_cache(maxsize=4096)
def _workdays_of(calendar: WorkCalendar, year: int) -> tuple[date, ...]:
    """The working days of a year. Kept: every check of a plan counts days by a counter of its own."""
    return tuple(calendar.workdays(max(date(year, 1, 1), _ORIGIN), date(year, 12, 31)))


@dataclass
class DayCounter:
    """Working-day ordinals on an arbitrary date range (used by the checker)."""

    calendar: WorkCalendar
    # Working days from the origin to the start of each year, from the year of the origin on.
    _before: list[int] = field(default_factory=lambda: [0])

    def _year(self, year: int) -> tuple[int, tuple[date, ...]]:
        """How many working days are before the year, and the days of it."""
        while len(self._before) <= year - _ORIGIN.year:
            last = _workdays_of(self.calendar, _ORIGIN.year + len(self._before) - 1)
            self._before.append(self._before[-1] + len(last))
        return self._before[year - _ORIGIN.year], _workdays_of(self.calendar, year)

    def _on(self, day: date) -> tuple[int, tuple[date, ...]]:
        if day < _ORIGIN:
            raise ValueError(f"dates before {_ORIGIN} are not supported")
        return self._year(day.year)

    def ordinal_on_or_after(self, day: date) -> int:
        before, days = self._on(day)
        return before + bisect_left(days, day)

    def boundary_after(self, day: date) -> int:
        before, days = self._on(day)
        return before + bisect_right(days, day)

    def date_of(self, ordinal: int) -> date:
        while self._before[-1] <= ordinal:
            self._year(_ORIGIN.year + len(self._before))
        before, days = self._year(_ORIGIN.year + bisect_right(self._before, ordinal) - 1)
        return days[ordinal - before]

    def is_workday(self, day: date) -> bool:
        return self.calendar.is_workday(day)

    @property
    def origin(self) -> date:
        """First date the counter can number."""
        return _ORIGIN


def reference_anchor(counter: DayCounter, start: date, finish: date, closes_day: bool) -> int:
    """Working-day ordinal a pin, a freeze or a shift limit holds a task to.

    Work and a milestone that opens its day are held at the first working day on
    or after the approved start; a milestone that ``closes_day`` at the boundary
    closing the last working day on or before its approved date. The compiler and
    the checker both read approved dates through this, so a date on a weekend or a
    holiday means the same day to both. Dates before the counter origin count from
    the origin.
    """
    if closes_day:
        return counter.boundary_after(max(finish, counter.origin))
    return counter.ordinal_on_or_after(max(start, counter.origin))


def started_work_left(
    counter: DayCounter, base: int, actual_start: date, duration_wd: int, remaining_wd: int | None
) -> int:
    """Working days started work still takes from the status date (ordinal ``base``).

    ``remaining_wd`` when the data gives it, otherwise the duration less the
    working days elapsed since the actual start. Work that is not finished
    takes at least the status day: its forecast finish cannot precede the
    status date, so a task overdue against its duration ends on that day.
    """
    if remaining_wd is not None:
        left = remaining_wd
    else:
        elapsed = max(0, base - counter.ordinal_on_or_after(max(actual_start, counter.origin)))
        left = duration_wd - elapsed
    return max(1, left)
