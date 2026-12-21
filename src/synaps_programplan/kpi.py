"""Figures of a dated plan: finishes, lateness, load. They follow from the program and the rows."""

from __future__ import annotations

from datetime import date

from synaps_programplan.calendar import DayCounter
from synaps_programplan.compiler import Compiled, program_calendar
from synaps_programplan.model import OKRProgram, TaskStatus, okr_finishes, own_dates, planned_dates
from synaps_programplan.result import KPI, MilestoneKPI, PoolKPI, ResourceKPI, TaskPlan


def lateness_targets(program: OKRProgram) -> dict[str, tuple[date | None, bool]]:
    """Per task: the date it is measured against, and whether it is a directive (hard) one.

    The planned date (``model.planned_dates``) when there is one: an accepted plan never
    misses a deadline, so with both dates only the planned date can show lateness.
    Otherwise the tightest hard finish of the task (deadline or "finish no later than").
    """
    planned = planned_dates(program)
    return {
        task.id: (planned[task.id], False)
        if task.id in planned
        else (task.hard_finish, task.hard_finish is not None)
        for task in program.tasks
    }


def compute_kpi(program: OKRProgram, compiled: Compiled, rows: list[TaskPlan]) -> KPI:
    by_id = {row.task_id: row for row in rows}
    project_finish: dict[str, date] = {}
    for row in rows:
        current = project_finish.get(row.project_id)
        if current is None or row.finish > current:
            project_finish[row.project_id] = row.finish
    # The date of an OKR stands against the work it ends with in this plan, and only there.
    finishes = {row.task_id: row.finish for row in rows}
    held: dict[str, date] = own_dates(program)
    for okr in okr_finishes(program):
        last = okr.last(finishes)
        if okr.due is not None and last is not None:
            held[last] = okr.due
    milestones: list[MilestoneKPI] = []
    # Working days counted the way the checker counts them, also before the
    # status date: a target missed in the past is not clipped at the axis.
    counter = DayCounter(program_calendar(program))
    for task in program.tasks:
        target = held.get(task.id, task.hard_finish)
        if task.duration_wd != 0 and target is None:
            continue
        row = by_id[task.id]
        lateness = 0
        if target is not None and row.finish > target:
            late_by = counter.boundary_after(row.finish) - counter.boundary_after(max(target, counter.origin))
            lateness = max(1, late_by)
        milestones.append(
            MilestoneKPI(
                task_id=task.id,
                name=task.name,
                date=row.finish,
                target=target,
                hard=task.id not in held and target is not None,
                lateness_wd=lateness,
            )
        )
    resources = _resource_kpis(program, compiled, rows)
    pools, limit_days = _pool_kpis(program, compiled, rows)
    shifts = [abs(row.shift_wd) for row in rows if row.shift_wd]
    return KPI(
        program_finish=max(project_finish.values()) if project_finish else None,
        project_finish=project_finish,
        milestones=milestones,
        late_count=sum(1 for item in milestones if item.lateness_wd > 0),
        tardiness_wd=sum(item.lateness_wd for item in milestones),
        resources=resources,
        moved_count=len(shifts),
        shift_sum_wd=sum(shifts),
        shift_max_wd=max(shifts, default=0),
        pools=pools,
        pool_peak_pct=max((pool.peak_pct for pool in pools), default=None),
        pool_limit_days=limit_days if pools else None,
    )


def resource_profiles(program: OKRProgram, compiled: Compiled, rows: list[TaskPlan]) -> dict[str, list[int]]:
    horizon = len(compiled.axis)
    tasks = {task.id: task for task in program.tasks}
    load = {resource.id: [0] * horizon for resource in program.resources}
    for row in rows:
        task = tasks[row.task_id]
        if task.status is TaskStatus.DONE:
            continue
        for demand in task.demands_for(row.mode_code):
            rid = demand.resource_id or row.bound.get(demand.skill_id or "")
            if rid is None:
                continue
            for day in range(max(0, row.start_index), min(horizon, row.end_index)):
                load[rid][day] += demand.units
    return load


def _pool_kpis(program: OKRProgram, compiled: Compiled, rows: list[TaskPlan]) -> tuple[list[PoolKPI], int]:
    """Daily load of each skill against the calendars of everyone who has it.

    What the group is asked for, by skill or by the name of one of its people: the way the
    kernel books it (``compiler.BookingTable``). Days count up to the end of the plan.
    """
    tasks = {task.id: task for task in program.tasks}
    last = min(len(compiled.axis), max((row.end_index for row in rows), default=0))
    demand: dict[str, list[int]] = {}
    for row in rows:
        task = tasks[row.task_id]
        if task.status is TaskStatus.DONE:
            continue
        for key, units in compiled.table.books(task.demands_for(row.mode_code)).items():
            if not key.startswith("skill:"):
                continue
            profile = demand.setdefault(key.removeprefix("skill:"), [0] * last)
            for day in range(max(0, row.start_index), min(last, row.end_index)):
                profile[day] += units
    pools: list[PoolKPI] = []
    tight = [False] * last
    for skill_id in sorted(demand):
        profiles = [compiled.availability[member] for member in compiled.table.members[skill_id]]
        available = [sum(day) for day in zip(*profiles, strict=True)][:last]
        used = demand[skill_id]
        ratios = [u / a for u, a in zip(used, available, strict=True) if a > 0]
        total = sum(available)
        full = [a > 0 and u >= a for u, a in zip(used, available, strict=True)]
        tight = [old or new for old, new in zip(tight, full, strict=True)]
        pools.append(
            PoolKPI(
                skill_id=skill_id,
                peak_pct=round(100 * max(ratios, default=0.0), 1),
                mean_pct=round(100 * sum(used) / total, 1) if total else 0.0,
                limit_days=sum(full),
            )
        )
    return pools, sum(tight)


def _resource_kpis(program: OKRProgram, compiled: Compiled, rows: list[TaskPlan]) -> list[ResourceKPI]:
    load = resource_profiles(program, compiled, rows)
    last = max((row.end_index for row in rows), default=0)
    out: list[ResourceKPI] = []
    for resource in program.resources:
        available = compiled.availability[resource.id][:last] or [resource.capacity_units]
        used = load[resource.id][:last] or [0]
        peak = max((u / a for u, a in zip(used, available, strict=False) if a > 0), default=0.0)
        capacity_total = sum(available)
        mean = sum(used) / capacity_total if capacity_total else 0.0
        over = sum(1 for u, a in zip(used, available, strict=False) if u > a)
        out.append(
            ResourceKPI(
                resource_id=resource.id,
                peak_pct=round(100 * peak, 1),
                mean_pct=round(100 * mean, 1),
                overload_days=over,
            )
        )
    return out
