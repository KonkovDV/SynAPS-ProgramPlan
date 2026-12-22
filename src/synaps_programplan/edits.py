"""Manual edits of an accepted plan (requirement F5: drag a task, see the check).

``apply_moves`` puts the moved tasks on new start dates (snapped to working
days) and leaves every other date untouched. ``check_moves`` runs the
independent domain checker on the result - no solver is involved, so a manual
plan is judged by exactly the rules an optimised one is. ``repair_with_moves``
keeps the moved tasks where the user put them and re-solves everything else,
by default with as few changes to the accepted plan as possible.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from datetime import date
from typing import Any, Literal

from synaps_programplan.checker import check_plan
from synaps_programplan.compiler import Compiled, compile_program, reference_index
from synaps_programplan.explanations import explain
from synaps_programplan.kpi import compute_kpi
from synaps_programplan.levers import Adjustments
from synaps_programplan.model import OKRProgram, ResourceKind, Task, TaskStatus
from synaps_programplan.planner import SolveConfig, _mark_critical, holdable, plan
from synaps_programplan.publish import attestation_error
from synaps_programplan.result import Claim, PlanResult, Severity, TaskPlan
from synaps_programplan.wording import described

ReplanMode = Literal["stable", "optimise"]


def _move_row(
    compiled: Compiled, refs: dict[str, int], task: Task, row: TaskPlan, new_start: date, status_date: date
) -> TaskPlan:
    """Row on ``new_start``. A date the working-day axis cannot hold is refused, never moved silently."""
    axis = compiled.axis
    if new_start < status_date:
        raise ValueError(
            f"{row.task_id}: дата {new_start.isoformat()} раньше даты статуса {status_date.isoformat()}"
        )
    last_day = axis.days[-1]
    if new_start > last_day:
        raise ValueError(f"{row.task_id}: дата {new_start.isoformat()} позже горизонта программы")
    if task.closes_day:
        start_index = end_index = max(1, axis.boundary_after(new_start))
        start = finish = axis.event_date(end_index)
    elif task.opens_day:
        start_index = end_index = axis.index_on_or_after(new_start)
        start = finish = axis.start_date(start_index)
    else:
        start_index = axis.index_on_or_after(new_start)
        end_index = start_index + row.duration_wd
        if end_index > len(axis):
            raise ValueError(
                f"{row.task_id}: работа не помещается в горизонт программы "
                f"(последний рабочий день {last_day.isoformat()})"
            )
        start = axis.start_date(start_index)
        finish = axis.finish_date(start_index, end_index)
    shift = start_index - refs[row.task_id] if row.task_id in refs else None
    return row.model_copy(
        update={
            "start": start,
            "finish": finish,
            "start_index": start_index,
            "end_index": end_index,
            "shift_wd": shift,
        }
    )


def apply_moves(program: OKRProgram, base: PlanResult, moves: dict[str, date]) -> list[TaskPlan]:
    """Rows of ``base`` with the moved tasks on their new dates.

    ``base`` must pass the publish gate on ``program``: its dates are kept as
    they are and, in a replan, they set what "fewest changes" is measured
    against, so an edited file or a plan of another program is refused.
    """
    rejected = attestation_error(program, base)
    if rejected:
        raise ValueError(f"only a plan that passes the publish gate can be edited: {rejected}")
    tasks = {task.id: task for task in program.tasks}
    unknown = sorted(set(moves) - set(tasks))
    if unknown:
        raise ValueError(f"unknown tasks in moves: {unknown[:5]}")
    compiled = compile_program(program)
    refs = reference_index(compiled, program)
    status_date = program.program.planning_start
    rows = [
        _move_row(compiled, refs, tasks[row.task_id], row, moves[row.task_id], status_date)
        if row.task_id in moves
        else row.model_copy()
        for row in base.tasks
    ]
    _mark_critical(program, compiled, rows)
    return rows


def check_moves(program: OKRProgram, base: PlanResult, moves: dict[str, date]) -> dict[str, Any]:
    rows = apply_moves(program, base, moves)
    violations = check_plan(program, rows)
    hard = [v for v in violations if v.severity is Severity.HARD]
    kpi = compute_kpi(program, compile_program(program), rows)
    moved = {row.task_id: row for row in rows if row.task_id in moves}
    return {
        "ok": not hard,
        "hard": len(hard),
        "violations": described(violations, program),
        "kpi": kpi.model_dump(mode="json"),
        "moved": [
            {
                "task_id": t,
                "start": r.start.isoformat(),
                "finish": r.finish.isoformat(),
                "shift_wd": r.shift_wd,
            }
            for t, r in moved.items()
        ],
    }


def repair_with_moves(
    program: OKRProgram,
    base: PlanResult,
    moves: dict[str, date],
    config: SolveConfig | None = None,
    *,
    scenario_id: str = "edit",
    label: str = "Правка планировщика",
    mode: ReplanMode = "stable",
) -> PlanResult:
    """Pin the moved tasks at the requested dates and re-solve the rest.

    ``stable`` (default) asks every other task to start no earlier than in ``base`` and
    minimises the total delay against ``base``: an edit disturbs as little of the accepted
    plan as it can. A plan that needs an earlier start gets it (``Adjustments.hold``).
    When no plan is found, and none is proven impossible either, the run falls back to
    ``optimise`` and says so in ``metadata.replan``. ``optimise`` re-solves the rest with the
    configured objective.
    """
    if mode not in ("stable", "optimise"):
        raise ValueError("mode must be 'stable' or 'optimise'")
    tasks = {task.id: task for task in program.tasks}
    frozen = sorted(t for t in moves if tasks[t].status is not TaskStatus.PLANNED)
    if frozen:
        raise ValueError(f"started or finished work cannot be moved: {frozen[:5]}")
    rows = {row.task_id: row for row in apply_moves(program, base, moves)}
    pins_lo = {t: rows[t].start_index for t in moves}
    pins_hi = {t: rows[t].end_index for t in moves}
    config = config or SolveConfig()
    pins = Adjustments(extra_lo=pins_lo, extra_hi=pins_hi, last_start=dict(pins_lo))
    info: dict[str, Any] = {"base": base.scenario_id, "pinned": sorted(moves), "mode": mode}
    result: PlanResult | None = None
    if mode == "stable":
        ends, starts = _dates_to_keep(program, base, pins)
        result = plan(
            program,
            replace(config, objective="stability"),
            scenario_id=scenario_id,
            label=label,
            adjustments=replace(pins, due_override=ends, hold=starts),
            warm_start=base,
        )
        if not result.outcome.ok and result.outcome.claim is not Claim.INFEASIBLE:
            info = {**info, "mode": "optimise", "stable_claim": result.outcome.claim.value}
            result = None
    if result is None:
        result = plan(
            program,
            config,
            scenario_id=scenario_id,
            label=label,
            adjustments=pins,
            warm_start=base,
        )
    if result.outcome.ok and info["mode"] == "stable":
        info["churn"] = classify_churn(program, base, result, set(moves))
    result.metadata["replan"] = info
    if result.outcome.ok:
        result.explanations = explain(program, result)
    return result


def classify_churn(
    program: OKRProgram, base: PlanResult, result: PlanResult, pinned: set[str]
) -> dict[str, Any]:
    """Split moved tasks by what the edit can actually force.

    The affected set grows until it stops: tasks joined to it by hard links (an edit to a later
    day pushes the work after it, one to an earlier day pulls the work before it), then every
    task that shares a resource or a skill with the set. ``other`` is outside that set. A stable
    replan has no reason to move it, and the pilot limit applies to this group, not to the links.
    """
    base_start = {row.task_id: row.start_index for row in base.tasks}
    moved = {row.task_id for row in result.tasks if base_start.get(row.task_id) != row.start_index}
    linked, resource = _affected(program, pinned, (base, result))
    linked -= pinned
    resource -= pinned | linked
    other = sorted(moved - pinned - linked - resource)
    span = max(base_start.values(), default=0)
    weighted = 0
    frozen_moved = 0
    freeze_until = program.freeze.freeze_until
    for row in result.tasks:
        old = base_start.get(row.task_id)
        if old is None or old == row.start_index:
            continue
        weight = 1 + max(0, span - min(old, row.start_index))
        weighted += abs(row.start_index - old) * weight
        if (
            freeze_until is not None
            and row.reference_start is not None
            and row.reference_start < freeze_until
        ):
            frozen_moved += 1
    return {
        "tasks": len(result.tasks),
        "moved": len(moved),
        "pinned": len(pinned & moved),
        "linked": len(moved & linked),
        "resource": len(moved & resource),
        "other": len(other),
        "other_ids": other[:20],
        "weighted_shift_wd": weighted,
        "stand_order_changes": _stand_order_changes(program, base, result),
        "frozen_moved": frozen_moved,
    }


def _affected(
    program: OKRProgram, seeds: set[str], plans: tuple[PlanResult, ...] = ()
) -> tuple[set[str], set[str]]:
    """What ``seeds`` can reach: by hard links either way, and by shared resources and skills."""
    joined: dict[str, list[str]] = defaultdict(list)
    for edge in program.dependencies:
        if edge.hard:
            joined[edge.src_task_id].append(edge.dst_task_id)
            joined[edge.dst_task_id].append(edge.src_task_id)
    uses = _resource_keys(program, plans)
    affected = set(seeds)
    linked: set[str] = set()
    resource: set[str] = set()
    growing = True
    while growing:
        growing = False
        stack = list(affected)
        seen = set(affected)
        while stack:
            node = stack.pop()
            for nxt in joined.get(node, []):
                if nxt not in seen:
                    seen.add(nxt)
                    linked.add(nxt)
                    stack.append(nxt)
                    growing = True
        affected |= seen
        hot: set[str] = set()
        for task_id in affected:
            hot.update(uses.get(task_id, ()))
        for task_id, keys in uses.items():
            if task_id not in affected and hot.intersection(keys):
                affected.add(task_id)
                resource.add(task_id)
                growing = True
    return linked, resource


def _stand_order_changes(program: OKRProgram, base: PlanResult, result: PlanResult) -> int:
    """How many stands have a different task order after the replan.

    A task with execution modes is on a stand when its chosen mode in that plan uses it.
    """
    stands = [resource.id for resource in program.resources if resource.kind is ResourceKind.STAND]
    before, after = _stand_users(program, base, stands), _stand_users(program, result, stands)
    return sum(1 for stand in stands if _order(base, before[stand]) != _order(result, after[stand]))


def _stand_users(program: OKRProgram, plan: PlanResult, stands: list[str]) -> dict[str, set[str]]:
    tasks = {task.id: task for task in program.tasks}
    users: dict[str, set[str]] = {stand: set() for stand in stands}
    for row in plan.tasks:
        task = tasks.get(row.task_id)
        if task is None:
            continue
        for demand in task.demands_for(row.mode_code):
            if demand.resource_id in users:
                users[demand.resource_id].add(task.id)
    return users


def _order(plan: PlanResult, task_ids: set[str]) -> tuple[str, ...]:
    rows = [row for row in plan.tasks if row.task_id in task_ids]
    rows.sort(key=lambda row: (row.start_index, row.task_id))
    return tuple(row.task_id for row in rows)


def _resource_keys(program: OKRProgram, plans: tuple[PlanResult, ...] = ()) -> dict[str, tuple[str, ...]]:
    """Resources and skills per task. A task with execution modes counts the modes ``plans``
    chose for it, or every mode when no plan names one."""
    chosen: dict[str, set[str]] = defaultdict(set)
    for plan_result in plans:
        for row in plan_result.tasks:
            if row.mode_code is not None:
                chosen[row.task_id].add(row.mode_code)
    out: dict[str, tuple[str, ...]] = {}
    for task in program.tasks:
        codes = chosen.get(task.id)
        demands = (
            [demand for code in sorted(codes) for demand in task.demands_for(code)]
            if task.modes and codes
            else task.all_demands()
        )
        keys = [
            f"resource:{demand.resource_id}" if demand.resource_id else f"skill:{demand.skill_id}"
            for demand in demands
            if demand.resource_id or demand.skill_id
        ]
        out[task.id] = tuple(keys)
    return out


def _dates_to_keep(
    program: OKRProgram, base: PlanResult, pins: Adjustments
) -> tuple[dict[str, int], dict[str, int]]:
    """Per task a stable replan may move: its end in ``base``, which its delay counts from, and
    the start it is asked to hold, as far as the moved tasks leave it one (``holdable``)."""
    compiled = compile_program(program, pins)
    kept = {
        row.task_id: row
        for row in base.tasks
        if row.task_id not in pins.last_start
        and row.task_id in compiled.windows
        and not compiled.windows[row.task_id].fixed
    }
    starts = {task_id: row.start_index for task_id, row in kept.items()}
    return {task_id: row.end_index for task_id, row in kept.items()}, holdable(program, compiled, starts)
