"""Roll a verified plan forward to a new status date and apply disruptions.

The previous plan becomes the baseline (stability is measured against what was
announced), work finished before the new status date becomes DONE, work in
flight becomes IN_PROGRESS with its remaining duration, and the freeze window
keeps the near-term part of the plan unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from synaps_programplan.calendar import WorkdayAxis
from synaps_programplan.compiler import program_calendar
from synaps_programplan.model import (
    Baseline,
    BaselineDates,
    CapacityException,
    ExceptionReason,
    OKRProgram,
    Task,
    TaskStatus,
)
from synaps_programplan.publish import attestation_error
from synaps_programplan.result import PlanResult, TaskPlan


@dataclass
class Disruption:
    delay_wd: dict[str, int] = field(default_factory=dict)
    unavailable: list[tuple[str, date, date]] = field(default_factory=list)
    capacity_change: dict[str, int] = field(default_factory=dict)


def roll_forward(
    program: OKRProgram,
    plan: PlanResult,
    status_date: date,
    *,
    freeze_wd: int = 0,
) -> OKRProgram:
    """The program at ``status_date``, with ``plan`` as what happened before it and as the baseline.

    The plan's dates become actual dates, so the plan must pass the publish gate
    on ``program`` (hashes, the independent check and, with a key, the signature):
    an edited file or a plan of another program would otherwise turn into history.
    """
    rejected = attestation_error(program, plan)
    if rejected:
        raise ValueError(f"only a plan that passes the publish gate can be rolled forward: {rejected}")
    if status_date < program.program.planning_start:
        raise ValueError("new status date precedes the current one")
    calendar = program_calendar(program)
    axis = WorkdayAxis.build(calendar, status_date, program.program.horizon_end)
    rows = {row.task_id: row for row in plan.tasks}
    tasks = []
    for task in program.tasks:
        row = rows[task.id]
        # The plan has whole days: the hours of the source plan go with its dates.
        update: dict[str, object] = {
            "planned_start": row.start,
            "planned_finish": row.finish,
            "starts_at": None,
            "ends_at": None,
        }
        if task.status is not TaskStatus.DONE:
            if row.finish < status_date:
                update.update(
                    status=TaskStatus.DONE,
                    actual_start=row.start,
                    actual_finish=row.finish,
                    remaining_wd=None,
                    # Finished work is 100 % done; a program that never stored a percent stays without one.
                    percent_complete=None if task.percent_complete is None else 100,
                    **_settled_mode(task, row),
                )
            elif row.start < status_date and not row.is_milestone:
                remaining = calendar.count_workdays(status_date, row.finish)
                update.update(
                    status=TaskStatus.IN_PROGRESS,
                    actual_start=task.actual_start or row.start,
                    remaining_wd=remaining,
                    # The stored percent predates the new status date; progress now follows remaining_wd.
                    percent_complete=None,
                    **_settled_mode(task, row),
                )
        tasks.append(task.model_copy(update=update))
    freeze_until = None
    if freeze_wd > 0 and len(axis) > freeze_wd:
        freeze_until = axis.days[freeze_wd]
    baseline = Baseline(
        id=f"plan:{plan.scenario_id}:{plan.evidence.get('plan_hash', '')[:12]}",
        task_dates={row.task_id: BaselineDates(start=row.start, finish=row.finish) for row in plan.tasks},
    )
    data = program.model_copy(
        update={
            "tasks": tasks,
            "baseline": baseline,
            "freeze": program.freeze.model_copy(update={"freeze_until": freeze_until}),
            "program": program.program.model_copy(update={"status_date": status_date}),
        }
    ).model_dump()
    return OKRProgram.model_validate(data)


def _settled_mode(task: Task, row: TaskPlan) -> dict[str, object]:
    """Work that has started keeps the way it was planned: its chosen mode becomes the task.

    Execution modes are a choice for planned work only, so a started or
    finished task takes the duration and the demands of the mode its plan chose.
    """
    if not task.modes:
        return {}
    chosen = next((mode for mode in task.modes if mode.code == row.mode_code), None)
    if chosen is None:
        raise ValueError(
            f"task {task.id} has execution modes, and the plan names none of them ({row.mode_code!r})"
        )
    return {"modes": [], "demands": list(chosen.demands), "duration_wd": chosen.duration_wd}


def apply_disruption(program: OKRProgram, disruption: Disruption) -> OKRProgram:
    tasks = []
    for task in program.tasks:
        extra = disruption.delay_wd.get(task.id, 0)
        if extra and task.status is TaskStatus.IN_PROGRESS:
            base = task.remaining_wd if task.remaining_wd is not None else task.duration_wd
            task = task.model_copy(
                update={"remaining_wd": base + extra, "duration_wd": task.duration_wd + extra}
            )
        elif extra and task.status is TaskStatus.PLANNED and task.duration_wd > 0:
            # Every mode takes the delay, so the task stays as long as its shortest mode.
            modes = [mode.model_copy(update={"duration_wd": mode.duration_wd + extra}) for mode in task.modes]
            task = task.model_copy(update={"duration_wd": task.duration_wd + extra, "modes": modes})
        tasks.append(task)
    exceptions = list(program.capacity_exceptions)
    for resource_id, start, end in disruption.unavailable:
        exceptions.append(
            CapacityException(resource_id=resource_id, start=start, end=end, reason=ExceptionReason.OTHER)
        )
    resources = [
        r.model_copy(
            update={"capacity_units": max(1, r.capacity_units + disruption.capacity_change.get(r.id, 0))}
        )
        for r in program.resources
    ]
    data = program.model_copy(
        update={"tasks": tasks, "capacity_exceptions": exceptions, "resources": resources}
    ).model_dump()
    return OKRProgram.model_validate(data)


def default_next_status(program: OKRProgram, weeks: int = 4) -> date:
    return program.program.planning_start + timedelta(weeks=weeks)
