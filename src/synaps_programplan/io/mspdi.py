"""MS Project XML (MSPDI) import; ``plan_mspdi`` writes an accepted plan in this format.

The import reads the file into the rows of ``msproject``, which says what becomes of them. What is
particular to the XML is here: codes of link types, lag units and constraints, minutes as ISO 8601
durations, and the calendars with their recurring exceptions.
"""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET  # noqa: S405 - for types; parsing goes through defusedxml
from datetime import date
from pathlib import Path

from defusedxml import ElementTree as SafeET

from synaps_programplan.io import number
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
    by_day,
    by_month,
    by_week,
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

NS = "http://schemas.microsoft.com/project"
LINK_TYPES = {"0": DependencyType.FF, "1": DependencyType.FS, "2": DependencyType.SF, "3": DependencyType.SS}
_ELAPSED_FORMATS = {"4", "6", "8", "10", "12", "36", "38", "40", "42", "44"}
_PERCENT_FORMATS = {"19", "20", "51", "52"}
# How an exception recurs, by its type; types 1 and 7 to 9 count days.
_RECURS = {"2": YEARLY, "3": YEARLY, "4": MONTHLY, "5": MONTHLY, "6": WEEKLY}
_EVERY_DAY, _MONDAY_TO_FRIDAY = frozenset(range(7)), frozenset(range(5))
_DURATION = re.compile(r"^-?PT(?:(\d+(?:\.\d+)?)H)?(?:(\d+(?:\.\d+)?)M)?(?:(\d+(?:\.\d+)?)S)?$")


def _q(tag: str) -> str:
    return f"{{{NS}}}{tag}"


def _text(node: ET.Element, tag: str) -> str | None:
    child = node.find(_q(tag))
    return child.text.strip() if child is not None and child.text else None


def _date(value: str | None) -> date | None:
    when = moment(value)
    return None if when is None else when.date()


def _moments(node: ET.Element | None, start: str, finish: str) -> Moments:
    if node is None:
        return Moments()
    return Moments(moment(_text(node, start)), moment(_text(node, finish), end=True))


def duration_minutes(value: str | None) -> float:
    if not value:
        return 0.0
    match = _DURATION.match(value)
    if not match:
        raise ValueError(f"unsupported MSPDI duration {value!r}")
    hours, minutes, seconds = (float(part) if part else 0.0 for part in match.groups())
    total = hours * 60 + minutes + seconds / 60
    if not math.isfinite(total):
        raise ValueError(f"MSPDI duration {value[:40]!r} is too long")
    return -total if value.startswith("-") else total


def read_mspdi(
    path: Path,
    *,
    code: str,
    report: ImportReport | None = None,
    deadline_hard: bool = True,
) -> ImportedProject:
    report = report if report is not None else ImportReport()
    try:
        root = SafeET.parse(path).getroot()
    except LookupError as exc:  # the XML declaration names an encoding Python does not know
        raise ValueError(f"{path.name}: {exc}") from exc
    if root is None or root.tag != _q("Project"):
        raise ValueError(f"{path.name}: not an MSPDI file (root {getattr(root, 'tag', None)})")
    minutes_per_day = number(_text(root, "MinutesPerDay") or 480, "MSPDI MinutesPerDay")
    if minutes_per_day <= 0:
        raise ValueError(f"{path.name}: MinutesPerDay must be above zero, not {minutes_per_day:g}")
    calendars = _calendars(root, report)
    plan = PlanRows(
        name=_text(root, "Title") or _text(root, "Name") or path.stem,
        minutes_per_day=minutes_per_day,
        start=_date(_text(root, "StartDate")),
        finish=_date(_text(root, "FinishDate")),
        status_date=_date(_text(root, "StatusDate")),
        calendar=calendars.get(_text(root, "CalendarUID") or ""),
        night=any(is_midnight(_text(row, "ToTime")) for row in root.iter(_q("WorkingTime"))),
        tasks=_tasks(root, calendars),
        resources=_resources(root, calendars),
        assignments=_assignments(root),
    )
    return to_project(plan, code=code, uid_name="mspdi_uid", report=report, deadline_hard=deadline_hard)


# ---------- tasks ----------


def _tasks(root: ET.Element, calendars: dict[str, SourceCalendar]) -> list[TaskRow]:
    """Rows of the tasks; one with deeper rows right after it is a summary task."""
    rows: list[TaskRow] = []
    above: dict[int, TaskRow] = {}  # the last row of every level up to the current one
    for node in root.iterfind(f"{_q('Tasks')}/{_q('Task')}"):
        if _text(node, "IsNull") == "1":
            continue
        row = _task(node, calendars)
        above = {level: task for level, task in above.items() if level < row.level}
        if above:
            parent = above[max(above)]
            parent.summary = True
            row.parent = parent.uid
        row.summary = row.uid == PROJECT
        above[row.level] = row
        rows.append(row)
    for row in rows:
        if row.summary:
            row.elsewhere = None  # the tasks of the inserted project are here
    return rows


def _task(node: ET.Element, calendars: dict[str, SourceCalendar]) -> TaskRow:
    elapsed = _text(node, "DurationFormat") in _ELAPSED_FORMATS
    constraint = int(number(_text(node, "ConstraintType") or 0, "MSPDI ConstraintType"))
    percent = _text(node, "PercentComplete")
    elsewhere = None
    if "1" in (_text(node, "ExternalTask"), _text(node, "IsSubproject")):
        elsewhere = _text(node, "ExternalTaskProject") or _text(node, "SubprojectName") or ""
    return TaskRow(
        uid=_text(node, "UID") or "",
        name=_text(node, "Name") or "",
        level=int(number(_text(node, "OutlineLevel") or 1, "MSPDI OutlineLevel")),
        outline=_text(node, "OutlineNumber") or "",
        wbs=_text(node, "WBS"),
        duration=Span(duration_minutes(_text(node, "Duration")), elapsed),
        left=Span(duration_minutes(_text(node, "RemainingDuration")), elapsed),
        milestone=_text(node, "Milestone") == "1",
        percent=None if percent is None else number(percent, "MSPDI PercentComplete"),
        planned=_moments(node, "Start", "Finish"),
        actual=_moments(node, "ActualStart", "ActualFinish"),
        baseline=_moments(_baseline(node), "Start", "Finish"),
        resume=_date(_text(node, "Resume")),
        deadline=_date(_text(node, "Deadline")),
        constraint=CONSTRAINTS[constraint] if 0 <= constraint < len(CONSTRAINTS) else "ASAP",
        constraint_date=_date(_text(node, "ConstraintDate")),
        calendar=calendars.get(_text(node, "CalendarUID") or ""),
        active=_text(node, "Active") != "0",
        elsewhere=elsewhere,
        manual=_text(node, "Manual") == "1",
        links=[_link(link) for link in node.iterfind(_q("PredecessorLink"))],
    )


def _baseline(node: ET.Element) -> ET.Element | None:
    rows = node.findall(_q("Baseline"))
    return next((row for row in rows if (_text(row, "Number") or "0") == "0"), None)


def _link(node: ET.Element) -> LinkRow:
    lag, unit = number(_text(node, "LinkLag") or 0, "MSPDI LinkLag"), _text(node, "LagFormat")
    share = unit in _PERCENT_FORMATS
    return LinkRow(
        predecessor=_text(node, "PredecessorUID") or "",
        type=LINK_TYPES.get(_text(node, "Type") or "1", DependencyType.FS),
        lag=Span() if share else Span(lag / 10, unit in _ELAPSED_FORMATS),  # tenths of a minute
        percent=lag if share else None,
        elsewhere=_text(node, "CrossProjectName"),
    )


# ---------- resources ----------


def _resources(root: ET.Element, calendars: dict[str, SourceCalendar]) -> list[ResourceRow]:
    return [
        ResourceRow(
            uid=_text(node, "UID") or "",
            name=_text(node, "Name") or "",
            kind=ResourceKind.PERSON if (_text(node, "Type") or "1") == "1" else None,
            share=number(_text(node, "MaxUnits") or 1, "MSPDI MaxUnits"),
            calendar=calendars.get(_text(node, "CalendarUID") or ""),
            by_date=_availability(node),
        )
        for node in root.iterfind(f"{_q('Resources')}/{_q('Resource')}")
        if _text(node, "Name") and _text(node, "UID") != "0"
    ]


def _availability(node: ET.Element) -> list[tuple[date, date, float]]:
    """Units of a resource by dates. ``MaxUnits`` is what it has on the day the file was saved."""
    rows = [
        (_text(row, "AvailableFrom"), _text(row, "AvailableTo"), _text(row, "AvailableUnits") or 0)
        for row in node.iterfind(f"{_q('AvailabilityPeriods')}/{_q('AvailabilityPeriod')}")
    ]
    if not rows:
        rows = [(_text(node, "AvailableFrom"), _text(node, "AvailableTo"), _text(node, "MaxUnits") or 1)]
    return [
        (*open_range(_date(first), _date(last)), number(share, "MSPDI AvailableUnits"))
        for first, last, share in rows
    ]


def _assignments(root: ET.Element) -> list[AssignmentRow]:
    rows = []
    for node in root.iterfind(f"{_q('Assignments')}/{_q('Assignment')}"):
        work = _text(node, "Work")
        rows.append(
            AssignmentRow(
                task=_text(node, "TaskUID") or "",
                resource=_text(node, "ResourceUID") or "",
                share=number(_text(node, "Units") or 1, "MSPDI Units"),
                work=None if work is None else duration_minutes(work),
            )
        )
    return rows


# ---------- calendars ----------


def _calendars(root: ET.Element, report: ImportReport) -> dict[str, SourceCalendar]:
    """Calendars of the file by their UID."""
    found: dict[str, SourceCalendar] = {}
    base_of: dict[str, str] = {}
    for item in root.iterfind(f"{_q('Calendars')}/{_q('Calendar')}"):
        uid = _text(item, "UID") or ""
        row = SourceCalendar(_text(item, "Name") or uid, week=_week(item))
        # Until 2007 exceptions were days of type 0 among the days of the week. Newer files repeat
        # them there for old readers, without the way they recur.
        entries = item.findall(f"{_q('Exceptions')}/{_q('Exception')}") or [
            day for day in _weekdays(item) if _text(day, "DayType") == "0"
        ]
        row.spells = in_order([_spells(entry, row.name, report) for entry in entries])
        for week in item.iterfind(f"{_q('WorkWeeks')}/{_q('WorkWeek')}"):
            first, last = _period(week)
            if first is not None and last is not None and _weekdays(week):
                # A day that such a week does not list is a day off.
                row.spans.append((first, last, tuple(minutes or 0.0 for minutes in _week(week))))
        found[uid] = row
        base_of[uid] = _text(item, "BaseCalendarUID") or ""
    link_bases(found, base_of)
    return found


def _weekdays(node: ET.Element) -> list[ET.Element]:
    return node.findall(f"{_q('WeekDays')}/{_q('WeekDay')}")


def _week(node: ET.Element) -> Week:
    """Working minutes from Monday to Sunday; ``DayType`` counts from 1, Sunday."""
    week: list[float | None] = [None] * 7
    for day in _weekdays(node):
        kind = _text(day, "DayType") or ""
        if kind in {"1", "2", "3", "4", "5", "6", "7"}:
            week[(int(kind) + 5) % 7] = _open_minutes(day)
    return tuple(week)


def _open_minutes(node: ET.Element) -> float:
    """Minutes of the shifts of a day; a working day without them has eight hours, an exception none."""
    if _text(node, "DayWorking") == "0":
        return 0.0
    shifts = [
        shift_minutes(_text(row, "FromTime") or "00:00", _text(row, "ToTime") or "00:00")
        for row in node.iterfind(f"{_q('WorkingTimes')}/{_q('WorkingTime')}")
    ]
    usual = _text(node, "DayWorking") == "1" and _text(node, "DayType") not in (None, "0")
    return sum(shifts) if shifts or not usual else USUAL_WEEK[0]


def _period(node: ET.Element) -> tuple[date | None, date | None]:
    period = node.find(_q("TimePeriod"))
    if period is None:
        return None, None
    return _date(_text(period, "FromDate")), _date(_text(period, "ToDate"))


def _spells(entry: ET.Element, calendar: str, report: ImportReport) -> list[Spell]:
    first, last = _period(entry)
    if first is None or last is None:
        return []
    days = _recurring(entry, first, last)
    if days is None:
        report.note(
            f"календарь «{calendar}»: повторяющееся исключение {first:%d.%m.%Y}–{last:%d.%m.%Y} не прочитано",
            code="CALENDAR_RECURRENCE",
            object_id=calendar,
            action="skipped",
        )
        return []
    recurs = _RECURS.get(_text(entry, "Type") or "", DAILY) if len(days) > 1 else SINGLE
    minutes, name = _open_minutes(entry), _text(entry, "Name") or ""
    return [Spell(start, end, minutes, name, recurs) for start, end in days]


def _recurring(entry: ET.Element, first: date, last: date) -> list[tuple[date, date]] | None:
    """The days of an exception by its ``Type``; None when the file repeats it in an unknown way."""

    def whole(tag: str, default: int = 0) -> int:
        return int(number(_text(entry, tag) or default, f"MSPDI {tag}"))

    kind, every = _text(entry, "Type") or "9", max(1, whole("Period", 1))
    if kind == "9" or (kind in {"1", "7", "8"} and every == 1):
        return [(first, last)]
    if kind in {"1", "7"}:
        days = by_day(first, last, every)
    elif kind == "6":
        mask = whole("DaysOfWeek")  # 1 is Sunday, 2 Monday, 64 Saturday
        days = by_week(first, last, every, frozenset((k + 6) % 7 for k in range(7) if mask >> k & 1))
    elif kind in {"2", "3", "4", "5"}:
        month = whole("Month") + 1 if kind in {"2", "3"} else None
        item = whole("MonthItem")  # a day, a working day, a day of the weekend; 3 is Sunday, 9 Saturday
        among = {0: _EVERY_DAY, 1: _MONDAY_TO_FRIDAY, 2: _EVERY_DAY - _MONDAY_TO_FRIDAY}
        days = by_month(
            first,
            last,
            every,
            month=month,
            day=whole("MonthDay", 1),
            position=whole("MonthPosition"),
            weekdays=among.get(item, frozenset({(item - 4) % 7})) if kind in {"3", "5"} else None,
        )
    else:
        return None
    return [(day, day) for day in days]
