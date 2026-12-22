"""Plans of MS Project as XML, built from short rows."""

from __future__ import annotations

from xml.sax.saxutils import escape

Shifts = tuple[tuple[str, str], ...]
DAY: Shifts = (("09:00", "13:00"), ("14:00", "18:00"))
_LINKS = {"FF": 0, "FS": 1, "SF": 2, "SS": 3}


def tags(**values: object) -> str:
    return "".join(f"<{name}>{escape(str(value))}</{name}>" for name, value in values.items())


def _hours(shifts: Shifts) -> str:
    rows = [f"<WorkingTime>{tags(FromTime=f'{a}:00', ToTime=f'{b}:00')}</WorkingTime>" for a, b in shifts]
    return f"<WorkingTimes>{''.join(rows)}</WorkingTimes>" if rows else ""


def _period(first: str, last: str) -> str:
    return f"<TimePeriod>{tags(FromDate=f'{first}T00:00:00', ToDate=f'{last}T23:59:00')}</TimePeriod>"


def weekday(kind: int, shifts: Shifts = ()) -> str:
    """A day of the week, 1 is Sunday."""
    return f"<WeekDay>{tags(DayType=kind, DayWorking=int(bool(shifts)))}{_hours(shifts)}</WeekDay>"


def week(days: int, shifts: Shifts = DAY) -> str:
    """The week with ``days`` working days from Monday on."""
    return "".join(weekday(kind, shifts if (kind + 5) % 7 < days else ()) for kind in range(1, 8))


def exception(first: str, last: str, name: str = "", shifts: Shifts = (), **more: object) -> str:
    kind = {"Occurrences": 1, "Name": name, "Type": 1} | more
    working = tags(DayWorking=int(bool(shifts))) + _hours(shifts)
    return f"<Exception>{_period(first, last)}{tags(**kind)}{working}</Exception>"


def calendar(uid: int, name: str, days: str = "", *exceptions: str, base: int = -1) -> str:
    kept = f"<Exceptions>{''.join(exceptions)}</Exceptions>" if exceptions else ""
    head = tags(UID=uid, Name=name, IsBaseCalendar=int(base < 0), BaseCalendarUID=base)
    return f"<Calendar>{head}<WeekDays>{days}</WeekDays>{kept}</Calendar>"


def link(uid: int, kind: str = "FS", lag: int = 0, unit: int = 7, **more: object) -> str:
    """``lag`` is in tenths of a minute, 4800 a day, or in percent when the ``unit`` is one."""
    head = tags(PredecessorUID=uid, Type=_LINKS[kind], CrossProject=int(bool(more)), **more)
    return f"<PredecessorLink>{head}{tags(LinkLag=lag, LagFormat=unit)}</PredecessorLink>"


def _at(when: str, hour: str) -> str:
    return f"{when if 'T' in when else f'{when}T{hour}'}:00"


def task(uid: int, level: int, first: str, last: str, hours: int, *links: str, **more: object) -> str:
    """A task of ``hours`` named by its uid; ``more`` are other fields, ``Baseline`` a pair of dates.

    It begins at 09:00 and ends at 18:00 where ``first`` and ``last`` have no time of the day.
    """
    based = more.pop("Baseline", None)
    fields = {"Name": f"Работа {uid}", "Milestone": int(not hours), "DurationFormat": 7} | more
    dates = tags(Start=_at(first, "09:00"), Finish=_at(last, "18:00"), Duration=f"PT{hours}H0M0S")
    if isinstance(based, tuple):
        row = tags(Number=0, Start=_at(based[0], "09:00"), Finish=_at(based[1], "18:00"))
        links = (*links, f"<Baseline>{row}</Baseline>")
    return f"<Task>{tags(UID=uid, ID=uid, OutlineLevel=level, **fields)}{dates}{''.join(links)}</Task>"


def resource(uid: int, name: str, units: float = 1, own: int = -1, *periods: str, kind: int = 1) -> str:
    """``own`` is the calendar of the resource, ``kind`` 0 is a material."""
    kept = f"<AvailabilityPeriods>{''.join(periods)}</AvailabilityPeriods>" if periods else ""
    head = tags(UID=uid, ID=uid, Name=name, Type=kind, MaxUnits=units, CalendarUID=own)
    return f"<Resource>{head}{kept}</Resource>"


def availability(first: str, last: str, units: float) -> str:
    dates = tags(AvailableFrom=f"{first}T00:00:00", AvailableTo=f"{last}T23:59:00", AvailableUnits=units)
    return f"<AvailabilityPeriod>{dates}</AvailabilityPeriod>"


def assignment(to: int, who: int, units: float = 1, hours: int | None = None) -> str:
    work = {} if hours is None else {"Work": f"PT{hours}H0M0S"}
    head = tags(UID=to * 1000 + who, TaskUID=to, ResourceUID=who, Units=units, **work)
    return f"<Assignment>{head}</Assignment>"


def plan(
    tasks: list[str],
    resources: list[str] | None = None,
    assignments: list[str] | None = None,
    calendars: list[str] | None = None,
    **more: object,
) -> str:
    head = {
        "Title": "ОКР «Изделие»",
        "StartDate": "2026-10-05T09:00:00",
        "FinishDate": "2027-03-31T18:00:00",
        "CalendarUID": 1,
        "MinutesPerDay": 480,
        "MinutesPerWeek": 2400,
        "DaysPerMonth": 20,
    } | more
    rows = {
        "Calendars": calendars if calendars is not None else [calendar(1, "Стандартный", week(5))],
        "Tasks": tasks,
        "Resources": resources or [],
        "Assignments": assignments or [],
    }
    body = "".join(f"<{name}>{''.join(items)}</{name}>" for name, items in rows.items())
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<Project xmlns="http://schemas.microsoft.com/project">{tags(**head)}{body}</Project>'
    )
