"""Independent domain checker.

Judges a dated plan against the ORIGINAL ``OKRProgram`` - not against the
compiled kernel problem - and imports neither the compiler nor any solver.
Every date is re-derived from the calendars, so a decoding bug in the adapter
shows up here as a violation instead of being certified.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date

from synaps_programplan.calendar import DayCounter, WorkCalendar, reference_anchor, started_work_left
from synaps_programplan.capacity import Load, overloads
from synaps_programplan.model import (
    DependencyType,
    OKRProgram,
    Task,
    TaskStatus,
    event_day,
    okr_finishes,
    own_dates,
    required_changeover,
    skill_pool_conflicts,
)
from synaps_programplan.result import Severity, TaskPlan, Violation

HARD = Severity.HARD


class _Ctx:
    def __init__(self, program: OKRProgram) -> None:
        self.program = program
        cal = next(c for c in program.calendars if c.id == program.program.calendar_id)
        self.calendar = WorkCalendar.from_model(cal)
        self.counter = DayCounter(self.calendar)
        self.tasks = {task.id: task for task in program.tasks}
        self.projects = {project.id: project for project in program.projects}
        self.planning_start = program.program.planning_start
        self.base = self.counter.ordinal_on_or_after(self.planning_start)
        self.refs = program.reference_dates()
        self.own_dates = own_dates(program)

    def start_anchor(self, task: Task, row: TaskPlan) -> int:
        """Where links to and from the start count: the morning of its day.

        A milestone at the end of its day has no other moment, and one under way began on a morning.
        """
        if task.closes_day and task.status is not TaskStatus.IN_PROGRESS:
            return self.counter.boundary_after(row.finish)
        return self.counter.ordinal_on_or_after(row.start)

    def end_anchor(self, task: Task, row: TaskPlan) -> int:
        """Where links to and from the end count: the evening of its day, or the morning it opens."""
        if task.opens_day:
            return self.counter.ordinal_on_or_after(row.start)
        return self.counter.boundary_after(row.finish)


def check_plan(program: OKRProgram, plan: list[TaskPlan]) -> list[Violation]:
    ctx = _Ctx(program)
    violations: list[Violation] = []
    rows = _identity(ctx, plan, violations)
    for task_id, row in rows.items():
        _check_task(ctx, ctx.tasks[task_id], row, violations)
    _check_okr_dates(ctx, rows, violations)
    _check_dependencies(ctx, rows, violations)
    leads = _check_changeover(ctx, rows, violations)
    _check_capacity(ctx, rows, violations, leads)
    _check_skills(ctx, rows, violations, leads)
    _check_readiness(ctx, rows, violations)
    return violations


def _check_readiness(ctx: _Ctx, rows: dict[str, TaskPlan], out: list[Violation]) -> None:
    """A critical element should not reach a readiness level before a lower one.

    A warning, not a hard violation: the order is the planner's to set with links,
    and a plan that breaks it is still a plan that meets every constraint given.
    """
    levels: dict[str, dict[int, tuple[date, list[str]]]] = {}
    for task_id in sorted(rows):
        task = ctx.tasks[task_id]
        if task.critical_element is None or task.trl_level is None:
            continue
        finish = rows[task_id].finish
        known = levels.setdefault(task.critical_element, {})
        when, ids = known.get(task.trl_level, (finish, []))
        known[task.trl_level] = (max(when, finish), [*ids, task_id])
    for element in sorted(levels):
        latest: tuple[date, int, list[str]] | None = None
        for level in sorted(levels[element]):
            when, ids = levels[element][level]
            if latest is not None and when < latest[0]:
                out.append(
                    Violation(
                        code="READINESS_ORDER",
                        severity=Severity.WARNING,
                        message=f"critical element {element}: level {level} is reached on {when}, "
                        f"before level {latest[1]} on {latest[0]}",
                        task_ids=sorted({*ids, *latest[2]}),
                        details={"element": element, "level": level, "lower_level": latest[1]},
                    )
                )
            if latest is None or when > latest[0]:
                latest = (when, level, ids)


def _identity(ctx: _Ctx, plan: list[TaskPlan], out: list[Violation]) -> dict[str, TaskPlan]:
    rows: dict[str, TaskPlan] = {}
    for row in plan:
        if row.task_id not in ctx.tasks:
            out.append(
                Violation(
                    code="UNKNOWN_TASK",
                    severity=HARD,
                    message=f"plan has unknown task {row.task_id}",
                    task_ids=[row.task_id],
                )
            )
            continue
        if row.task_id in rows:
            out.append(
                Violation(
                    code="DUPLICATE_TASK",
                    severity=HARD,
                    message=f"task {row.task_id} planned twice",
                    task_ids=[row.task_id],
                )
            )
        rows[row.task_id] = row
    for task_id in ctx.tasks:
        if task_id not in rows:
            out.append(
                Violation(
                    code="MISSING_TASK",
                    severity=HARD,
                    message=f"task {task_id} is not planned",
                    task_ids=[task_id],
                )
            )
    return rows


def _check_task(ctx: _Ctx, task: Task, row: TaskPlan, out: list[Violation]) -> None:
    ids = [task.id]
    if task.status is TaskStatus.DONE:
        if row.start != task.actual_start or row.finish != task.actual_finish:
            out.append(
                Violation(
                    code="DONE_MOVED",
                    severity=HARD,
                    message=f"completed task {task.id} must keep its actual dates",
                    task_ids=ids,
                )
            )
        return
    if task.status is TaskStatus.IN_PROGRESS and row.start != task.actual_start:
        out.append(
            Violation(
                code="STARTED_MOVED",
                severity=HARD,
                message=f"started task {task.id} must keep actual_start",
                task_ids=ids,
            )
        )
    if task.status is TaskStatus.IN_PROGRESS and row.finish < ctx.planning_start:
        out.append(
            Violation(
                code="FORECAST_BEFORE_STATUS",
                severity=HARD,
                message=f"task {task.id} forecast finish {row.finish} is before the status date",
                task_ids=ids,
            )
        )
    # The start of started work is its actual start: history, held to it above. Work begun on a
    # weekend or a holiday (a working day in the source plan's calendar) is not a broken calendar.
    started = task.status is TaskStatus.IN_PROGRESS
    if task.duration_wd > 0 and not started and not ctx.calendar.is_workday(row.start):
        out.append(
            Violation(
                code="CALENDAR_BROKEN",
                severity=HARD,
                message=f"task {task.id} starts on a non-working day {row.start}",
                task_ids=ids,
            )
        )
    if not ctx.calendar.is_workday(row.finish):
        out.append(
            Violation(
                code="CALENDAR_BROKEN",
                severity=HARD,
                message=f"task {task.id} finishes on a non-working day {row.finish}",
                task_ids=ids,
            )
        )
    end = ctx.end_anchor(task, row)
    if task.status is TaskStatus.IN_PROGRESS:
        # The remaining work the compiler schedules: given, or the duration
        # less the working days elapsed since the actual start.
        left = started_work_left(
            ctx.counter,
            ctx.base,
            task.actual_start or ctx.planning_start,
            task.duration_wd,
            task.remaining_wd,
        )
        if end - ctx.base != left:
            out.append(
                Violation(
                    code="DURATION_MISMATCH",
                    severity=HARD,
                    message=f"task {task.id} remaining work is {end - ctx.base} wd, expected {left}",
                    task_ids=ids,
                )
            )
    else:
        start = ctx.start_anchor(task, row)
        expected = task.duration_wd
        if task.modes:
            chosen = next((mode for mode in task.modes if mode.code == row.mode_code), None)
            if chosen is None:
                out.append(
                    Violation(
                        code="MODE_UNKNOWN",
                        severity=HARD,
                        message=f"task {task.id} has no mode {row.mode_code!r}",
                        task_ids=ids,
                    )
                )
            else:
                expected = chosen.duration_wd
                got = sorted(row.demand_ids)
                want = sorted(demand.resource_id or demand.skill_id or "" for demand in chosen.demands)
                if got != want:
                    out.append(
                        Violation(
                            code="MODE_DEMAND",
                            severity=HARD,
                            message=f"task {task.id} mode {chosen.code} demands {want}, plan lists {got}",
                            task_ids=ids,
                        )
                    )
        if end - start != expected:
            out.append(
                Violation(
                    code="DURATION_MISMATCH",
                    severity=HARD,
                    message=f"task {task.id} spans {end - start} wd, expected {expected}",
                    task_ids=ids,
                )
            )
        if task.duration_wd == 0 and row.start != row.finish:
            out.append(
                Violation(
                    code="DURATION_MISMATCH",
                    severity=HARD,
                    message=f"milestone {task.id} is one event, not a span from {row.start} to {row.finish}",
                    task_ids=ids,
                )
            )
        earliest_ok = start >= ctx.base + (1 if task.closes_day else 0)
        if not earliest_ok or row.start < ctx.planning_start:
            out.append(
                Violation(
                    code="HORIZON_BROKEN",
                    severity=HARD,
                    message=f"task {task.id} starts before the status date",
                    task_ids=ids,
                )
            )
        if task.earliest_start is not None and _start_date(task, row) < task.earliest_start:
            out.append(
                Violation(
                    code="WINDOW_BROKEN",
                    severity=HARD,
                    message=f"task {task.id} starts before earliest_start {task.earliest_start}",
                    task_ids=ids,
                )
            )
        _check_reference(ctx, task, row, start, out)
    if row.finish > ctx.program.program.horizon_end:
        out.append(
            Violation(
                code="HORIZON_BROKEN",
                severity=HARD,
                message=f"task {task.id} finishes after the program horizon",
                task_ids=ids,
            )
        )
    project = ctx.projects[task.project_id]
    for label, bound in (("deadline", task.hard_finish), ("project deadline", project.deadline)):
        if bound is not None and row.finish > bound:
            out.append(
                Violation(
                    code="DEADLINE_MISSED",
                    severity=HARD,
                    message=f"task {task.id} finishes {row.finish} after its {label} {bound}",
                    task_ids=ids,
                    details={"bound": bound.isoformat()},
                )
            )
    planned = ctx.own_dates.get(task.id)
    if planned is not None and row.finish > planned:
        late = ctx.counter.boundary_after(row.finish) - ctx.counter.boundary_after(planned)
        out.append(
            Violation(
                code="DUE_MISSED",
                severity=Severity.KPI,
                message=f"task {task.id} is {late} wd past its due date {planned}",
                task_ids=ids,
                details={"late_wd": late},
            )
        )


def _check_okr_dates(ctx: _Ctx, rows: dict[str, TaskPlan], out: list[Violation]) -> None:
    """The planned date of an OKR against the work it ends with in this plan: one OKR, one finding."""
    finishes = {task_id: row.finish for task_id, row in rows.items()}
    for okr in okr_finishes(ctx.program):
        last = okr.last(finishes)
        if okr.due is None or last is None or finishes[last] <= okr.due:
            continue
        if ctx.tasks[last].status is TaskStatus.DONE:
            continue  # history: the lateness stays in the figures, there is nothing left to do about it
        late = ctx.counter.boundary_after(finishes[last]) - ctx.counter.boundary_after(okr.due)
        out.append(
            Violation(
                code="DUE_MISSED",
                severity=Severity.KPI,
                message=f"task {last} is {late} wd past the due date {okr.due} of its OKR",
                task_ids=[last],
                details={"late_wd": late, "project_id": okr.project_id},
            )
        )


def _start_date(task: Task, row: TaskPlan) -> date:
    return row.finish if task.duration_wd == 0 else row.start


def _check_reference(ctx: _Ctx, task: Task, row: TaskPlan, start: int, out: list[Violation]) -> None:
    reference = ctx.refs.get(task.id) if _needs_reference(ctx, task) else None
    if reference is None:
        return
    ref_start, ref_finish = reference
    ids = [task.id]
    # The working day the approved dates stand for, as the compiler reads them:
    # an approved date on a weekend or a holiday is not a move.
    ref = reference_anchor(ctx.counter, ref_start, ref_finish, task.closes_day)
    frozen = ctx.program.freeze.freeze_until is not None and ref_start < ctx.program.freeze.freeze_until
    if (task.pinned and ctx.program.freeze.freeze_pinned) or frozen:
        if start != ref:
            code = "PINNED_MOVED" if task.pinned else "FROZEN_MOVED"
            out.append(
                Violation(
                    code=code,
                    severity=HARD,
                    message=f"task {task.id} moved from its fixed date",
                    task_ids=ids,
                )
            )
        return
    if task.shift_limit_wd is not None and abs(start - ref) > task.shift_limit_wd:
        out.append(
            Violation(
                code="SHIFT_LIMIT_EXCEEDED",
                severity=HARD,
                message=f"task {task.id} moved {start - ref} wd (limit {task.shift_limit_wd})",
                task_ids=ids,
                details={"shift_wd": start - ref},
            )
        )


def _needs_reference(ctx: _Ctx, task: Task) -> bool:
    return task.pinned or task.shift_limit_wd is not None or ctx.program.freeze.freeze_until is not None


def _check_dependencies(ctx: _Ctx, rows: dict[str, TaskPlan], out: list[Violation]) -> None:
    for edge in ctx.program.dependencies:
        src_row = rows.get(edge.src_task_id)
        dst_row = rows.get(edge.dst_task_id)
        if src_row is None or dst_row is None:
            continue
        src, dst = ctx.tasks[edge.src_task_id], ctx.tasks[edge.dst_task_id]
        if dst.status is TaskStatus.DONE:
            continue
        dst_end = edge.type in (DependencyType.FF, DependencyType.SF)
        if dst.status is TaskStatus.IN_PROGRESS and not dst_end:
            continue
        src_value = (
            ctx.end_anchor(src, src_row)
            if edge.type in (DependencyType.FS, DependencyType.FF)
            else ctx.start_anchor(src, src_row)
        )
        dst_value = ctx.end_anchor(dst, dst_row) if dst_end else ctx.start_anchor(dst, dst_row)
        delta = dst_value - src_value - event_day(edge, src, dst)
        severity = HARD if edge.hard else Severity.WARNING
        ids = [edge.src_task_id, edge.dst_task_id]
        if delta < edge.lag_wd:
            out.append(
                Violation(
                    code=f"PRECEDENCE_{edge.type.value}_BROKEN",
                    severity=severity,
                    message=f"{edge.type.value} {edge.src_task_id} -> {edge.dst_task_id}: "
                    f"gap {delta} wd < lag {edge.lag_wd}",
                    task_ids=ids,
                )
            )
        if edge.max_lag_wd is not None and delta > edge.max_lag_wd:
            out.append(
                Violation(
                    code="MAX_LAG_BROKEN",
                    severity=severity,
                    message=f"{edge.type.value} {edge.src_task_id} -> {edge.dst_task_id}: "
                    f"gap {delta} wd > max lag {edge.max_lag_wd}",
                    task_ids=ids,
                )
            )


def _occupancy(ctx: _Ctx, task: Task, row: TaskPlan) -> tuple[int, int] | None:
    if task.status is TaskStatus.DONE or task.duration_wd == 0:
        return None
    start = ctx.base if task.status is TaskStatus.IN_PROGRESS else ctx.counter.ordinal_on_or_after(row.start)
    end = ctx.end_anchor(task, row)
    return (start, end) if end > start else None


def _check_changeover(
    ctx: _Ctx, rows: dict[str, TaskPlan], out: list[Violation]
) -> dict[str, tuple[int, int]]:
    """A stand with a changeover matrix runs one job at a time, as the kernel runs it.

    Each job starts after the job that ends last before it, plus the changeover
    from that job's state to its own; that gap is not work. Two jobs at once are
    a gap below zero, whatever the capacity of the stand and whatever their
    states. A task of zero duration takes no stand and stands in nobody's way.

    Returns the changeover of each job that has one, ``[start - changeover, start)``
    in working-day ordinals: the kernel books every resource of the job over it
    (the stand, its people), so the capacity checks count it as well.
    """
    leads: dict[str, tuple[int, int]] = {}
    if not ctx.program.changeovers:
        return leads
    states = {row.id: row for row in ctx.program.stand_states}
    stands = {row.resource_id for row in ctx.program.changeovers}
    groups: dict[str, list[tuple[Task, int, int]]] = defaultdict(list)
    for task_id, row in rows.items():
        task = ctx.tasks[task_id]
        named = states.get(task.stand_state_id or "")
        if named is None or named.resource_id not in stands or task.status is TaskStatus.DONE:
            continue
        if task.duration_wd == 0:
            continue
        groups[named.resource_id].append((task, ctx.start_anchor(task, row), ctx.end_anchor(task, row)))
    for resource_id, items in groups.items():
        items.sort(key=lambda item: (item[1], item[0].id))
        last, last_end = items[0][0], items[0][2]
        reported: set[tuple[str, str]] = set()
        for task, start, end in items[1:]:
            required = required_changeover(
                ctx.program, resource_id, last.stand_state_id or "", task.stand_state_id or ""
            )
            if required > 0 and task.status is not TaskStatus.IN_PROGRESS:
                leads[task.id] = (start - required, start)
            if start - last_end < required:
                out.append(
                    Violation(
                        code="CHANGEOVER_SHORT",
                        severity=HARD,
                        message=(
                            f"stand {resource_id} needs {required} wd between "
                            f"{last.id} and {task.id}, gap is {start - last_end}"
                        ),
                        task_ids=[last.id, task.id],
                        resource_id=resource_id,
                    )
                )
            if required > 0:
                for other, other_start, other_end in items:
                    pair = (last.id, other.id)
                    if (
                        other is last
                        or pair in reported
                        or other_end <= last_end
                        or other_start >= last_end + required
                    ):
                        continue
                    reported.add(pair)
                    out.append(
                        Violation(
                            code="CHANGEOVER_OVERLAP",
                            severity=HARD,
                            message=f"changeover on {resource_id} after {last.id} overlaps work {other.id}",
                            task_ids=[last.id, other.id],
                            resource_id=resource_id,
                        )
                    )
            if end >= last_end:
                last, last_end = task, end
    return leads


def _check_capacity(
    ctx: _Ctx, rows: dict[str, TaskPlan], out: list[Violation], leads: dict[str, tuple[int, int]]
) -> None:
    loads: dict[str, list[Load]] = defaultdict(list)
    hi = ctx.base
    for task_id, row in rows.items():
        task = ctx.tasks[task_id]
        span = _occupancy(ctx, task, row)
        if span is None:
            continue
        hi = max(hi, span[1])
        spans = [span, leads[task_id]] if task_id in leads else [span]
        for demand in task.demands_for(row.mode_code):
            resource_id = demand.resource_id or row.bound.get(demand.skill_id or "")
            if resource_id is None:
                continue
            for start, end in spans:
                loads[resource_id].append(Load(start=start, end=end, units=demand.units, ref=task_id))
    resources = {resource.id: resource for resource in ctx.program.resources}
    for resource_id, rows_for in loads.items():
        resource = resources.get(resource_id)
        if resource is None:
            continue
        available = _availability(ctx, resource_id, ctx.base, hi)
        for excess in overloads(rows_for, available, ctx.base):
            out.append(
                Violation(
                    code="CAPACITY_EXCEEDED",
                    severity=HARD,
                    message=f"{resource.code}: {excess.peak_units} units used, "
                    f"{excess.available} available, {excess.end - excess.start} wd",
                    task_ids=list(excess.refs),
                    resource_id=resource_id,
                    details={"start_ordinal": excess.start, "end_ordinal": excess.end},
                )
            )


def _availability(ctx: _Ctx, resource_id: str, lo: int, hi: int) -> list[int]:
    resource = next(r for r in ctx.program.resources if r.id == resource_id)
    own: WorkCalendar | None = None
    if resource.calendar_id is not None and resource.calendar_id != ctx.program.program.calendar_id:
        row = next(c for c in ctx.program.calendars if c.id == resource.calendar_id)
        own = WorkCalendar.from_model(row)
    exceptions = [row for row in ctx.program.capacity_exceptions if row.resource_id == resource_id]
    out: list[int] = []
    for ordinal in range(lo, hi):
        day = ctx.counter.date_of(ordinal)
        units = resource.capacity_units
        if own is not None and not own.is_workday(day):
            units = 0
        for row_exc in exceptions:
            if row_exc.start <= day <= row_exc.end:
                units = min(units, row_exc.units_available)
        out.append(units)
    return out


def _check_skills(
    ctx: _Ctx, rows: dict[str, TaskPlan], out: list[Violation], leads: dict[str, tuple[int, int]]
) -> None:
    """Every skill demand of planned work names one person who has the skill and the capacity.

    A department pool that holds the demand is not enough: three 0.6-FTE jobs
    fit two people's pool and no two people, and a job split across two
    people's vacations fits neither. Only a named person proves the plan.
    """
    resources = {resource.id: resource for resource in ctx.program.resources}
    if not skill_pool_conflicts(ctx.program):
        _check_skill_pools(ctx, rows, out, leads)
    for task_id, row in rows.items():
        task = ctx.tasks[task_id]
        if task.status is TaskStatus.DONE or task.duration_wd == 0:
            continue
        for demand in task.demands_for(row.mode_code):
            if demand.skill_id is None:
                continue
            bound = row.bound.get(demand.skill_id)
            if bound is None:
                out.append(
                    Violation(
                        code="SKILL_UNBOUND",
                        severity=HARD,
                        message=f"task {task_id} skill {demand.skill_id} has no named person",
                        task_ids=[task_id],
                    )
                )
                continue
            person = resources.get(bound)
            if person is None or demand.skill_id not in person.skills or demand.units > person.capacity_units:
                out.append(
                    Violation(
                        code="SKILL_MISMATCH",
                        severity=HARD,
                        message=f"task {task_id}: {bound} cannot cover skill {demand.skill_id}",
                        task_ids=[task_id],
                        resource_id=bound,
                    )
                )


def _check_skill_pools(
    ctx: _Ctx, rows: dict[str, TaskPlan], out: list[Violation], leads: dict[str, tuple[int, int]]
) -> None:
    """Exact pools: all demands of a skill fit the summed daily availability of its members."""
    members: dict[str, list[str]] = defaultdict(list)
    for resource in ctx.program.resources:
        for skill in resource.skills:
            members[skill].append(resource.id)
    loads: dict[str, list[Load]] = defaultdict(list)
    hi = ctx.base
    for task_id, row in rows.items():
        task = ctx.tasks[task_id]
        span = _occupancy(ctx, task, row)
        if span is None:
            continue
        hi = max(hi, span[1])
        spans = [span, leads[task_id]] if task_id in leads else [span]
        for demand in task.demands_for(row.mode_code):
            if demand.skill_id is not None:
                for start, end in spans:
                    loads[demand.skill_id].append(Load(start=start, end=end, units=demand.units, ref=task_id))
    for skill_id, skill_loads in loads.items():
        profiles = [_availability(ctx, rid, ctx.base, hi) for rid in members.get(skill_id, [])]
        available = [sum(day) for day in zip(*profiles, strict=True)] if profiles else [0] * (hi - ctx.base)
        for excess in overloads(skill_loads, available, ctx.base):
            out.append(
                Violation(
                    code="SKILL_POOL_EXCEEDED",
                    severity=HARD,
                    message=f"skill {skill_id}: {excess.peak_units} units used, "
                    f"{excess.available} available, {excess.end - excess.start} wd",
                    task_ids=list(excess.refs),
                    resource_id=f"skill:{skill_id}",
                    details={"start_ordinal": excess.start, "end_ordinal": excess.end},
                )
            )
