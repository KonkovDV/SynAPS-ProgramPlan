"""When merged plans can work: the calendar of the program and the closures of its resources.

A program counts the working days of one calendar, the Russian production calendar, and its work is
not interrupted. The calendars of the files are compared with it, never copied:

* a day every plan closes by an exception is a day off of the program, one they all open is a
  working day of it;
* the days a resource is closed on beyond that, and the days it has fewer units, become its
  ``CapacityException`` rows: leave, repair, a smaller crew;
* what a program cannot hold is named in the report with what it does instead: another week, a day
  off of one plan only, work the source plan runs through a closure of its resource.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from datetime import date

from synaps_programplan.calendar import WorkCalendar
from synaps_programplan.io.calendars import ONE_DAY, USUAL_WEEK, SourceCalendar, Spell, dates
from synaps_programplan.io.imported import ImportedProject, ImportReport
from synaps_programplan.model import (
    FTE_UNITS,
    Calendar,
    CapacityException,
    ExceptionReason,
    Resource,
    Task,
    TaskStatus,
)
from synaps_programplan.wording import plural

Run = tuple[date, date, ExceptionReason]
Works = Callable[[date], bool]

_WEEKDAYS = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
_REASONS = (
    (ExceptionReason.VACATION, r"отпуск|vacation|\bleave\b"),
    (
        ExceptionReason.MAINTENANCE,
        r"ремонт|обслуживан|профилакт|поверк|калибровк|аттестац|\bто\b|maintenance|repair|calibration",
    ),
    (ExceptionReason.BOOKED_EXTERNAL, r"\bзанят|\bбронь|аренд|booked|reserved"),
)
_SAID = {
    ExceptionReason.VACATION: "отпуск",
    ExceptionReason.MAINTENANCE: "ремонт или обслуживание",
    ExceptionReason.BOOKED_EXTERNAL: "внешняя бронь",
}


def closure_reason(name: str) -> ExceptionReason:
    """The kind of a closure by the name of the exception. The name itself is not kept: it can say
    more about a person than a plan may hold."""
    text = name.casefold()
    return next((reason for reason, words in _REASONS if re.search(words, text)), ExceptionReason.OTHER)


def program_calendar(
    projects: list[ImportedProject], first: date, last: date, report: ImportReport, *, calendar_id: str
) -> Calendar:
    """The production calendar with the days off and the working days that every plan agrees on."""
    calendar = Calendar(id=calendar_id)
    usual = WorkCalendar.from_model(calendar)
    stated = {p.code: p.calendar.days(first, last) if p.calendar else {} for p in projects}
    alone: dict[str, list[date]] = defaultdict(list)
    for day in sorted({day for days in stated.values() for day in days}):
        normal = usual.is_workday(day)
        apart = [p.code for p in projects if _works(p.calendar, stated[p.code], day, normal) is not normal]
        named = [code for code in apart if day in stated[code]]
        if named and len(apart) == len(projects):
            (calendar.extra_holidays if normal else calendar.extra_workdays).append(day)
        else:
            for code in named:
                alone[code].append(day)
    for days, text, works in (
        (calendar.extra_holidays, "нерабочими", usual.is_workday),
        (calendar.extra_workdays, "рабочими", _always),
    ):
        if days:
            report.note(
                f"календарь программы: {text} стали дни, которые такими сделали все планы: "
                f"{_said_days(days, works)}",
                code="CALENDAR_DAYS_ADDED",
                object_id="program",
            )
    whole = WorkCalendar.from_model(calendar)
    for project in projects:
        if project.calendar is not None:
            _compare(project, project.calendar, stated[project.code], alone[project.code], whole, report)
    return calendar


def _works(calendar: SourceCalendar | None, stated: dict[date, Spell], day: date, normal: bool) -> bool:
    if calendar is None:
        return normal
    return (stated[day].minutes if day in stated else calendar.usual[day.weekday()]) > 0


def _compare(
    project: ImportedProject,
    calendar: SourceCalendar,
    stated: dict[date, Spell],
    alone: list[date],
    whole: WorkCalendar,
    report: ImportReport,
) -> None:
    """Name what the calendar of one plan has and the program does not."""
    closed = [day for day in alone if whole.is_workday(day)]
    opened = [day for day in alone if not whole.is_workday(day)]
    for days, text, works in (
        (
            closed,
            "нерабочие дни этого плана, в других планах рабочие; закрыты только его ресурсы",
            whole.is_workday,
        ),
        (opened, "рабочие дни этого плана, в программе нерабочие", _always),
    ):
        if days:
            report.note(
                f"{project.code}: {_said_days(days, works)} — {text}",
                code="CALENDAR_DIFFERS",
                object_id=project.code,
                action="approximated",
            )
    if _open(calendar.usual) != _open(USUAL_WEEK):
        report.note(
            f"{project.code}: рабочая неделя плана — {_said_week(calendar)}, программы — "
            f"{_said_open(_open(USUAL_WEEK))}",
            code="CALENDAR_WEEK",
            object_id=project.code,
            action="approximated",
        )
    if project.start is None or project.finish is None:
        return
    holidays = [
        day
        for day in dates(project.start, project.finish)
        if day.weekday() < 5
        and not whole.is_workday(day)
        and day not in stated
        and calendar.usual[day.weekday()] > 0
    ]
    if holidays:
        count = len(holidays)
        report.note(
            f"{project.code}: в календаре плана рабочими остались {count} "
            f"{plural(count, 'праздничный день', 'праздничных дня', 'праздничных дней')} производственного "
            f"календаря (первый — {holidays[0]:%d.%m.%Y}); в программе они нерабочие",
            code="CALENDAR_HOLIDAYS",
            object_id=project.code,
        )


def closures(
    projects: list[ImportedProject],
    remap: dict[str, str],
    resources: dict[str, Resource],
    tasks: list[Task],
    calendar: Calendar,
    first: date,
    last: date,
    report: ImportReport,
) -> list[CapacityException]:
    """When each merged resource has fewer units than its capacity, by the files that list it.

    ``remap`` leads from the resource of a file to the merged one. A day off in one file holds for
    the resource everywhere: it is one person or one stand.
    """
    whole = WorkCalendar.from_model(calendar)
    closed: dict[str, dict[date, ExceptionReason]] = defaultdict(dict)
    # Resource -> plan -> the working days of the program its calendar closes there.
    told: dict[str, dict[str, set[date]]] = defaultdict(dict)
    rows: dict[str, set[tuple[date, date, int]]] = defaultdict(set)
    for project in projects:
        for resource in project.resources:
            key = remap[resource.id]
            own = project.resource_calendars.get(resource.id)
            _compare_week(resource, own, project.calendar, report)
            days = (own or project.calendar or SourceCalendar("")).days(first, last)
            told[key][project.code] = {
                day for day, spell in days.items() if not spell.minutes and whole.is_workday(day)
            }
            for day, spell in days.items():
                if not spell.minutes:
                    reason = closure_reason(spell.name)
                    if closed[key].get(day, ExceptionReason.OTHER) is ExceptionReason.OTHER:
                        closed[key][day] = reason
            extra = [day for day, spell in days.items() if spell.minutes and not whole.is_workday(day)]
            if own is not None and extra:
                report.note(
                    f"{resource.name}: рабочие дни ресурса {_said_days(extra, _always)} в программе "
                    "нерабочие: план их не использует",
                    code="RESOURCE_EXTRA_DAYS",
                    object_id=resource.name,
                    action="approximated",
                )
            for units in project.fewer_units.get(resource.id, []):
                start, end = max(first, units.first), min(last, units.last)
                if start <= end:
                    rows[key].add((start, end, units.units))
    out: list[CapacityException] = []
    for key, resource in resources.items():
        shut = [
            CapacityException(resource_id=key, start=start, end=end, reason=why)
            for start, end, why in _runs(closed[key], whole.is_workday)
            if any(map(whole.is_workday, dates(start, end)))
        ]
        fewer = [
            CapacityException(resource_id=key, start=start, end=end, units_available=left)
            for start, end, left in sorted(rows[key])
            if any(map(whole.is_workday, dates(start, end)))
        ]
        _name_closures(resource, shut, fewer, told[key], report)
        _name_split_work(resource, [*shut, *fewer], tasks, whole, report)
        out += [*shut, *fewer]
    return out


def _always(day: date) -> bool:
    return True


def _runs(days: dict[date, ExceptionReason], works: Works) -> list[Run]:
    """The days as ranges of one reason. A gap in which nobody ``works`` does not break a range."""
    out: list[Run] = []
    for day in sorted(days):
        if (
            out
            and out[-1][2] is days[day]
            and not any(map(works, dates(out[-1][1] + ONE_DAY, day - ONE_DAY)))
        ):
            out[-1] = (out[-1][0], day, days[day])
        else:
            out.append((day, day, days[day]))
    return out


def _name_closures(
    resource: Resource,
    shut: list[CapacityException],
    fewer: list[CapacityException],
    told: dict[str, set[date]],
    report: ImportReport,
) -> None:
    if shut:
        said = [
            _said_range(row.start, row.end) + (f" ({_SAID[row.reason]})" if row.reason in _SAID else "")
            for row in shut
        ]
        apart = sorted(code for code, days in told.items() if days != set().union(*told.values()))
        report.note(
            f"{resource.name}: закрыт {_said_list(said)}"
            + (f"; в {', '.join(apart)} эти дни указаны не все" if apart else ""),
            code="RESOURCE_CLOSED",
            object_id=resource.name,
        )
    if fewer:
        said = [f"{_said_range(row.start, row.end)} — {_said_units(row.units_available)}" for row in fewer]
        report.note(
            f"{resource.name}: мощность меняется по датам. Взята наибольшая, "
            f"{_said_units(resource.capacity_units)}; меньше её: {_said_list(said)}",
            code="CAPACITY_BY_DATE",
            object_id=resource.name,
        )


def _name_split_work(
    resource: Resource,
    rows: list[CapacityException],
    tasks: list[Task],
    whole: WorkCalendar,
    report: ImportReport,
) -> None:
    """Work the source plan runs through a closure: MS Project stretches it, a program does not."""
    through = []
    for task in tasks:
        units = sum(demand.units for demand in task.demands if demand.resource_id == resource.id)
        start, finish = task.planned_start, task.planned_finish
        if not units or start is None or finish is None or task.status is TaskStatus.DONE:
            continue
        if any(
            row.units_available < units
            and any(map(whole.is_workday, dates(max(start, row.start), min(finish, row.end))))
            for row in rows
        ):
            through.append(task.id)
    if through:
        report.note(
            f"{resource.name}: в исходных планах через дни, когда ресурс недоступен, идут работы "
            f"{_said_list(through)}. В программе работа не прерывается: она встанет до этих дней или после",
            code="WORK_THROUGH_CLOSURE",
            object_id=resource.name,
            action="approximated",
        )


def _compare_week(
    resource: Resource, own: SourceCalendar | None, plan: SourceCalendar | None, report: ImportReport
) -> None:
    """Name a resource whose week is not the week of its plan."""
    if own is None:
        return
    week, usual = own.usual, plan.usual if plan is not None else USUAL_WEEK
    same_hours = abs(sum(week) - sum(usual)) <= 0.1 * sum(usual)
    if _open(week) == _open(usual) and same_hours:
        return
    report.note(
        f"{resource.name}: рабочая неделя ресурса — {_said_week(own)}; в программе он доступен все рабочие "
        "дни недели целиком",
        code="RESOURCE_WEEK",
        object_id=resource.name,
        action="approximated",
    )


# ---------- wording ----------


def _open(week: Iterable[float]) -> tuple[int, ...]:
    return tuple(k for k, minutes in enumerate(week) if minutes > 0)


def _said_open(days: tuple[int, ...]) -> str:
    if not days:
        return "без рабочих дней"
    if len(days) > 2 and days == tuple(range(days[0], days[-1] + 1)):
        return f"{_WEEKDAYS[days[0]]}–{_WEEKDAYS[days[-1]]}"
    return ", ".join(_WEEKDAYS[k] for k in days)


def _said_week(calendar: SourceCalendar) -> str:
    hours = f"{sum(calendar.usual) / 60:g}".replace(".", ",")
    return f"{_said_open(_open(calendar.usual))}, {hours} ч"


def _said_range(start: date, end: date) -> str:
    if start == end:
        return f"{start:%d.%m.%Y}"
    return f"{start:%d.%m.%Y}–{end:%d.%m.%Y}"


def _said_days(days: list[date], works: Works) -> str:
    runs = _runs(dict.fromkeys(days, ExceptionReason.OTHER), works)
    return _said_list([_said_range(start, end) for start, end, _ in runs])


def _said_units(units: int) -> str:
    return f"{units / FTE_UNITS:g}".replace(".", ",")


def _said_list(items: list[str], most: int = 5) -> str:
    more = f" и ещё {len(items) - most}" if len(items) > most else ""
    return ", ".join(items[:most]) + more
