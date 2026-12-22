"""MS Project MPP and MPX import through MPXJ.

MPP is a proprietary binary format, so it is read by MPXJ (LGPL, needs Java 17) rather than by a
parser of our own. The same reader accepts MPX. The file fills the rows of ``msproject``, the same
the XML reader fills, so a plan means the same whichever way it was saved.

The dependency is optional (``pip install SynAPS-ProgramPlan[mpp]``). Without it ``read_mpp`` raises
``ValueError`` and names what to install.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from synaps_programplan.io.calendars import (
    DAILY,
    MONTHLY,
    SINGLE,
    USUAL_WEEK,
    WEEKLY,
    YEARLY,
    SourceCalendar,
    Spell,
    Week,
    in_order,
    is_midnight,
    link_bases,
    open_range,
    shift_minutes,
)
from synaps_programplan.io.imported import CONSTRAINTS, ImportedProject, ImportReport, Moments, moment
from synaps_programplan.io.msproject import (
    PROJECT,
    AssignmentRow,
    LinkRow,
    PlanRows,
    ResourceRow,
    Span,
    TaskRow,
    to_project,
)
from synaps_programplan.model import DependencyType, ResourceKind

# MPXJ has two more after those of MS Project: start on and finish on.
_CONSTRAINTS = (*CONSTRAINTS, "MSO", "MFO")
_RECURS = {"DAILY": DAILY, "WEEKLY": WEEKLY, "MONTHLY": MONTHLY, "YEARLY": YEARLY}
_KINDS = {"MATERIAL": None, "COST": None, "NON_LABOR": ResourceKind.EQUIPMENT}


def read_mpp(
    path: Path,
    *,
    code: str,
    report: ImportReport | None = None,
    deadline_hard: bool = True,
) -> ImportedProject:
    report = report if report is not None else ImportReport()
    project = _read_project(path)
    props = project.getProjectProperties()
    calendars = _calendars(project)
    plan = PlanRows(
        name=str(props.getProjectTitle() or props.getName() or path.stem),
        minutes_per_day=float(props.getMinutesPerDay() or 480),
        start=_date(props.getStartDate()),
        finish=_date(props.getFinishDate()),
        status_date=_date(props.getStatusDate()),
        calendar=calendars.get(_uid(project.getDefaultCalendar())),
        night=_works_until_midnight(project),
        tasks=[
            _task(node, props, calendars)
            for node in project.getTasks()
            if node is not None and not bool(node.getNull())
        ],
        resources=[
            _resource(item, calendars)
            for item in project.getResources()
            if item is not None and _uid(item) != "0" and item.getName()
        ],
        assignments=[
            AssignmentRow(
                task=_uid(item.getTask()),
                resource=_uid(item.getResource()),
                share=_share(item.getUnits(), 100),
                work=None if item.getWork() is None else _span(item.getWork(), props).minutes,
            )
            for item in project.getResourceAssignments()
        ],
    )
    return to_project(plan, code=code, uid_name="mpp_uid", report=report, deadline_hard=deadline_hard)


def _read_project(path: Path) -> Any:
    try:
        import jpype
        import mpxj  # noqa: F401
    except ImportError as exc:
        raise ValueError(
            "чтение MPP и MPX требует Java 17 и пакет mpxj: pip install 'SynAPS-ProgramPlan[mpp]'"
        ) from exc
    if not jpype.isJVMStarted():
        jpype.startJVM()
    from org.mpxj.reader import UniversalProjectReader  # type: ignore[import-not-found]

    try:
        project = UniversalProjectReader().read(str(path))
    except Exception as exc:
        raise ValueError(f"{path.name}: MPXJ не прочитал файл ({exc})") from exc
    if project is None:
        raise ValueError(f"{path.name}: MPXJ не распознал формат")
    return project


def _task(node: Any, props: Any, calendars: dict[str, SourceCalendar]) -> TaskRow:
    parent, percent, constraint = node.getParentTask(), node.getPercentageComplete(), node.getConstraintType()
    uid, summary = _uid(node), bool(node.hasChildTasks())
    elsewhere = None
    if not summary and (node.getExternalTask() or node.getExternalProject()):
        elsewhere = str(node.getSubprojectFile() or node.getProject() or "")
    return TaskRow(
        uid=uid,
        name=str(node.getName() or ""),
        parent=None if parent is None else _uid(parent),
        summary=summary or uid == PROJECT,
        level=int(node.getOutlineLevel() or 0),
        outline=str(node.getOutlineNumber() or ""),
        wbs=None if node.getWBS() is None else str(node.getWBS()),
        duration=_span(node.getDuration(), props),
        left=_span(node.getRemainingDuration(), props),
        milestone=bool(node.getMilestone()),
        percent=None if percent is None else float(percent),
        planned=_moments(node.getStart(), node.getFinish()),
        actual=_moments(node.getActualStart(), node.getActualFinish()),
        baseline=_moments(node.getBaselineStart(), node.getBaselineFinish()),
        resume=_date(node.getResume()),
        deadline=_date(node.getDeadline()),
        constraint="ASAP" if constraint is None else _CONSTRAINTS[int(constraint.getValue())],
        constraint_date=_date(node.getConstraintDate()),
        calendar=calendars.get(_uid(node.getCalendar())),
        active=bool(node.getActive()),
        elsewhere=elsewhere,
        manual=str(node.getTaskMode()) == "MANUALLY_SCHEDULED",
        links=[_link(relation, props) for relation in node.getPredecessors() or []],
    )


def _link(relation: Any, props: Any) -> LinkRow:
    lag = relation.getLag()
    share = lag is not None and "%" in str(lag.getUnits())
    return LinkRow(
        predecessor=_uid(relation.getPredecessorTask()),
        type=DependencyType(str(relation.getType() or "FS")),
        lag=Span() if share else _span(lag, props),
        percent=float(lag.getDuration()) if share else None,
    )


def _resource(item: Any, calendars: dict[str, SourceCalendar]) -> ResourceRow:
    return ResourceRow(
        uid=_uid(item),
        name=str(item.getName()),
        kind=_KINDS.get(str(item.getType()), ResourceKind.PERSON),
        share=_share(item.getMaxUnits(), 100),
        calendar=calendars.get(_uid(item.getCalendar())),
        by_date=[
            (*open_range(_date(span.getStart()), _date(span.getEnd())), _share(row.getUnits(), 0))
            for row in item.getAvailability()
            if (span := row.getRange()) is not None
        ],
    )


def _calendars(project: Any) -> dict[str, SourceCalendar]:
    found: dict[str, SourceCalendar] = {}
    base_of: dict[str, str] = {}
    for item in project.getCalendars():
        uid = _uid(item)
        base_of[uid] = _uid(item.getParent())
        row = found[uid] = SourceCalendar(str(item.getName() or uid), week=_week(item))
        exceptions = []
        for entry in item.getCalendarExceptions():
            name, how, end = str(entry.getName() or ""), SINGLE, None
            if (rule := entry.getRecurring()) is not None:
                # MPXJ goes on to the day of the last month even when the recurrence ends before it.
                how, end = _RECURS[str(rule.getRecurrenceType().name())], _date(rule.getFinishDate())
            days = [
                (first, last, _minutes(part))
                for part in entry.getExpandedExceptions()
                if (first := _date(part.getFromDate())) is not None
                and (last := _date(part.getToDate())) is not None
                and (end is None or first <= end)
            ]
            how = how if len(days) > 1 else SINGLE
            exceptions.append([Spell(first, last, minutes, name, how) for first, last, minutes in days])
        row.spells = in_order(exceptions)
        for week in item.getWorkWeeks():
            first, last = _date(week.getDateRange().getStart()), _date(week.getDateRange().getEnd())
            if first is not None and last is not None:
                row.spans.append((first, last, _week(week)))
    link_bases(found, base_of)
    return found


def _works_until_midnight(project: Any) -> bool:
    from java.time import DayOfWeek  # type: ignore[import-not-found]

    return any(
        is_midnight(str(shift.getEnd()))
        for calendar in project.getCalendars()
        for day in DayOfWeek.values()
        for shift in calendar.getCalendarHours(day) or []
    )


def _week(days: Any) -> Week:
    """Working minutes from Monday to Sunday."""
    from java.time import DayOfWeek

    week: list[float | None] = []
    for day in DayOfWeek.values():
        kind = str(days.getCalendarDayType(day))
        if kind == "WORKING":
            week.append(_minutes(days.getCalendarHours(day) or []) or USUAL_WEEK[0])
        else:
            week.append(0.0 if kind == "NON_WORKING" else None)
    return tuple(week)


def _minutes(shifts: Any) -> float:
    return sum(shift_minutes(str(shift.getStart()), str(shift.getEnd())) for shift in shifts)


def _uid(item: Any) -> str:
    return "" if item is None else str(item.getUniqueID())


def _share(percent: Any, default: float) -> float:
    """MPXJ reports units in percent, 100 for full time."""
    return float(default if percent is None else percent) / 100


def _span(duration: Any, props: Any) -> Span:
    if duration is None:
        return Span()
    from org.mpxj import TimeUnit  # type: ignore[import-not-found]

    minutes = duration.convertUnits(TimeUnit.MINUTES, props).getDuration()
    return Span(float(minutes), bool(duration.getUnits().isElapsed()))


def _moments(start: Any, finish: Any) -> Moments:
    return Moments(*(None if when is None else moment(str(when)) for when in (start, finish)))


def _date(value: Any) -> date | None:
    return None if value is None else date.fromisoformat(str(value)[:10])
