"""Primavera P6 XER import (requirement F1: plans from different systems).

One XER file may carry several projects; every PROJECT row becomes one OKR
project and TASKPRED rows whose predecessor lives in another project become
CROSS_PROJECT links - Primavera keeps those natively, MS Project files do not.

Mapping (every approximation goes to ``ImportReport.notes``):

* PROJWBS -> WBS nodes (the project root node is dropped);
* TASK: TT_Task / TT_Rsrc -> work, TT_Mile / TT_FinMile -> milestone,
  TT_LOE and TT_WBS are skipped (level-of-effort / summary have no own
  duration); durations are hours / ``CALENDAR.day_hr_cnt`` (8 h by default),
  counted anew for a calendar whose week is not of five days;
* CALENDAR (week, exceptions, base calendar) of the project and of a resource
  -> ``SourceCalendar`` rows that the merge compares with the program calendar;
* PROJECT ``plan_end_date`` ("Must Finish By") -> deadline of the project;
* status TK_Complete -> DONE, TK_Active -> IN_PROGRESS with remaining
  duration; early (or target) dates -> source-plan dates;
* constraints -> bounds of the task, as those of MS Project; CS_ALAP is
  reported and ignored;
* TASKPRED PR_FS/SS/FF/SF with ``lag_hr_cnt`` -> working-day lags by the
  calendar the project counts lags in (that of the predecessor by default);
* RSRC RT_Labor -> people / groups, RT_Equip -> equipment (test stands),
  RT_Mat is skipped; RSRCRATE.max_qty_per_hr -> capacity by dates (1.0 = one
  full unit), TASKRSRC.target_qty_per_hr -> demand units.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from synaps_programplan.io import number
from synaps_programplan.io.calendars import (
    ONE_DAY,
    SourceCalendar,
    Spell,
    Units,
    elapsed_days,
    link_bases,
    shift_minutes,
    supply,
    working_days,
)
from synaps_programplan.io.imported import (
    DateRule,
    ImportedProject,
    ImportReport,
    Moments,
    constrained,
    moment,
    stored_percent,
)
from synaps_programplan.model import (
    FTE_UNITS,
    Demand,
    Dependency,
    DependencySource,
    DependencyType,
    Resource,
    ResourceKind,
    Task,
    TaskKind,
    TaskStatus,
    WBSKind,
    WBSNode,
    is_morning,
)

Table = list[dict[str, str]]
# The calendar time is counted by, and the minutes of a day that hours were entered with.
Clock = tuple[SourceCalendar | None, float]
_LINK = {
    "PR_FS": DependencyType.FS,
    "PR_SS": DependencyType.SS,
    "PR_FF": DependencyType.FF,
    "PR_SF": DependencyType.SF,
}
# Primavera numbers the days of its calendars from this one.
_DAY_ZERO = date(1899, 12, 30)
_CONSTRAINT = {
    "CS_MSOA": "SNET",
    "CS_MSOB": "SNLT",
    "CS_MSO": "MSO",
    "CS_MANDSTART": "MSO",
    "CS_MEOA": "FNET",
    "CS_MEOB": "FNLT",
    "CS_MEO": "MFO",
    "CS_MANDFIN": "MFO",
    "CS_ALAP": "ALAP",
}


def parse_xer(text: str) -> dict[str, Table]:
    """Tables of an XER file: ``%T`` name, ``%F`` fields, ``%R`` rows.

    A record ends only at ``\\n`` (``\\r\\n`` in files written on Windows).
    ``str.splitlines`` would also end it at U+2028, ``\\x0b``, ``\\x1c`` and
    other separators that a task or resource name may carry, and the text
    after one of them would be read as a record of its own.
    """
    tables: dict[str, Table] = {}
    name: str | None = None
    fields: list[str] = []
    for raw in text.split("\n"):
        line = raw.removesuffix("\r")
        if not line:
            continue
        tag, _, rest = line.partition("\t")
        if tag == "%T":
            name = rest.strip()
            tables.setdefault(name, [])
            fields = []
        elif tag == "%F":
            fields = rest.split("\t")
        elif tag == "%R" and name is not None:
            values = rest.split("\t")
            tables[name].append(
                {key: (values[i] if i < len(values) else "").strip() for i, key in enumerate(fields)}
            )
    if "TASK" not in tables:
        raise ValueError("not an XER file: no TASK table")
    return tables


def read_xer_text(path: Path) -> str:
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "cp1251"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def _date(value: str | None) -> date | None:
    if not value or not value.strip():
        return None
    return date.fromisoformat(value.strip()[:10])


def _float(value: str | None, default: float = 0.0, *, field: str) -> float:
    """An empty field is ``default``; any other text must be a finite number.

    Text that is not a number used to become ``default`` without a word: a duration
    of ``abc`` imported as a milestone. It is an input error naming the field now.
    """
    if value is None or value.strip() == "":
        return default
    return number(value, f"XER {field}")


def _hours_per_day(value: str | None) -> float:
    """Working hours of a calendar day; empty or zero is the P6 default of 8, below zero is an error."""
    hours = _float(value, 8.0, field="day_hr_cnt")
    if hours < 0:
        raise ValueError(f"XER day_hr_cnt: {value!r} is below zero")
    return hours or 8.0


def _code(text: str) -> str:
    return re.sub(r"\s+", "_", text.strip()) or "proj"


def read_xer(
    path: Path,
    *,
    codes: dict[str, str] | None = None,
    report: ImportReport | None = None,
    deadline_hard: bool = True,
) -> tuple[list[ImportedProject], list[Dependency]]:
    """Projects of one XER file plus the cross-project links between them."""
    report = report if report is not None else ImportReport()
    tables = parse_xer(read_xer_text(path))
    projects = tables.get("PROJECT", [])
    if not projects:
        raise ValueError(f"{path.name}: no PROJECT rows")
    code_of = {
        row["proj_id"]: (codes or {}).get(
            row.get("proj_short_name", ""), _code(row.get("proj_short_name") or row["proj_id"])
        )
        for row in projects
    }
    hours = {
        row.get("clndr_id", ""): _hours_per_day(row.get("day_hr_cnt")) for row in tables.get("CALENDAR", [])
    }
    wbs_rows = tables.get("PROJWBS", [])
    roots = {row["wbs_id"] for row in wbs_rows if row.get("proj_node_flag") == "Y"}
    wbs_by_project: dict[str, list[WBSNode]] = defaultdict(list)
    for row in wbs_rows:
        if row["wbs_id"] in roots or row.get("proj_id") not in code_of:
            continue
        code = code_of[row["proj_id"]]
        parent = row.get("parent_wbs_id") or None
        wbs_by_project[row["proj_id"]].append(
            WBSNode(
                id=f"{code}.w{row['wbs_id']}",
                project_id=code,
                parent_id=None if parent is None or parent in roots else f"{code}.w{parent}",
                code=row.get("wbs_short_name") or row["wbs_id"],
                name=row.get("wbs_name") or row.get("wbs_short_name") or row["wbs_id"],
                kind=WBSKind.STAGE if parent in roots else WBSKind.PACKAGE,
            )
        )
    known_wbs = {node.id for nodes in wbs_by_project.values() for node in nodes}

    calendars = _calendars(tables, hours, report)
    task_ids = _task_ids(tables["TASK"], code_of, report)
    begins = [_date(row.get("last_recalc_date")) or _date(row.get("plan_start_date")) for row in projects]
    resources, demands, fewer_units = _resources(
        tables, task_ids, min((day for day in begins if day is not None), default=None), report
    )
    resource_calendars = {
        f"xer.r{row['rsrc_id']}": calendars[row["clndr_id"]]
        for row in tables.get("RSRC", [])
        if row.get("clndr_id") in calendars
    }
    task_clock: dict[str, Clock] = {}
    rules: dict[str, list[DateRule]] = defaultdict(list)
    recounted: dict[tuple[str, str], tuple[SourceCalendar, list[str]]] = {}
    used_calendars: dict[str, Counter[str]] = defaultdict(Counter)
    own_calendars: dict[str, dict[str, SourceCalendar]] = defaultdict(dict)
    resumes: dict[str, dict[str, date]] = defaultdict(dict)
    mornings: dict[str, set[str]] = defaultdict(set)
    # Whether some calendar of the file has working time until midnight.
    night = any(re.search(r"f\|(00|24):00", row.get("clndr_data", "")) for row in tables.get("CALENDAR", []))
    tasks_by_project: dict[str, list[Task]] = defaultdict(list)
    for row in tables["TASK"]:
        if row["task_id"] not in task_ids:
            continue
        proj, task_id = row["proj_id"], task_ids[row["task_id"]]
        code, clndr_id, own = code_of[proj], row.get("clndr_id", ""), demands.get(row["task_id"], [])
        used_calendars[proj][clndr_id] += 1
        hpd, calendar = hours.get(clndr_id, 8.0), calendars.get(clndr_id)
        if row.get("task_type") == "TT_Rsrc":  # its dates follow the calendars of its resources
            theirs = [resource_calendars[d.resource_id] for d in own if d.resource_id in resource_calendars]
            calendar = min(theirs, key=lambda row: sum(row.usual), default=calendar)
        elif calendar is not None:
            own_calendars[proj][task_id] = calendar
        task = _task(
            row, task_id, code, hpd, known_wbs, own, calendar, night, report, rules[proj], mornings[proj]
        )
        if task.status is TaskStatus.IN_PROGRESS and (resume := _date(row.get("resume_date"))) is not None:
            resumes[proj][task_id] = resume
        if calendar is not None and task.duration_wd and not calendar.is_five_days(hpd * 60):
            recounted.setdefault((code, calendar.name), (calendar, []))[1].append(task_id)
        task_clock[row["task_id"]] = (calendar, hpd * 60)
        tasks_by_project[proj].append(task)
    for (code, _), (calendar, ids) in recounted.items():
        report.recounted(code, calendar, ids)
    for proj, tasks in tasks_by_project.items():
        report.part_days(code_of[proj], tasks)

    # The calendar of a project and the one it counts lags in, that of the predecessor by default.
    project_clock: dict[str, Clock] = {}
    for row in projects:
        most_used = [clndr_id for clndr_id, _ in used_calendars[row["proj_id"]].most_common(1)]
        clndr_id = row.get("clndr_id") or "".join(most_used)
        project_clock[row["proj_id"]] = (calendars.get(clndr_id), hours.get(clndr_id, 8.0) * 60)
    lag_calendar = {
        row.get("proj_id", ""): row.get("sched_calendar_on_relationship_lag")
        for row in tables.get("SCHEDOPTIONS", [])
    }
    internal: dict[str, list[Dependency]] = defaultdict(list)
    cross: list[Dependency] = []
    for row in tables.get("TASKPRED", []):
        src, dst = task_ids.get(row.get("pred_task_id", "")), task_ids.get(row.get("task_id", ""))
        if src is None or dst is None:
            report.note(
                f"связь {row.get('pred_task_id')}->{row.get('task_id')}: работа не импортирована — пропущено",
                code="PREDECESSOR_MISSING",
                object_id=f"{row.get('pred_task_id')}->{row.get('task_id')}",
                action="skipped",
            )
            continue
        link_type = _LINK.get(row.get("pred_type", "PR_FS"))
        if link_type is None:
            report.note(
                f"{src}->{dst}: тип связи {row.get('pred_type')} неизвестен — принят FS",
                code="UNKNOWN_LINK_TYPE",
                object_id=f"{src}->{dst}",
                action="approximated",
            )
            link_type = DependencyType.FS
        lag_minutes = _float(row.get("lag_hr_cnt"), field="lag_hr_cnt") * 60
        counted = lag_calendar.get(row.get("proj_id", ""))
        if counted == "rcal_24Hour":
            lag = round(elapsed_days(lag_minutes))
            if lag_minutes:
                report.note(
                    f"{src}->{dst}: лаг по круглосуточному календарю приближён рабочими днями ({lag})",
                    code="ELAPSED_LAG",
                    object_id=f"{src}->{dst}",
                    action="approximated",
                )
        else:
            clock = task_clock[row["pred_task_id"]]
            if counted == "rcal_Successor":
                clock = task_clock[row["task_id"]]
            elif counted == "rcal_ProjDefault":
                clock = project_clock.get(row.get("proj_id", ""), clock)
            exact_lag = working_days(lag_minutes, *clock)
            lag = round(exact_lag)
            report.rounded(exact_lag, lag, label="задержка", object_id=f"{src}->{dst}")
        is_cross = row.get("pred_proj_id", row.get("proj_id")) != row.get("proj_id")
        edge = Dependency(
            src_task_id=src,
            dst_task_id=dst,
            type=link_type,
            lag_wd=lag,
            source=DependencySource.CROSS_PROJECT if is_cross else DependencySource.IMPORTED,
        )
        if is_cross:
            cross.append(edge)
        else:
            internal[row.get("proj_id", "")].append(edge)

    out: list[ImportedProject] = []
    for row in projects:
        proj = row["proj_id"]
        code = code_of[proj]
        own_tasks = tasks_by_project.get(proj, [])
        starts = [t.planned_start for t in own_tasks if t.planned_start]
        finishes = [t.planned_finish for t in own_tasks if t.planned_finish]
        used = {d.resource_id for t in own_tasks for d in t.demands if d.resource_id is not None}
        due = _date(row.get("plan_end_date"))  # "Must Finish By"
        calendar = project_clock[proj][0]
        out.append(
            ImportedProject(
                code=code,
                name=row.get("proj_short_name") or code,
                tasks=own_tasks,
                wbs=wbs_by_project.get(proj, []),
                dependencies=internal.get(proj, []),
                resources=[r for r in resources if r.id in used],
                status_date=_date(row.get("last_recalc_date")) or _date(row.get("next_data_date")),
                start=_date(row.get("plan_start_date")) or (min(starts) if starts else None),
                finish=_date(row.get("scd_end_date")) or (max(finishes) if finishes else None),
                deadline=due if deadline_hard else None,
                due_date=None if deadline_hard else due,
                rules=rules[proj],
                calendar=calendar,
                resource_calendars={rid: resource_calendars[rid] for rid in used & resource_calendars.keys()},
                fewer_units={rid: fewer_units[rid] for rid in used & fewer_units.keys()},
                task_calendars={key: own for key, own in own_calendars[proj].items() if own is not calendar},
                resumes=resumes[proj],
                mornings=mornings[proj],
            )
        )
    report.note(
        "XER: базовый план Primavera хранится отдельным проектом и не импортирован; "
        "эталон — даты текущего плана",
        code="BASELINE_NOT_IN_FILE",
        action="info",
    )
    return out, cross


def _task_ids(tasks: Table, code_of: dict[str, str], report: ImportReport) -> dict[str, str]:
    """Ids of the tasks to import by ``task_id``; a code met twice gets that number as well."""
    found: dict[str, str] = {}
    seen: set[str] = set()
    for row in tasks:
        if row.get("proj_id") not in code_of:
            continue
        kind = row.get("task_type", "TT_Task")
        task_id = f"{code_of[row['proj_id']]}.{row.get('task_code') or row['task_id']}"
        if kind in ("TT_LOE", "TT_WBS"):
            report.note(
                f"{task_id}: {kind} (уровень усилий / суммарная) пропущена",
                code="LOE_OR_SUMMARY",
                object_id=task_id,
                action="skipped",
            )
            continue
        found[row["task_id"]] = f"{task_id}#{row['task_id']}" if task_id in seen else task_id
        seen.add(task_id)
    return found


# ---------- calendars ----------


def _calendars(
    tables: dict[str, Table], hours: dict[str, float], report: ImportReport
) -> dict[str, SourceCalendar]:
    """Calendars of the file by ``clndr_id``."""
    found: dict[str, SourceCalendar] = {}
    base_of: dict[str, str] = {}
    for row in tables.get("CALENDAR", []):
        clndr_id = row.get("clndr_id", "")
        calendar = SourceCalendar(row.get("clndr_name") or clndr_id)
        base_of[clndr_id] = row.get("base_clndr_id", "")
        found[clndr_id] = calendar
        # Primavera takes a calendar without days for one from Monday to Friday.
        calendar.week = tuple(hours[clndr_id] * 60 if k < 5 else 0.0 for k in range(7))
        if not row.get("clndr_data"):
            continue
        try:
            week, calendar.spells = _calendar_data(row["clndr_data"])
        except (ValueError, LookupError, TypeError, OverflowError):
            report.note(
                f"календарь «{calendar.name}»: дни и исключения не прочитаны, взята неделя {calendar.said}",
                code="CALENDAR_UNREAD",
                object_id=calendar.name,
                action="skipped",
            )
        else:
            calendar.week = week if any(week) else calendar.week
    link_bases(found, base_of)
    return found


def _calendar_data(text: str) -> tuple[tuple[float, ...], list[Spell]]:
    """Working minutes from Monday to Sunday and the exceptions of a ``clndr_data`` field.

    The field nests records ``(0||name(values)(records))``: ``DaysOfWeek`` with the days from 1,
    Sunday, and ``Exceptions`` with the number of a day; both hold shifts ``s|08:00|f|12:00``.
    A day or an exception without a shift is a day off.
    """
    parts = {name: records for name, _, records in _records(_nested(text))[0][2]}
    week = [0.0] * 7
    for name, _, shifts in parts.get("DaysOfWeek", []):
        week[(int(name) + 5) % 7] = _open_minutes(shifts)
    spells = []
    for _, values, shifts in parts.get("Exceptions", []):
        day = _DAY_ZERO + timedelta(days=int(values["d"]))
        spells.append(Spell(day, day, _open_minutes(shifts)))
    return tuple(week), spells


def _nested(text: str) -> list[Any]:
    """Parentheses as lists inside lists: ``a(b)(c)`` is ``["a", ["b"], ["c"]]``."""
    stack: list[list[Any]] = [[]]
    for part in re.split(r"([()])", text):
        if part == "(":
            stack.append([])
        elif part == ")":
            closed = stack.pop()
            stack[-1].append(closed)
        elif part.strip(" \t\x7f"):
            stack[-1].append(part.strip(" \t\x7f"))
    if len(stack) != 1:
        raise ValueError("a parenthesis is not closed")
    return stack[0]


def _records(rows: list[Any]) -> list[tuple[str, dict[str, str], list[Any]]]:
    """Name, values by name and inner records of each ``(0||name(values)(records))``."""
    out = []
    for head, values, inner in rows:
        words = values[0].split("|") if values else []
        named = dict(zip(words[::2], words[1::2], strict=False))
        out.append((head.partition("||")[2], named, _records(inner)))
    return out


def _open_minutes(shifts: list[tuple[str, dict[str, str], list[Any]]]) -> float:
    return sum(shift_minutes(v["s"], v["f"]) for _, v, _ in shifts if v.get("s") and v.get("f"))


def _task(
    row: dict[str, str],
    task_id: str,
    code: str,
    hpd: float,
    known_wbs: set[str],
    demands: list[Demand],
    calendar: SourceCalendar | None,
    night: bool,
    report: ImportReport,
    rules: list[DateRule],
    mornings: set[str],
) -> Task:
    kind = row.get("task_type", "TT_Task")
    target_hours = _float(row.get("target_drtn_hr_cnt"), field="target_drtn_hr_cnt")
    exact_duration = working_days(target_hours * 60, calendar, hpd * 60)
    duration = round(exact_duration)
    opens, milestone = kind == "TT_Mile", kind in ("TT_Mile", "TT_FinMile")
    if not milestone and duration == 0:
        if exact_duration > 0:
            duration = 1
            report.note(
                f"{task_id}: длительность < 1 раб. дня округлена до 1",
                code="DURATION_ROUNDED",
                object_id=task_id,
                action="approximated",
            )
        else:
            milestone = True
            report.note(
                f"{task_id}: работа нулевой длительности импортирована как веха",
                code="ZERO_DURATION_AS_MILESTONE",
                object_id=task_id,
                action="approximated",
            )
    elif not milestone:
        report.rounded(exact_duration, duration, label="длительность", object_id=task_id)
    if milestone:
        duration = 0
    status_code = row.get("status_code", "TK_NotStart")
    early, target, actual = (
        Moments(moment(row.get(f"{when}_start_date")), moment(row.get(f"{when}_end_date"), end=True))
        for when in ("early", "target", "act")
    )
    planned = Moments(early.start or target.start, early.finish or target.finish).settled(night)
    actual = actual.settled(night)
    if milestone:
        planned, actual = planned.event(opens=opens), actual.event(opens=opens)
        if any(actual):  # an actual date is all an event has, whatever the status says
            status_code = "TK_Complete"
    act_start, act_end = actual.days
    status = TaskStatus.PLANNED
    remaining = None
    if status_code == "TK_Complete":
        if act_start and act_end:
            status = TaskStatus.DONE
        else:
            report.note(
                f"{task_id}: статус «завершена» без фактических дат — оставлена плановой",
                code="STATUS_WITHOUT_DATES",
                object_id=task_id,
                action="approximated",
            )
    elif status_code == "TK_Active":
        if act_start:
            status = TaskStatus.IN_PROGRESS
            if row.get("remain_drtn_hr_cnt"):
                left_hours = _float(row.get("remain_drtn_hr_cnt"), field="remain_drtn_hr_cnt")
                exact_remaining = working_days(left_hours * 60, calendar, hpd * 60)
                remaining = max(0, round(exact_remaining))
                report.rounded(exact_remaining, remaining, label="остаток", object_id=task_id)
        else:
            report.note(
                f"{task_id}: статус «начата» без фактического старта — оставлена плановой",
                code="STATUS_WITHOUT_DATES",
                object_id=task_id,
                action="approximated",
            )
    approved = {
        TaskStatus.PLANNED: planned,
        TaskStatus.IN_PROGRESS: Moments(actual.start, planned.finish),
        TaskStatus.DONE: actual,
    }[status]
    undated = milestone and kind not in ("TT_Mile", "TT_FinMile")
    if undated and approved.finish is not None and is_morning(approved.finish):
        mornings.add(task_id)
    bounds: dict[str, Any] = {}
    for name in ("cstr_type", "cstr_type2"):
        ctype = row.get(name)
        if ctype and ctype not in _CONSTRAINT:
            report.note(
                f"{task_id}: ограничение {ctype} неизвестно — пропущено",
                code="CONSTRAINT_UNKNOWN",
                object_id=task_id,
                action="skipped",
            )
        elif ctype:
            bounds |= constrained(
                _CONSTRAINT[ctype],
                _date(row.get(name.replace("type", "date"))),
                named=ctype,
                task_id=task_id,
                status=status,
                held=planned.days[0],
                report=report,
                rules=rules,
            )
    percent = row.get("phys_complete_pct") or None
    wbs_id = (
        f"{code}.w{row['wbs_id']}" if row.get("wbs_id") and f"{code}.w{row['wbs_id']}" in known_wbs else None
    )
    return Task(
        id=task_id,
        project_id=code,
        wbs_id=wbs_id,
        name=row.get("task_name") or task_id,
        duration_wd=duration,
        kind=TaskKind.START_MILESTONE if opens else TaskKind.MILESTONE if milestone else TaskKind.WORK,
        demands=[] if milestone else demands,
        status=status,
        remaining_wd=remaining,
        percent_complete=stored_percent(
            status, number(percent, "XER phys_complete_pct") if percent else None
        ),
        actual_start=act_start if status is not TaskStatus.PLANNED else None,
        actual_finish=act_end if status is TaskStatus.DONE else None,
        planned_start=approved.days[0],
        planned_finish=approved.days[1],
        domain_attributes={"xer_task_id": row["task_id"], "xer_task_code": row.get("task_code", "")},
        **(approved.inside_a_day if duration else {}),
        **bounds,
    )


def _resources(
    tables: dict[str, Table], task_ids: dict[str, str], start: date | None, report: ImportReport
) -> tuple[list[Resource], dict[str, list[Demand]], dict[str, list[Units]]]:
    # Every shift of a resource has rates of its own; a day has as many units as its fullest shift.
    rates: dict[str, dict[str, list[tuple[date, float]]]] = defaultdict(lambda: defaultdict(list))
    for row in sorted(tables.get("RSRCRATE", []), key=lambda r: r.get("start_date", "")):
        if row.get("max_qty_per_hr"):
            share = _float(row["max_qty_per_hr"], 1.0, field="max_qty_per_hr")
            steps = rates[row["rsrc_id"]][row.get("shift_period_id", "")]
            steps.append((_date(row.get("start_date")) or date.min, share))
    resources: list[Resource] = []
    fewer_units: dict[str, list[Units]] = {}
    by_id: dict[str, Resource] = {}
    for row in tables.get("RSRC", []):
        name = row.get("rsrc_name") or row.get("rsrc_short_name") or row["rsrc_id"]
        rtype = row.get("rsrc_type", "RT_Labor")
        if rtype == "RT_Mat":
            report.note(
                f"ресурс {name}: материальный ресурс пропущен",
                code="MATERIAL_RESOURCE",
                object_id=name,
                action="skipped",
            )
            continue
        units, fewer = _units(list(rates[row["rsrc_id"]].values()), name, start, report)
        if fewer:
            fewer_units[f"xer.r{row['rsrc_id']}"] = fewer
        if rtype == "RT_Equip":
            kind = ResourceKind.EQUIPMENT
        else:
            kind = ResourceKind.GROUP if units > FTE_UNITS else ResourceKind.PERSON
        resource = Resource(
            id=f"xer.r{row['rsrc_id']}",
            kind=kind,
            code=row.get("rsrc_short_name") or name,
            name=name,
            capacity_units=units,
            units_per_piece=FTE_UNITS if kind is ResourceKind.EQUIPMENT else None,
        )
        resources.append(resource)
        by_id[row["rsrc_id"]] = resource
    # Hours of the work that has not started; a resource can be there for a part of them.
    length = {
        row["task_id"]: _float(row.get("target_drtn_hr_cnt"), field="target_drtn_hr_cnt")
        for row in tables["TASK"]
        if row.get("status_code", "TK_NotStart") == "TK_NotStart"
    }
    shorter: dict[str, list[tuple[str, float, float]]] = defaultdict(list)
    demands: dict[str, list[Demand]] = defaultdict(list)
    for row in tables.get("TASKRSRC", []):
        assigned, task_id = by_id.get(row.get("rsrc_id", "")), task_ids.get(row.get("task_id", ""))
        if assigned is None or task_id is None:
            continue
        share = _float(row.get("target_qty_per_hr"), 1.0, field="target_qty_per_hr")
        units = report.units(share, label=f"назначение «{assigned.name}»", object_id=task_id)
        if units > assigned.capacity_units:
            report.note(
                f"{task_id}: назначение «{assigned.name}» {units / FTE_UNITS:g} > доступного, ограничено",
                code="ASSIGNMENT_CLAMPED",
                object_id=task_id,
                action="clamped",
            )
            units = assigned.capacity_units
        demands[row["task_id"]].append(Demand(resource_id=assigned.id, units=units))
        work, whole = row.get("target_qty"), share * length.get(row["task_id"], 0.0)
        if work and (hours := _float(work, field="target_qty")) < 0.9 * whole:
            shorter[assigned.name].append((task_id, hours * 60, whole * 60))
    for name, assignments in shorter.items():
        report.shorter(name, assignments)
    return resources, demands, fewer_units


def _units(
    rates: list[list[tuple[date, float]]], name: str, start: date | None, report: ImportReport
) -> tuple[int, list[Units]]:
    """The most units of a resource from ``start`` on and the days that have fewer.

    A rate holds from its date until the next one; the first also holds before it, because the file
    says nothing about earlier days.
    """
    shares = dict.fromkeys(share for steps in rates for _, share in steps)
    units = {
        share: report.units(share, label="мощность", object_id=name) if share > 0 else 0 for share in shares
    }
    rows = []
    for steps in rates:
        for index, (first, share) in enumerate(steps):
            last = steps[index + 1][0] - ONE_DAY if index + 1 < len(steps) else date.max
            rows.append(Units(first if index else date.min, last, units[share]))
    if not rows:
        return FTE_UNITS, []
    most, fewer = supply(rows, start)
    return (most, fewer) if most else (FTE_UNITS, [Units(start or date.min, date.max, 0)])
