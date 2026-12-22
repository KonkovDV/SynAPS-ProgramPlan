"""Conflict and data-quality analysis BEFORE optimisation (requirement F3).

Works on the source plan exactly as imported (planned / baseline dates):

* overloads of people, skill pools, stands and labs (exact daily profile);
* contention: overloads that involve two or more OKR projects;
* overloads by work already started: it goes on from the status date without
  a break, so one such day means that no plan is possible;
* broken links: source dates that violate a dependency (typical after merging
  independent project files and adding cross-project links);
* deadline risk: CPM with all relation types and lags, no resources - negative
  float means the deadline is impossible whatever the resources; low float plus
  upstream overloads marks a milestone at risk.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum

from synaps_programplan.calendar import DayCounter, WorkdayAxis, started_work_left
from synaps_programplan.capacity import Load, overloads
from synaps_programplan.compiler import (
    booking_table,
    daily_availability,
    ordinals,
    overfilled_by_started_work,
    program_calendar,
)
from synaps_programplan.cpm import cpm
from synaps_programplan.model import (
    DependencyType,
    OKRProgram,
    Task,
    TaskStatus,
    counted_links,
    event_day,
    is_morning,
)
from synaps_programplan.quality import QualityIssue, quality_issues
from synaps_programplan.wording import (
    LINK_WORDS,
    Names,
    joined,
    plural,
    resource_load,
    said_range,
    skill_load,
    started_overload,
)


class ConflictKind(StrEnum):
    STARTED_OVERLOAD = "STARTED_OVERLOAD"
    OVERLOAD = "OVERLOAD"
    SHARED_CONTENTION = "SHARED_CONTENTION"
    SKILL_POOL_OVERLOAD = "SKILL_POOL_OVERLOAD"
    LINK_BROKEN = "LINK_BROKEN"
    DEADLINE_IMPOSSIBLE = "DEADLINE_IMPOSSIBLE"
    DEADLINE_AT_RISK = "DEADLINE_AT_RISK"
    DEADLINE_MISSED_IN_SOURCE = "DEADLINE_MISSED_IN_SOURCE"


@dataclass
class Conflict:
    kind: ConflictKind
    message: str
    tasks: list[str] = field(default_factory=list)
    projects: list[str] = field(default_factory=list)
    resource_id: str | None = None
    start: date | None = None
    end: date | None = None
    peak_units: int | None = None
    available_units: int | None = None
    severity: str = "high"

    def as_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind.value,
            "message": self.message,
            "tasks": self.tasks,
            "projects": self.projects,
            "resource_id": self.resource_id,
            "start": self.start.isoformat() if self.start else None,
            "end": self.end.isoformat() if self.end else None,
            "peak_units": self.peak_units,
            "available_units": self.available_units,
            "severity": self.severity,
        }


@dataclass
class Analysis:
    conflicts: list[Conflict]
    quality: list[QualityIssue]
    cpm_finish: date | None
    critical_tasks: list[str]
    milestone_risk: dict[str, str]

    def summary(self) -> dict[str, int]:
        counts: dict[str, int] = defaultdict(int)
        for conflict in self.conflicts:
            counts[conflict.kind.value] += 1
        return dict(counts)


def _source_positions(program: OKRProgram, counter: DayCounter) -> dict[str, tuple[int, int]]:
    """Active tasks in the source plan, in working days from the status date: a day before it is below 0.

    That plan may have one task end at noon and the next one begin then. Both moments count as the same
    end of the day, so what follows by the hour follows by the day as well.
    """
    refs = program.reference_dates()
    accepted = program.baseline.task_dates if program.baseline is not None else {}
    base = counter.ordinal_on_or_after(program.program.planning_start)
    out: dict[str, tuple[int, int]] = {}
    for task in program.tasks:
        if task.status is TaskStatus.DONE or task.id not in refs:
            continue
        start, finish = refs[task.id]
        begin, end = ordinals(counter, task, start, finish)
        # An accepted plan has whole days, whatever file the program came from.
        first, last = (None, None) if task.id in accepted else (task.starts_at, task.ends_at)
        if first is not None and first.date() == start and not is_morning(first):
            begin = counter.boundary_after(max(start, counter.origin))
        if last is not None and last.date() == finish and is_morning(last):
            end = max(begin, counter.ordinal_on_or_after(max(finish, counter.origin)))
        out[task.id] = (begin - base, end - base)
    return out


def analyze(program: OKRProgram) -> Analysis:
    calendar = program_calendar(program)
    axis = WorkdayAxis.build(calendar, program.program.planning_start, program.program.horizon_end)
    positions = _source_positions(program, DayCounter(calendar))
    conflicts = started_overloads(program)
    conflicts.extend(_overloads(program, axis, positions))
    conflicts.extend(_broken_links(program, positions))
    risk_conflicts, cpm_finish, critical, risk = _deadline_risk(program, axis, conflicts)
    conflicts.extend(risk_conflicts)
    return Analysis(
        conflicts=conflicts,
        quality=quality_issues(program, calendar, axis),
        cpm_finish=cpm_finish,
        critical_tasks=critical,
        milestone_risk=risk,
    )


def started_overloads(program: OKRProgram) -> list[Conflict]:
    """The days on which the work under way alone takes more of a resource than there is.

    Its start is a fact and it is not interrupted, so no plan can move it out of the way.
    """
    tasks = {task.id: task for task in program.tasks}
    left = {task_id: rest for task_id, (_, rest) in _started_spans(program, tasks).items()}
    if not left:
        return []
    calendar, planning = program_calendar(program), program.program
    axis = WorkdayAxis.build(calendar, planning.planning_start, planning.horizon_end)
    counter = DayCounter(calendar)
    base = counter.ordinal_on_or_after(planning.planning_start)
    table = booking_table(program, {}, daily_availability(program, axis, counter, base))
    names = Names(program)
    return [
        Conflict(
            kind=ConflictKind.STARTED_OVERLOAD,
            message=started_overload(
                names,
                key,
                over.peak_units,
                over.available,
                axis.start_date(over.start),
                axis.finish_date(over.start, over.end),
                over.end - over.start,
                list(over.refs),
            )
            + ", поэтому план не строится",
            tasks=list(over.refs),
            projects=sorted({tasks[ref].project_id for ref in over.refs}),
            resource_id=key.removeprefix("res:"),
            start=axis.start_date(over.start),
            end=axis.finish_date(over.start, over.end),
            peak_units=over.peak_units,
            available_units=over.available,
        )
        for key, over in overfilled_by_started_work(tasks, left, table)
    ]


def _overloads(
    program: OKRProgram, axis: WorkdayAxis, positions: dict[str, tuple[int, int]]
) -> list[Conflict]:
    counter = DayCounter(program_calendar(program))
    base = counter.ordinal_on_or_after(program.program.planning_start)
    availability = daily_availability(program, axis, counter, base)
    tasks = {task.id: task for task in program.tasks}
    loads: dict[str, list[Load]] = defaultdict(list)
    skill_loads: dict[str, list[Load]] = defaultdict(list)
    for task_id, (start, end) in positions.items():
        if start == end:
            continue
        for demand in tasks[task_id].demands_for(_default_mode(tasks[task_id])):
            row = Load(start=start, end=end, units=demand.units, ref=task_id)
            if demand.resource_id is not None:
                loads[demand.resource_id].append(row)
            elif demand.skill_id is not None:
                skill_loads[demand.skill_id].append(row)
    out: list[Conflict] = []
    names = Names(program)
    for resource_id, rows in loads.items():
        for excess in overloads(rows, availability[resource_id], 0):
            projects = sorted({tasks[ref].project_id for ref in excess.refs})
            shared = len(projects) > 1
            kind = ConflictKind.SHARED_CONTENTION if shared else ConflictKind.OVERLOAD
            load = resource_load(names, resource_id, excess.peak_units, excess.available)
            contest = f"; конкурируют {joined([names.project(p) for p in projects])}" if shared else ""
            out.append(
                Conflict(
                    kind=kind,
                    message=f"{load} ({_span(axis, excess.start, excess.end)}){contest}",
                    tasks=list(excess.refs),
                    projects=projects,
                    resource_id=resource_id,
                    start=axis.start_date(excess.start),
                    end=axis.finish_date(excess.start, excess.end),
                    peak_units=excess.peak_units,
                    available_units=excess.available,
                )
            )
    for skill_id, rows in skill_loads.items():
        members = [r for r in program.resources if skill_id in r.skills]
        pool = [sum(availability[m.id][day] for m in members) for day in range(len(axis))]
        for excess in overloads(rows, pool, 0):
            projects = sorted({tasks[ref].project_id for ref in excess.refs})
            out.append(
                Conflict(
                    kind=ConflictKind.SKILL_POOL_OVERLOAD,
                    message=(
                        f"{skill_load(names, skill_id, excess.peak_units, excess.available)} "
                        f"({_span(axis, excess.start, excess.end)})"
                    ),
                    tasks=list(excess.refs),
                    projects=projects,
                    resource_id=f"skill:{skill_id}",
                    start=axis.start_date(excess.start),
                    end=axis.finish_date(excess.start, excess.end),
                    peak_units=excess.peak_units,
                    available_units=excess.available,
                    severity="high" if len(projects) > 1 else "medium",
                )
            )
    return out


def _default_mode(task: Task) -> str | None:
    """The mode a source plan is read with: the first shortest, the one ``duration_wd`` names."""
    if not task.modes:
        return None
    return min(task.modes, key=lambda mode: mode.duration_wd).code


def _span(axis: WorkdayAxis, start: int, end: int) -> str:
    days = said_range(axis.start_date(start), axis.finish_date(start, end))
    return f"{days}, {end - start}\u00a0р.д."  # no line break between the number and the unit


def _broken_links(program: OKRProgram, positions: dict[str, tuple[int, int]]) -> list[Conflict]:
    tasks = {task.id: task for task in program.tasks}
    names = Names(program)
    out: list[Conflict] = []
    for edge in program.dependencies:
        src = positions.get(edge.src_task_id)
        dst = positions.get(edge.dst_task_id)
        if src is None or dst is None or not edge.hard:
            continue
        src_value = src[1] if edge.type in (DependencyType.FS, DependencyType.FF) else src[0]
        dst_value = dst[1] if edge.type in (DependencyType.FF, DependencyType.SF) else dst[0]
        delta = dst_value - src_value
        # To the tool the plan came from the evening of a day and the next morning are one moment,
        # so it may date a milestone by either of them (``event_day``).
        day = event_day(edge, tasks[edge.src_task_id], tasks[edge.dst_task_id])
        short = edge.lag_wd - delta
        over = 0 if edge.max_lag_wd is None else delta - day - edge.max_lag_wd
        if short > 0 or over > 0:
            projects = sorted({tasks[edge.src_task_id].project_id, tasks[edge.dst_task_id].project_id})
            gap = f"не хватает {short} р.д." if short > 0 else f"максимальный лаг превышен на {over} р.д."
            out.append(
                Conflict(
                    kind=ConflictKind.LINK_BROKEN,
                    message=(
                        f"Связь «{LINK_WORDS[edge.type.value]}» {names.task(edge.src_task_id)} → "
                        f"{names.task(edge.dst_task_id)} нарушена в исходных планах: {gap}"
                    ),
                    tasks=[edge.src_task_id, edge.dst_task_id],
                    projects=projects,
                    severity="high" if len(projects) > 1 else "medium",
                )
            )
    return out


@dataclass(frozen=True)
class CpmInputs:
    """Open work as the critical path method sees it at the status date."""

    tasks: dict[str, Task]
    durations: dict[str, int]
    lower: dict[str, int]
    constraints: list[tuple[str, str, int]]
    # Hard finish bounds: the task's own and the directive deadline of its OKR.
    upper: dict[str, int]
    started: frozenset[str]
    # Milestones on the morning of their day.
    opens: frozenset[str]


def cpm_inputs(program: OKRProgram, axis: WorkdayAxis) -> CpmInputs:
    """Durations, bounds and links of the work not yet done, on the axis from the status date."""
    tasks = {task.id: task for task in program.tasks if task.status is not TaskStatus.DONE}
    durations = {task_id: task.duration_wd for task_id, task in tasks.items()}
    lower = {task_id: int(task.closes_day) for task_id, task in tasks.items()}
    for task_id, task in tasks.items():
        if task.earliest_start is not None:
            earliest = axis.index_on_or_after(task.earliest_start) + task.closes_day
            lower[task_id] = max(lower[task_id], earliest)
    started = _started_spans(program, tasks)
    for task_id, (elapsed, left) in started.items():
        # Started work as the compiler schedules it: begun ``elapsed`` working
        # days ago, ``left`` of them still to go (not its full duration from today).
        lower[task_id] = -elapsed
        durations[task_id] = elapsed + left
    _finished_link_bounds(program, tasks, lower, set(started))
    constraints = start_constraints(program, tasks, durations, set(started))
    upper: dict[str, int] = {}
    projects = {project.id: project for project in program.projects}
    for task_id, task in tasks.items():
        bounds = [b for b in (task.hard_finish, projects[task.project_id].deadline) if b is not None]
        if bounds:
            upper[task_id] = axis.boundary_after(min(bounds)) - task.opens_day
    opens = frozenset(task_id for task_id, task in tasks.items() if task.opens_day)
    return CpmInputs(tasks, durations, lower, constraints, upper, frozenset(started), opens)


def _deadline_risk(
    program: OKRProgram, axis: WorkdayAxis, conflicts: list[Conflict]
) -> tuple[list[Conflict], date | None, list[str], dict[str, str]]:
    inputs = cpm_inputs(program, axis)
    tasks, durations, constraints, upper = inputs.tasks, inputs.durations, inputs.constraints, inputs.upper
    projects = {project.id: project for project in program.projects}
    result = cpm(durations, constraints, inputs.lower, upper_end=upper, opens=inputs.opens)
    overloaded = {ref for conflict in conflicts if conflict.peak_units for ref in conflict.tasks}
    preds: dict[str, set[str]] = defaultdict(set)
    for src, dst, _ in constraints:
        preds[dst].add(src)
    out: list[Conflict] = []
    risk: dict[str, str] = {}
    refs = program.reference_dates()
    names = Names(program)
    for task_id in sorted(upper):
        task = tasks[task_id]
        slack = result.total_float[task_id]
        upstream = _ancestors(task_id, preds)
        hot = sorted(upstream & overloaded)
        bound = min(b for b in (task.hard_finish, projects[task.project_id].deadline) if b is not None)
        if slack < 0:
            risk[task_id] = "impossible"
            out.append(
                Conflict(
                    kind=ConflictKind.DEADLINE_IMPOSSIBLE,
                    tasks=[task_id],
                    projects=[task.project_id],
                    message=f"Срок {bound:%d.%m.%Y} для {names.task(task_id)} недостижим даже без учёта "
                    f"ресурсов: по критическому пути не хватает {-slack} р.д.",
                )
            )
        elif hot and slack < 20:
            risk[task_id] = "high"
            out.append(
                Conflict(
                    kind=ConflictKind.DEADLINE_AT_RISK,
                    tasks=[task_id, *hot[:10]],
                    projects=[task.project_id],
                    severity="medium",
                    message=f"{names.task(task_id)}: резерв {slack} р.д. до срока {bound:%d.%m.%Y}, "
                    f"а {len(hot)} "
                    + plural(
                        len(hot),
                        "предшествующая работа попадает",
                        "предшествующие работы попадают",
                        "предшествующих работ попадают",
                    )
                    + " в перегрузки",
                )
            )
        else:
            risk[task_id] = "low" if slack >= 20 else "medium"
        source = refs.get(task_id)
        if source is not None and source[1] > bound:
            out.append(
                Conflict(
                    kind=ConflictKind.DEADLINE_MISSED_IN_SOURCE,
                    tasks=[task_id],
                    projects=[task.project_id],
                    message=f"В исходном плане {names.task(task_id)} завершается {source[1]:%d.%m.%Y}, "
                    f"позже срока {bound:%d.%m.%Y}",
                )
            )
    finish = axis.event_date(min(result.finish, len(axis))) if tasks else None
    critical = sorted(t for t in result.critical if durations[t] > 0)
    return out, finish, critical, risk


def _finished_link_bounds(
    program: OKRProgram, tasks: dict[str, Task], lower: dict[str, int], started: set[str]
) -> None:
    """Links from finished work raise the earliest start of open work, as in the compiler.

    The finished task is not in the network any more, so its end (or start) is a
    fixed point before the status date and a link from it is a lower bound on
    its successor (``compiler._apply_fixed_bound``). Work already started keeps
    its actual start, so a link into its start is history.
    """
    counter = DayCounter(program_calendar(program))
    base = counter.ordinal_on_or_after(program.program.planning_start)
    finished = {task.id: task for task in program.tasks if task.status is TaskStatus.DONE}
    for edge in counted_links(program):
        source = finished.get(edge.src_task_id)
        target = tasks.get(edge.dst_task_id)
        if not edge.hard or source is None or target is None or edge.dst_task_id in started:
            continue
        assert source.actual_start is not None and source.actual_finish is not None
        start, end = ordinals(counter, source, source.actual_start, source.actual_finish)
        value = end if edge.type in (DependencyType.FS, DependencyType.FF) else start
        bound = value - base + edge.lag_wd
        if edge.type in (DependencyType.FF, DependencyType.SF):
            bound -= target.duration_wd
        lower[target.id] = max(lower[target.id], bound)


def _started_spans(program: OKRProgram, tasks: dict[str, Task]) -> dict[str, tuple[int, int]]:
    """Started task -> (working days since its actual start, working days left) at the status date."""
    counter = DayCounter(program_calendar(program))
    base = counter.ordinal_on_or_after(program.program.planning_start)
    out: dict[str, tuple[int, int]] = {}
    for task_id, task in tasks.items():
        if task.status is not TaskStatus.IN_PROGRESS or task.actual_start is None:
            continue
        actual = max(task.actual_start, counter.origin)
        elapsed = max(0, base - counter.ordinal_on_or_after(actual))
        out[task_id] = (
            elapsed,
            started_work_left(counter, base, actual, task.duration_wd, task.remaining_wd),
        )
    return out


def start_constraints(
    program: OKRProgram, tasks: dict[str, Task], durations: dict[str, int], started: set[str]
) -> list[tuple[str, str, int]]:
    """Hard links among open tasks as ``start(dst) - start(src) >= w``.

    The start of started work is history: a link that would move it is left
    out (the compiler does the same), a link to its finish is kept.
    """
    out: list[tuple[str, str, int]] = []
    for edge in counted_links(program):
        src, dst = edge.src_task_id, edge.dst_task_id
        if not edge.hard or src not in tasks or dst not in tasks:
            continue
        if dst in started and edge.type in (DependencyType.FS, DependencyType.SS):
            continue
        offset = anchor_offset(edge.type, durations[src], durations[dst])
        out.append((src, dst, offset + edge.lag_wd))
        if edge.max_lag_wd is not None:
            out.append((dst, src, -(offset + edge.max_lag_wd)))
    return out


def anchor_offset(kind: DependencyType, d_src: int, d_dst: int) -> int:
    """``start(dst) - start(src)`` implied by a zero-lag link (``model.difference_constraints``)."""
    return {
        DependencyType.FS: d_src,
        DependencyType.SS: 0,
        DependencyType.FF: d_src - d_dst,
        DependencyType.SF: -d_dst,
    }[kind]


def _ancestors(node: str, preds: dict[str, set[str]]) -> set[str]:
    seen: set[str] = set()
    stack = list(preds.get(node, ()))
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        stack.extend(preds.get(current, ()))
    return seen
