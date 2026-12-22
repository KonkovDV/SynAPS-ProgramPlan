"""When merged plans can work: the calendar of the program and the closures of its resources.

A program counts the working days of one calendar, the Russian production calendar, and its work is
not interrupted. The calendars of the files are compared with it, never copied:

* a day every plan closes by an exception is a day off of the program, one they all open is a
  working day of it;
* the days a resource is closed on beyond that, and the days it has fewer units, become its
  ``CapacityException`` rows: leave, repair, a smaller crew;
* what a program cannot hold is named in the report with what it does instead: another week, a day
  off of one plan only, work the source plan runs through a closure of its resource.

Two of those would spoil the plan or leave none at all, so the closures give way there. Work under way
cannot wait for its person to come back: its rest is longer by the days it stands still. And work does
not wait for long because of a short closure: one day off in the middle of a task of three months is
left out of the program.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from datetime import date
from typing import TypeVar

from synaps_programplan.calendar import DayCounter, WorkCalendar, WorkdayAxis, started_work_left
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
from synaps_programplan.wording import listed, plural, said_range

T = TypeVar("T")
Works = Callable[[date], bool]
# Working days of the program from the status date on: the first and the one after the last.
Days = tuple[int, int]

# Closures give way when work would wait for more than so many times their length because of them.
_FAR = 10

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
        _compare_tasks(project, stated[project.code], whole, first, last, report)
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
    if len(_open(calendar.usual)) == 5 and _open(calendar.usual) != _open(USUAL_WEEK):
        report.note(
            f"{project.code}: рабочая неделя плана — {calendar.said}, программы — пн–пт",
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


def _compare_tasks(
    project: ImportedProject,
    stated: dict[date, Spell],
    whole: WorkCalendar,
    first: date,
    last: date,
    report: ImportReport,
) -> None:
    """Name the days off that a calendar has for single tasks only: a program closes resources."""
    done = {task.id for task in project.tasks if task.status is TaskStatus.DONE}
    followed: dict[int, tuple[SourceCalendar, list[str]]] = {}
    for task_id, calendar in project.task_calendars.items():
        if task_id not in done:
            followed.setdefault(id(calendar), (calendar, []))[1].append(task_id)
    for calendar, ids in followed.values():
        closed = [
            day
            for day, spell in calendar.days(first, last).items()
            if not spell.minutes and whole.is_workday(day) and not (day in stated and not stated[day].minutes)
        ]
        if closed:
            report.note(
                f"{project.code}: календарь «{calendar.name}» работ {listed(ids)} закрывает ещё "
                f"{_said_days(closed, whole.is_workday)}. В программе закрываются ресурсы: чтобы сохранить "
                "эти дни, назначьте на работы ресурс с таким календарём",
                code="TASK_CALENDAR",
                object_id=project.code,
                action="approximated",
            )


def name_paused(
    projects: list[ImportedProject], calendar: Calendar, status: date, last: date, report: ImportReport
) -> None:
    """Name the work under way that the source plan goes on with later than on the status date."""
    axis = WorkdayAxis.build(WorkCalendar.from_model(calendar), status, last)
    for project in projects:
        paused = [
            f"{task_id} — до {day:%d.%m.%Y}"
            for task_id, day in project.resumes.items()
            if axis.index_on_or_after(day) > 1
        ]
        if paused:
            report.note(
                f"{project.code}: в исходном плане начатые работы приостановлены: {listed(paused)}. "
                "В программе их остаток идёт с даты статуса без перерыва",
                code="WORK_PAUSED",
                object_id=project.code,
                action="approximated",
            )


def closures(
    projects: list[ImportedProject],
    remap: dict[str, str],
    resources: dict[str, Resource],
    tasks: list[Task],
    calendar: Calendar,
    first: date,
    status: date,
    last: date,
    report: ImportReport,
) -> tuple[list[CapacityException], list[Task]]:
    """When each merged resource has fewer units than its capacity, by the files that list it.

    ``remap`` leads from the resource of a file to the merged one. A day off in one file holds for
    the resource everywhere: it is one person or one stand. The tasks come back with the rest of the
    work under way made longer where it stands still.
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
    shut = {
        key: [
            CapacityException(resource_id=key, start=start, end=end, reason=why)
            for start, end, why in _runs(closed[key], whole.is_workday)
            if any(map(whole.is_workday, dates(start, end)))
        ]
        for key in resources
    }
    fewer = {
        key: [
            CapacityException(resource_id=key, start=start, end=end, units_available=left)
            for start, end, left in sorted(rows[key])
            if any(map(whole.is_workday, dates(start, end)))
        ]
        for key in resources
    }
    axis = WorkdayAxis.build(whole, status, last)
    _leave_out_short(shut, fewer, projects, resources, tasks, axis, report)
    for key, resource in resources.items():
        _name_closures(resource, shut[key], fewer[key], told[key], report)
        _name_split_work(resource, [*shut[key], *fewer[key]], tasks, whole, report)
    kept = {key: [*shut[key], *fewer[key]] for key in resources}
    tasks = _carry_on(kept, resources, tasks, axis, whole, report)
    return [row for own in kept.values() for row in own], tasks


def _on(axis: WorkdayAxis, row: CapacityException) -> Days:
    return axis.index_on_or_after(row.start), axis.boundary_after(row.end)


def _blocking(task: Task, rows: dict[str, list[CapacityException]]) -> list[CapacityException]:
    """The rows that leave a task without the units it takes."""
    return [
        row
        for demand in task.demands
        if demand.resource_id is not None
        for row in rows.get(demand.resource_id, [])
        if row.units_available < demand.units
    ]


def _leave_out_short(
    shut: dict[str, list[CapacityException]],
    fewer: dict[str, list[CapacityException]],
    projects: list[ImportedProject],
    resources: dict[str, Resource],
    tasks: list[Task],
    axis: WorkdayAxis,
    report: ImportReport,
) -> None:
    """Drop the short closures that would hold work up out of all proportion.

    Work is not interrupted, so one day off in the middle of a task of three months would put the
    task off until that day is over, and a free Friday every week would put it off for good. The
    source plan runs the task through those days. So the shortest closures of its resources go, all
    up to one length, when the task then waits less by more than ``_FAR`` times that length, or when
    only then it has a place by a date that the source plan keeps.
    """

    def lasts(row: CapacityException) -> int:
        """Its working days, or more than any limit when the resource does not come back after it."""
        first, end = _on(axis, row)
        return end - first if row.end < axis.days[-1] else len(axis)

    rows = {key: [*shut[key], *fewer[key]] for key in resources}
    due = {project.code: project.deadline for project in projects}
    held = {rule.task_id for project in projects for rule in project.rules if rule.kind in ("MSO", "SNLT")}
    limits: dict[str, int] = {}
    put_off: dict[str, list[str]] = defaultdict(list)
    for task in tasks:
        if task.status is not TaskStatus.PLANNED or not task.duration_wd:
            continue
        blocking = _blocking(task, rows)
        starts = _starts(task, due.get(task.project_id), axis, start_is_held=task.id in held)
        limit, wait = 0, _wait(task.duration_wd, blocking, starts, axis)
        for length in sorted({lasts(row) for row in blocking} - {len(axis)}):
            longer = [row for row in blocking if lasts(row) > length]
            less = _wait(task.duration_wd, longer, starts, axis)
            if wait - less > _FAR * length:
                limit, wait = length, less
        for key in sorted({row.resource_id for row in blocking if lasts(row) <= limit}):
            limits[key] = max(limit, limits.get(key, 0))
            put_off[key].append(task.id)
    for key, limit in limits.items():
        gone = [row for row in rows[key] if lasts(row) <= limit]
        shut[key] = [row for row in shut[key] if row not in gone]
        fewer[key] = [row for row in fewer[key] if row not in gone]
        name = resources[key].name
        report.note(
            f"{name}: не перенесены перерывы до {limit} раб. дн.: "
            f"{listed([said_range(row.start, row.end) for row in gone])}. Прервать работу программа не "
            f"может, и ждать из-за них пришлось бы намного дольше, чем они длятся: {listed(put_off[key])}",
            code="CLOSURE_SKIPPED",
            object_id=name,
            action="skipped",
        )


def _starts(task: Task, due: date | None, axis: WorkdayAxis, *, start_is_held: bool) -> Days:
    """The first and the last day the task can start on, from where the source plan has it.

    It ends in time for the horizon and for the hard dates that the source plan keeps. A date that
    plan itself misses is a finding for the solver, not a reason to work through a leave.
    """
    if task.pinned:
        pin = axis.index_on_or_after(task.baseline_start or task.planned_start or axis.days[0])
        return pin, pin
    first = max(
        axis.index_on_or_after(day) for day in (task.planned_start, task.earliest_start, axis.days[0]) if day
    )
    finish = task.planned_finish
    kept = [day for day in (task.deadline, task.latest_finish, due) if day and finish and finish <= day]
    if start_is_held and task.latest_finish:  # it bounds the start, whatever the source plan ends with
        kept.append(task.latest_finish)
    return first, min([len(axis), *map(axis.boundary_after, kept)]) - task.duration_wd


def _wait(length: int, rows: list[CapacityException], starts: Days, axis: WorkdayAxis) -> float:
    """Days from the first possible start to a place of this length between the rows."""
    at = starts[0]
    for first, end in sorted(_on(axis, row) for row in rows):
        if first >= at + length:
            break
        at = max(at, end)
    return at - starts[0] if at <= starts[1] else math.inf


def _carry_on(
    rows: dict[str, list[CapacityException]],
    resources: dict[str, Resource],
    tasks: list[Task],
    axis: WorkdayAxis,
    whole: WorkCalendar,
    report: ImportReport,
) -> list[Task]:
    """Let work under way run on over the closures of its resources, as the source plan does.

    Its start is a fact and it is not interrupted, so with a closure in the way no plan would be
    possible. The rest of it takes longer by the days it stands still. On those days the resource
    has just the units this work takes, so nothing else gets it.
    """
    counter = DayCounter(whole)
    base = counter.ordinal_on_or_after(axis.days[0])
    ends: dict[str, int] = {}  # by the id of running work: the working day after its last
    still: dict[str, set[int]] = defaultdict(set)  # by resource: the days work of it stands still
    longer: dict[str, Task] = {}
    running = [task for task in tasks if task.status is TaskStatus.IN_PROGRESS]
    for task in running:
        assert task.actual_start is not None
        left = started_work_left(counter, base, task.actual_start, task.duration_wd, task.remaining_wd)
        closed: dict[str, set[int]] = defaultdict(set)
        for row in _blocking(task, rows):
            closed[row.resource_id].update(range(*_on(axis, row)))
        end = left
        for day in sorted(set().union(*closed.values())):
            end += day < end
        ends[task.id] = end if end <= len(axis) else left
        names = listed([resources[key].name for key, days in closed.items() if min(days, default=end) < end])
        if end > len(axis):
            report.note(
                f"{task.id}: работа начата, но до конца горизонта не хватает ресурса {names}",
                code="STARTED_WITHOUT_RESOURCE",
                object_id=task.id,
            )
        elif end > left:
            longer[task.id] = task.model_copy(update={"remaining_wd": end})
            for key, days in closed.items():
                still[key].update(day for day in days if day < end)
            report.note(
                f"{task.id}: остаток начатой работы увеличен на {end - left} раб. дн., до {end}: в эти дни "
                f"закрыт ресурс {names}. Другой работы он тогда не получит",
                code="STARTED_THROUGH_CLOSURE",
                object_id=task.id,
                action="approximated",
            )
    for key, days in still.items():
        capacity = resources[key].capacity_units
        takes = [(ends[t.id], d.units) for t in running for d in t.demands if d.resource_id == key]
        taken = {
            axis.days[day]: min(capacity, sum(units for end, units in takes if day < end)) for day in days
        }
        rows[key] = [part for row in rows[key] for part in _without(row, taken, whole)]
        rows[key] += [
            CapacityException(resource_id=key, start=start, end=end, units_available=units)
            for start, end, units in _runs(taken, whole.is_workday)
            if units < capacity
        ]
    return [longer.get(task.id, task) for task in tasks]


def _without(row: CapacityException, days: Iterable[date], whole: WorkCalendar) -> list[CapacityException]:
    """The row with the days taken out of it, in as many parts as that leaves."""
    out, start = [], row.start
    for day in [*sorted(day for day in days if row.start <= day <= row.end), row.end + ONE_DAY]:
        if any(map(whole.is_workday, dates(start, day - ONE_DAY))):
            out.append(row.model_copy(update={"start": start, "end": day - ONE_DAY}))
        start = day + ONE_DAY
    return out


def _always(day: date) -> bool:
    return True


def _runs(days: dict[date, T], works: Works) -> list[tuple[date, date, T]]:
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


def _name_closures(
    resource: Resource,
    shut: list[CapacityException],
    fewer: list[CapacityException],
    told: dict[str, set[date]],
    report: ImportReport,
) -> None:
    if shut:
        said = [
            said_range(row.start, row.end) + (f" ({_SAID[row.reason]})" if row.reason in _SAID else "")
            for row in shut
        ]
        apart = sorted(code for code, days in told.items() if days != set().union(*told.values()))
        report.note(
            f"{resource.name}: закрыт {listed(said)}"
            + (f"; в {', '.join(apart)} эти дни указаны не все" if apart else ""),
            code="RESOURCE_CLOSED",
            object_id=resource.name,
        )
    if fewer:
        said = [f"{said_range(row.start, row.end)} — {_said_units(row.units_available)}" for row in fewer]
        report.note(
            f"{resource.name}: мощность меняется по датам. Взята наибольшая, "
            f"{_said_units(resource.capacity_units)}; меньше её: {listed(said)}",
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
        if not units or start is None or finish is None or task.status is not TaskStatus.PLANNED:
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
            f"{listed(through)}. В программе работа не прерывается: она встанет до этих дней или после",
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
        f"{resource.name}: рабочая неделя ресурса — {own.said}; в программе он доступен все рабочие "
        "дни недели целиком",
        code="RESOURCE_WEEK",
        object_id=resource.name,
        action="approximated",
    )


# ---------- wording ----------


def _open(week: Iterable[float]) -> tuple[int, ...]:
    return tuple(k for k, minutes in enumerate(week) if minutes > 0)


def _said_days(days: list[date], works: Works) -> str:
    runs = _runs(dict.fromkeys(days, ExceptionReason.OTHER), works)
    return listed([said_range(start, end) for start, end, _ in runs])


def _said_units(units: int) -> str:
    return f"{units / FTE_UNITS:g}".replace(".", ",")
