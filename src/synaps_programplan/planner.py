"""Facade: compile -> SynAPS solve -> decode -> left-shift -> double check -> evidence.

A plan is accepted (``outcome.ok``) only when the solver status is feasible,
the SynAPS FeasibilityChecker passes on the FINAL assignments, and the
independent domain checker reports no hard violation.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from synaps.model import Assignment, ScheduleProblem, ScheduleResult, SolverStatus
from synaps.portfolio import PortfolioValidationError, solve_schedule
from synaps.validation import verify_schedule_result

from synaps_programplan.binding import bind_exact
from synaps_programplan.calendar import DayCounter
from synaps_programplan.checker import check_plan
from synaps_programplan.compiler import (
    MAX_STAFFED_MODES,
    Compiled,
    EdgeMode,
    StaffedMode,
    anchor_is_end_dst,
    anchor_is_end_src,
    changeover_leads,
    compile_program,
    program_calendar,
    reference_index,
    staffed_modes,
)
from synaps_programplan.cpm import cpm
from synaps_programplan.evidence import evidence_stamp, fingerprint
from synaps_programplan.model import Demand, Dependency, OKRProgram, TaskStatus, okr_ends
from synaps_programplan.result import (
    KPI,
    Claim,
    MilestoneKPI,
    Outcome,
    PlanResult,
    PoolKPI,
    ResourceKPI,
    Severity,
    TaskPlan,
    Violation,
)
from synaps_programplan.signing import made_here

Objective = Literal["due", "finish", "stability"]


# CP-SAT takes a 32-bit seed: the command line and the API refuse a larger one up front.
MAX_SEED = 2**31 - 1


@dataclass(frozen=True)
class SolveConfig:
    solver: Literal["cpsat", "greedy"] = "cpsat"
    time_limit_s: int = 20
    seed: int = 42
    objective: Objective = "finish"
    edge_mode: EdgeMode = "native"
    max_fixpoint_iter: int = 30
    compact: bool = True

    def solver_config(self) -> str:
        return "GREED" if self.solver == "greedy" else "CPSAT-30"

    def solve_kwargs(self) -> dict[str, Any]:
        if self.solver == "greedy":
            return {}
        return {
            "time_limit_s": self.time_limit_s,
            "random_seed": self.seed,
            "objective_mode": "epsilon_primary",
            "primary_objective": "tardiness",
        }


@dataclass
class Adjustments:
    """Scenario / what-if levers applied at compile time."""

    extra_lo: dict[str, int] = field(default_factory=dict)  # start no earlier than
    extra_hi: dict[str, int] = field(default_factory=dict)  # end no later than
    # Start no later than. With ``extra_lo`` it holds a start whatever execution mode is chosen;
    # an end bound alone lets a shorter mode start later.
    last_start: dict[str, int] = field(default_factory=dict)
    capacity_scale: dict[str, float] = field(default_factory=dict)
    due_override: dict[str, int] | None = None
    ignore_due_projects: frozenset[str] = frozenset()


def adjustments_of(result: PlanResult) -> Adjustments:
    """Levers stored with the plan. Empty when the plan was solved on the bare program."""
    config = result.evidence.get("config")
    raw = config.get("adjustments") if isinstance(config, dict) else None
    if not isinstance(raw, dict):
        return Adjustments()
    due = raw.get("due_override")
    return Adjustments(
        extra_lo={str(key): int(value) for key, value in dict(raw.get("extra_lo") or {}).items()},
        extra_hi={str(key): int(value) for key, value in dict(raw.get("extra_hi") or {}).items()},
        last_start={str(key): int(value) for key, value in dict(raw.get("last_start") or {}).items()},
        capacity_scale={
            str(key): float(value) for key, value in dict(raw.get("capacity_scale") or {}).items()
        },
        due_override={str(key): int(value) for key, value in due.items()} if isinstance(due, dict) else None,
        ignore_due_projects=frozenset(str(item) for item in (raw.get("ignore_due_projects") or [])),
    )


def plan_levers(program: OKRProgram, result: PlanResult) -> Adjustments:
    """The levers ``result`` was solved under, the way ``solve_positions`` applies them.

    The stored ones, and for the stability objective without stored targets the
    approved starts it holds every task to (``_stability_targets``). Windows the
    windows edge mode raised between passes are not stored and are not here.
    """
    levers = adjustments_of(result)
    config = result.evidence.get("config")
    solve = config.get("solve") if isinstance(config, dict) else None
    if levers.due_override is None and isinstance(solve, dict) and solve.get("objective") == "stability":
        extra_lo = dict(levers.extra_lo)
        _stability_targets(program, extra_lo)
        levers.extra_lo = extra_lo
    return levers


@dataclass
class SolveRun:
    compiled: Compiled
    result: ScheduleResult
    positions: dict[str, tuple[int, int]]
    iterations: int
    solver_error: str = ""
    restricted: bool = False


class NothingToPlan(ValueError):
    """Every task of the program is finished: no decision is left, so no plan to verify or to call optimal."""

    def __init__(self) -> None:
        super().__init__(
            "every task of the program is finished by the status date: there is nothing left to plan"
        )


def plan(
    program: OKRProgram,
    config: SolveConfig | None = None,
    *,
    scenario_id: str = "base",
    label: str = "Базовый план",
    adjustments: Adjustments | None = None,
    warm_start: PlanResult | None = None,
    unproven: str = "",
) -> PlanResult:
    """``warm_start``: an accepted plan whose dates seed CP-SAT (a hint, not a constraint).
    ``unproven``: what the levers rest on that no solve proved (``finish_plan``).
    Raises ``NothingToPlan`` when every task is finished.
    """
    if all(task.status is TaskStatus.DONE for task in program.tasks):
        raise NothingToPlan
    config = config or SolveConfig()
    adjustments = adjustments or Adjustments()
    hint = None
    if warm_start is not None and warm_start.outcome.ok:
        hint = {row.task_id: (row.start_index, row.end_index) for row in warm_start.tasks}
    run = solve_positions(program, config, adjustments, hint=hint)
    if not _solved(run):
        return finish_plan(
            program,
            config,
            run,
            scenario_id=scenario_id,
            label=label,
            adjustments=adjustments,
            unproven=unproven,
        )
    positions = left_shift(program, run.compiled, run.positions) if config.compact else run.positions
    binding = bind_exact(program, run.compiled, positions, seed=config.seed, time_limit_s=_bind_limit(config))
    if binding.exact:
        result = finish_plan(
            program,
            config,
            run,
            scenario_id=scenario_id,
            label=label,
            adjustments=adjustments,
            bound_override=binding.bound,
            positions_override=positions,
            unproven=unproven,
        )
        result.metadata["skill_binding"] = "exact"
        result.metadata["skill_demands_unnamed"] = 0
        return result
    # A pool that holds the demand does not prove that people can be named
    # (three 0.6-FTE jobs on two people, a job split across two vacations), so
    # every inexact binding is re-solved with the people it named.
    named_run = _named_rerun(
        program, config, adjustments, binding.full, positions, run.compiled.selected_mode
    )
    bound, how, whole = binding.full, "two_phase", [run]
    value = _value(program, config, named_run, run) if _solved(named_run) else None
    floor = _objective_bound(run)
    if value is None or floor is None or value > floor:
        # Those people cannot do the work in time, or others may do it sooner: the choice of people
        # goes into the solve itself, which finds such a plan or proves that there is none.
        staffed = _staffed_rerun(
            program,
            config,
            adjustments,
            named_run.positions or positions,
            run.compiled,
            most=MAX_STAFFED_MODES if value is None else IMPROVED_STAFFED_MODES,
        )
        if staffed is not None:
            other, people, choice = staffed
            whole.append(choice)
            if value is None or (_solved(other) and _value(program, config, other, run) < value):
                named_run, bound, how = other, people, "in_solve"
    result = finish_plan(
        program,
        config,
        named_run,
        scenario_id=scenario_id,
        label=label,
        adjustments=adjustments,
        bound_override=bound,
        float_windows=run.compiled,
        whole=whole,
        unproven=unproven,
    )
    result.metadata["skill_binding"] = how
    result.metadata["binding_overload_units"] = binding.overload_units
    return result


def without_plan(
    program: OKRProgram, config: SolveConfig, *, scenario_id: str, label: str, reason: str
) -> PlanResult:
    """The entry of a variant that was not solved at all, with the reason in place of the solver's."""
    result = PlanResult(
        scenario_id=scenario_id,
        label=label,
        tasks=[],
        violations=[],
        outcome=Outcome(
            ok=False,
            claim=Claim.ERROR,
            solver_status=SolverStatus.ERROR.value,
            solver_config=config.solver_config(),
            kernel_verified=False,
            domain_hard_violations=0,
            detail=reason,
        ),
    )
    result.evidence = evidence_stamp(
        input_hash=fingerprint(program),
        config={"solve": asdict(config), "adjustments": asdict(Adjustments())},
        data_provenance=program.provenance.kind.value,
        extra={"plan_hash": plan_hash(result)},
    )
    return result


def _bind_limit(config: SolveConfig) -> float:
    """Naming people gets the time of one solver call, and never less than 10 s.

    On a large programme the presolve of the binding model alone outlasts 10 s
    (32 study OKR: no answer in 10 s, an answer in 60 s).
    """
    return max(10.0, float(config.time_limit_s))


def _solved(run: SolveRun) -> bool:
    return bool(run.positions) and run.result.status in (SolverStatus.FEASIBLE, SolverStatus.OPTIMAL)


def _value(program: OKRProgram, config: SolveConfig, run: SolveRun, whole: SolveRun) -> int:
    """The solver's objective for the plan ``run`` gives, priced by the program ``whole`` solved."""
    dates = left_shift(program, run.compiled, run.positions) if config.compact else run.positions
    return _objective(whole.compiled.problem, _final_assignments(run.compiled, run.result, dates))


def _named_rerun(
    program: OKRProgram,
    config: SolveConfig,
    adjustments: Adjustments,
    people: dict[str, dict[str, str]],
    positions: dict[str, tuple[int, int]],
    modes: dict[str, str],
) -> SolveRun:
    """Phase 2: no exact binding for the pooled dates - re-solve with the named people.

    The binding minimises overload, so the kernel only has to move the few
    tasks that collide. A task with execution modes keeps the mode its people
    were named for. The run is marked ``restricted``: the chosen people and
    modes are a heuristic decision, so an INFEASIBLE answer here proves nothing,
    and an optimum is the best plan for these people only.
    """
    tasks = []
    for task in program.tasks:
        named = people.get(task.id, {})
        chosen = next((mode for mode in task.modes if mode.code == modes.get(task.id)), None)
        if chosen is not None:
            only = chosen.model_copy(update={"demands": _named_demands(chosen.demands, named)})
            tasks.append(task.model_copy(update={"modes": [only], "duration_wd": chosen.duration_wd}))
        else:
            tasks.append(task.model_copy(update={"demands": _named_demands(task.demands, named)}))
    named_program = OKRProgram.model_validate(program.model_copy(update={"tasks": tasks}).model_dump())
    named_run = solve_positions(named_program, config, adjustments, hint=positions)
    named_run.restricted = True
    return named_run


# Phase 3 looks for a better plan than phase 2 has only on programmes with this many ways to staff
# their tasks or fewer (two study OKR have 84). There one solve over dates and people settles the
# choice in well under a second, as a rule; on the demonstration programme (168 ways) it returns
# worse dates than phase 2 in the same time. A count, not a time: the plan must not depend on the
# speed of the machine.
IMPROVED_STAFFED_MODES = 100


def _staffed_rerun(
    program: OKRProgram,
    config: SolveConfig,
    adjustments: Adjustments,
    positions: dict[str, tuple[int, int]],
    pooled: Compiled,
    *,
    most: int,
) -> tuple[SolveRun, dict[str, dict[str, str]], SolveRun] | None:
    """Phase 3: dates and people in one solve, when phase 2 found no plan or not a proven one.

    Every way to staff a task becomes a kernel mode (``compiler.staffed_modes``),
    so nobody is chosen beforehand: INFEASIBLE is a proof, and so is OPTIMAL.
    On a changeover stand the kernel does not hold those people over the
    changeover. When the checker finds one of them busy there, the dates are
    solved again with the people this solve chose, as in phase 2.

    Returns the run to publish, its people and the solve over every choice of
    people. None when phase 3 cannot run (a solver without modes, more than
    ``most`` ways to staff the tasks) or settles nothing.
    """
    if config.solver != "cpsat":
        return None
    staffing = staffed_modes(program, pooled)
    if not staffing or sum(map(len, staffing.values())) > most:
        return None
    unstaffed = [task_id for task_id, ways in staffing.items() if not ways]
    if unstaffed:
        # Each skill has someone, but no choice of people carries the task's demands together.
        empty = ScheduleResult(solver_name="precheck", status=SolverStatus.INFEASIBLE)
        detail = "; ".join(f"{task_id}: no choice of people covers its demands" for task_id in unstaffed[:5])
        proof = SolveRun(pooled, empty, {}, 1, detail)
        return proof, {}, proof
    run = solve_positions(program, config, adjustments, hint=positions, staffing=staffing)
    if not _solved(run):
        proven = run.result.status is SolverStatus.INFEASIBLE and not run.restricted
        return (run, {}, run) if proven else None
    bound: dict[str, dict[str, str]] = {}
    for task_id, ways in staffing.items():
        picked = next((way for way in ways if way.code == run.compiled.kernel_mode.get(task_id)), None)
        if picked is not None:
            bound[task_id] = picked.people
    final = left_shift(program, run.compiled, run.positions) if config.compact else run.positions
    rows = build_rows(program, run.compiled, final, bound)
    if any(violation.severity is Severity.HARD for violation in check_plan(program, rows)):
        again = _named_rerun(program, config, adjustments, bound, final, run.compiled.selected_mode)
        return (again, bound, run) if _solved(again) else None
    return run, bound, run


def _named_demands(demands: list[Demand], named: dict[str, str]) -> list[Demand]:
    return [
        demand.model_copy(update={"resource_id": named[demand.skill_id], "skill_id": None})
        if demand.skill_id is not None and demand.skill_id in named
        else demand
        for demand in demands
    ]


def solve_positions(
    program: OKRProgram,
    config: SolveConfig,
    adjustments: Adjustments,
    *,
    hint: dict[str, tuple[int, int]] | None = None,
    staffing: dict[str, list[StaffedMode]] | None = None,
) -> SolveRun:
    extra_lo = dict(adjustments.extra_lo)
    due_override = adjustments.due_override
    if due_override is None and config.objective == "stability":
        due_override = _stability_targets(program, extra_lo)
    iterations = 0
    while True:
        iterations += 1
        compiled = compile_program(
            program,
            edge_mode=config.edge_mode,
            extra_lo=extra_lo,
            extra_hi=adjustments.extra_hi,
            last_start=adjustments.last_start,
            capacity_scale=adjustments.capacity_scale,
            zero_due_ends=config.objective == "finish",
            due_override=due_override,
            ignore_due_projects=adjustments.ignore_due_projects,
            staffing=staffing,
        )
        if compiled.infeasible_windows:
            empty = ScheduleResult(solver_name="precheck", status=SolverStatus.INFEASIBLE)
            return SolveRun(
                compiled,
                empty,
                {},
                iterations,
                "; ".join(compiled.infeasible_windows[:5]),
                restricted=iterations > 1,
            )
        kwargs = config.solve_kwargs()
        if hint and config.solver == "cpsat":
            kwargs["warm_start_assignments"] = _warm_start(compiled, hint)
        try:
            result = solve_schedule(
                compiled.problem,
                solver_config=config.solver_config(),
                solve_kwargs=kwargs,
                verify_feasibility=True,
            )
        except PortfolioValidationError as exc:
            rejected = ScheduleResult(solver_name=config.solver_config(), status=SolverStatus.ERROR)
            return SolveRun(compiled, rejected, {}, iterations, f"kernel rejected plan: {exc}")
        if result.status is SolverStatus.ERROR:
            detail = result.metadata.get("detail") or result.metadata.get("error") or "kernel solver error"
            return SolveRun(compiled, result, {}, iterations, str(detail))
        positions = _positions(compiled, result.assignments)
        if result.status not in (SolverStatus.FEASIBLE, SolverStatus.OPTIMAL) or not compiled.cross_edges:
            return SolveRun(compiled, result, positions, iterations, restricted=iterations > 1)
        lifted = _lift_cross_edges(compiled, positions, extra_lo)
        if not lifted or iterations >= config.max_fixpoint_iter:
            return SolveRun(compiled, result, positions, iterations, restricted=iterations > 1)


def _stability_targets(program: OKRProgram, extra_lo: dict[str, int]) -> dict[str, int]:
    """Stability: no task earlier than approved, soft due = approved end.

    Kernel tardiness then equals the total delay against the approved plan.
    """
    base = compile_program(program)
    targets: dict[str, int] = {}
    for task_id, ref in reference_index(base, program).items():
        window = base.windows.get(task_id)
        if window is None or window.fixed:
            continue
        if ref + window.duration <= window.hi:
            extra_lo[task_id] = max(extra_lo.get(task_id, ref), ref)
        targets[task_id] = ref + window.duration
    return targets


def _warm_start(compiled: Compiled, hint: dict[str, tuple[int, int]]) -> list[Assignment]:
    out: list[Assignment] = []
    for op in compiled.problem.operations:
        task_id = compiled.op_task.get(op.id) or compiled.crew_task.get(op.id)
        if task_id is None:
            start = compiled.index_of(op.earliest_start) if op.earliest_start else 0
            end = start + op.base_duration_min
        elif task_id in hint:
            start, end = _kernel_span(compiled, task_id, *hint[task_id])
        else:
            continue
        out.append(
            Assignment(
                operation_id=op.id,
                work_center_id=op.eligible_wc_ids[0],
                start_time=compiled.offset(start),
                end_time=compiled.offset(end),
            )
        )
    return out


def _kernel_span(compiled: Compiled, task_id: str, start: int, end: int) -> tuple[int, int]:
    """Domain instant -> kernel interval. A milestone occupies ``[t, t+1)``."""
    if compiled.windows[task_id].duration == 0:
        return start, start + 1
    return start, end


def _positions(compiled: Compiled, assignments: list[Assignment]) -> dict[str, tuple[int, int]]:
    out: dict[str, tuple[int, int]] = {}
    for row in assignments:
        task_id = compiled.op_task.get(row.operation_id)
        if task_id is None:
            job = compiled.crew_task.get(row.operation_id)
            if job is not None and row.mode_code:
                compiled.kernel_mode[job] = row.mode_code
            continue
        start = compiled.index_of(row.start_time)
        end = compiled.index_of(row.end_time)
        if compiled.windows[task_id].duration == 0:
            end = start
        out[task_id] = (start, end)
        if row.mode_code:
            compiled.kernel_mode[task_id] = row.mode_code
            ways = compiled.staffing.get(task_id)
            own = next(way.mode_code for way in ways if way.code == row.mode_code) if ways else row.mode_code
            if own is not None:
                compiled.selected_mode[task_id] = own
    return out


def _lift_cross_edges(
    compiled: Compiled, positions: dict[str, tuple[int, int]], extra_lo: dict[str, int]
) -> bool:
    """RepairFlow-style fixpoint: raise destination windows of violated cross edges."""
    changed = False
    for edge in compiled.cross_edges:
        src = positions.get(edge.src_task_id)
        dst = positions.get(edge.dst_task_id)
        if src is None or dst is None:
            continue
        src_value = src[1] if anchor_is_end_src(edge.type) else src[0]
        duration = compiled.windows[edge.dst_task_id].duration
        need = src_value + edge.lag_wd - (duration if anchor_is_end_dst(edge.type) else 0)
        if dst[0] < need and need > extra_lo.get(edge.dst_task_id, -1):
            extra_lo[edge.dst_task_id] = need
            changed = True
    return changed


# ---------- post-processing ----------


def _active_edges(program: OKRProgram, compiled: Compiled) -> list[Dependency]:
    active = set(compiled.active)
    return [
        edge
        for edge in program.dependencies
        if edge.hard and edge.src_task_id in active and edge.dst_task_id in active
    ]


def _kernel_capacity(compiled: Compiled) -> tuple[dict[UUID, list[int]], dict[str, dict[UUID, int]]]:
    """Free units per aux and day after fixed blocks, and task demand per aux."""
    horizon = len(compiled.axis)
    free = {aux.id: [aux.pool_size] * horizon for aux in compiled.problem.auxiliary_resources}
    ops = {op.id: op for op in compiled.problem.operations}
    demand: dict[str, dict[UUID, int]] = defaultdict(dict)
    for req in compiled.problem.aux_requirements:
        task_id = compiled.op_task.get(req.operation_id)
        if task_id is not None:
            demand[task_id][req.aux_resource_id] = req.quantity_needed
            continue
        op = ops[req.operation_id]
        start = compiled.index_of(op.earliest_start) if op.earliest_start else 0
        for day in range(start, min(horizon, start + op.base_duration_min)):
            free[req.aux_resource_id][day] -= req.quantity_needed
    for task_id, modes in compiled.mode_demand.items():
        chosen = compiled.kernel_mode.get(task_id)
        if chosen is not None and chosen in modes:
            demand[task_id].update(modes[chosen])
    return free, demand


# Passes of the left shift. Each moves every task as early as the others allow, so a move in one
# pass can free the next; it stops earlier, at the first pass that moves nothing.
_LEFT_SHIFT_PASSES = 30


def left_shift(
    program: OKRProgram, compiled: Compiled, positions: dict[str, tuple[int, int]]
) -> dict[str, tuple[int, int]]:
    """Semi-active compaction: move tasks earlier while every constraint holds.

    Moving a task earlier keeps every outgoing min-lag edge satisfied, so only
    incoming edges, outgoing maximum lags (they grow), the window and resources
    are re-checked. Fixed windows and in-progress work are never moved.
    Objective terms (tardiness, finish times) can only improve.
    """
    edges = _active_edges(program, compiled)
    incoming: dict[str, list[Dependency]] = defaultdict(list)
    capped: dict[str, list[Dependency]] = defaultdict(list)
    for edge in edges:
        incoming[edge.dst_task_id].append(edge)
        if edge.max_lag_wd is not None:
            capped[edge.src_task_id].append(edge)
    free, demand = _kernel_capacity(compiled)
    pos = dict(positions)
    # The kernel books a job's resources over its changeover as well (``changeover_leads``). A job
    # never passes the job before it on its stand, so each lead stays the same while tasks move.
    leads = changeover_leads(compiled, pos)
    for task_id, (start, end) in pos.items():
        for aux_id, units in demand.get(task_id, {}).items():
            for day in range(max(0, start - leads.get(task_id, 0)), end):
                free[aux_id][day] -= units
    for _ in range(_LEFT_SHIFT_PASSES):
        moved = False
        for task_id in sorted(pos, key=lambda t: (pos[t][0], t)):
            window = compiled.windows[task_id]
            if window.fixed:
                continue
            start, end = pos[task_id]
            duration = end - start
            lower = max(window.first_start(duration), 0)
            for edge in incoming[task_id]:
                src = pos[edge.src_task_id]
                value = (src[1] if anchor_is_end_src(edge.type) else src[0]) + edge.lag_wd
                lower = max(lower, value - duration if anchor_is_end_dst(edge.type) else value)
            for edge in capped[task_id]:
                dst = pos[edge.dst_task_id]
                value = (dst[1] if anchor_is_end_dst(edge.type) else dst[0]) - (edge.max_lag_wd or 0)
                lower = max(lower, value - duration if anchor_is_end_src(edge.type) else value)
            lower = max(lower, _changeover_lower(compiled, pos, task_id, start))
            if lower >= start:
                continue
            needs = demand.get(task_id, {})
            lead = leads.get(task_id, 0)
            for aux_id, units in needs.items():
                for day in range(max(0, start - lead), end):
                    free[aux_id][day] += units
            target = _earliest_fit(free, needs, lower, start, duration, lead)
            for aux_id, units in needs.items():
                for day in range(max(0, target - lead), target + duration):
                    free[aux_id][day] -= units
            if target < start:
                pos[task_id] = (target, target + duration)
                moved = True
        if not moved:
            break
    return pos


def _changeover_lower(compiled: Compiled, pos: dict[str, tuple[int, int]], task_id: str, start: int) -> int:
    """Do not pull a task into the changeover that the stand still owes the previous job."""
    place = compiled.stand_task.get(task_id)
    if place is None:
        return 0
    resource_id, state_id = place
    bound = 0
    for other, (other_start, other_end) in pos.items():
        if other == task_id or other_start >= start:
            continue
        other_place = compiled.stand_task.get(other)
        if other_place is None or other_place[0] != resource_id:
            continue
        gap = compiled.changeover_wd.get((resource_id, other_place[1], state_id), 0)
        bound = max(bound, other_end + gap)
    return bound


def _earliest_fit(
    free: dict[UUID, list[int]],
    needs: dict[UUID, int],
    lower: int,
    current: int,
    duration: int,
    lead: int = 0,
) -> int:
    """Earliest start from ``lower`` whose ``[start - lead, start + duration)`` has the units free."""
    candidate = lower
    while candidate < current:
        blocked = -1
        for aux_id, units in needs.items():
            row = free[aux_id]
            for day in range(max(0, candidate - lead), candidate + duration):
                if row[day] < units:
                    blocked = max(blocked, day)
                    break
        if blocked < 0:
            return candidate
        candidate = blocked + lead + 1
    return current


def _final_assignments(
    compiled: Compiled, result: ScheduleResult, positions: dict[str, tuple[int, int]]
) -> list[Assignment]:
    """The kernel's assignments moved to the final dates."""
    rows: list[Assignment] = []
    for row in result.assignments:
        task_id = compiled.op_task.get(row.operation_id) or compiled.crew_task.get(row.operation_id)
        if task_id is not None and task_id in positions:
            start, end = _kernel_span(compiled, task_id, *positions[task_id])
            row = row.model_copy(
                update={"start_time": compiled.offset(start), "end_time": compiled.offset(end)}
            )
        rows.append(row)
    return rows


def _kernel_recheck(
    compiled: Compiled, result: ScheduleResult, final: list[Assignment]
) -> tuple[bool, list[str]]:
    verification = verify_schedule_result(compiled.problem, result.model_copy(update={"assignments": final}))
    return verification.feasible, list(verification.violation_kinds)


def _objective(problem: ScheduleProblem, final: list[Assignment]) -> int:
    """What the solver minimises in ``problem``, for these dates of its operations.

    Total tardiness x (horizon + 1) + makespan. Operations the problem does not have
    (the crew of a job on a changeover stand, which ends with the job) add nothing.
    """
    origin = problem.planning_horizon_start

    def minutes(moment: datetime) -> int:
        return round((moment - origin).total_seconds() / 60.0)

    order_of = {op.id: op.order_id for op in problem.operations}
    ends: dict[UUID, int] = defaultdict(int)
    for row in final:
        order_id = order_of.get(row.operation_id)
        if order_id is not None:
            ends[order_id] = max(ends[order_id], minutes(row.end_time))
    late = sum(max(0, ends[order.id] - minutes(order.due_date)) for order in problem.orders)
    return late * (minutes(problem.planning_horizon_end) + 1) + max(ends.values(), default=0)


def _gap(value: int, bound: int) -> float:
    """The largest share of ``value`` a better plan can save, rounded up: 0.0 only when there is none."""
    return -(-10_000 * (value - bound) // max(1, value)) / 10_000


def _objective_bound(run: SolveRun) -> int | None:
    """The value of ``_objective`` CP-SAT proved no plan of the program can go below, or None.

    A solve of the program, or of a relaxation of it (people as pools), bounds it. A
    restricted one (people chosen beforehand, start windows raised) bounds only its own choice.
    """
    facts = run.result.metadata
    bound = facts.get("scalarized_objective_bound")
    if run.restricted or not isinstance(bound, int | float) or not _minimised_tardiness(run.result):
        return None
    return math.ceil(bound - 1e-6)


def _minimised_tardiness(result: ScheduleResult) -> bool:
    """False when the objective outgrew 64 bits and the kernel minimised the makespan alone."""
    facts = result.metadata
    units = facts.get("objective_bound_units")
    return units == "scalarized_objective" and not facts.get("objective_bigm_overflow_degraded")


# ---------- assembly ----------


def finish_plan(
    program: OKRProgram,
    config: SolveConfig,
    run: SolveRun,
    *,
    scenario_id: str,
    label: str,
    adjustments: Adjustments,
    bound_override: dict[str, dict[str, str]] | None = None,
    positions_override: dict[str, tuple[int, int]] | None = None,
    float_windows: Compiled | None = None,
    whole: list[SolveRun] | None = None,
    unproven: str = "",
) -> PlanResult:
    """``float_windows``: the compile of the program itself when ``run`` solved a
    restricted copy (named people, one mode). Float is measured against its
    windows, so the rows follow from the program and the levers alone
    (``rebuild_rows``). ``whole``: the solves over every choice of people that
    came before such a run, the pooled one first. Their bound is what its plan is
    measured against: the best plan for the people named beforehand is OPTIMAL
    only when no other choice of people can beat it. ``unproven``: what the
    levers rest on that no solve proved; an optimum under them is not one of the
    program."""
    compiled, result = run.compiled, run.result
    status = result.status
    solved = status in (SolverStatus.FEASIBLE, SolverStatus.OPTIMAL) and bool(run.positions)
    positions = run.positions
    kernel_ok, kernel_kinds = False, list[str]()
    gap: float | None = None
    if solved:
        if positions_override is not None:
            positions = positions_override
        elif config.compact:
            positions = left_shift(program, compiled, positions)
        final = _final_assignments(compiled, result, positions)
        kernel_ok, kernel_kinds = _kernel_recheck(compiled, result, final)
        bounds = [bound for bound in map(_objective_bound, [run, *(whole or [])]) if bound is not None]
        if bounds and not unproven:
            # Dates are priced by the due dates of the program itself, as the bounds are: a copy
            # with one mode per task can count the approved finish of that task differently.
            value = _objective((whole[0] if whole else run).compiled.problem, final)
            if value >= max(bounds):
                gap = _gap(value, max(bounds))
    if bound_override is not None:
        bound = bound_override if solved else {}
    else:
        bound = (
            bind_exact(program, compiled, positions, seed=config.seed, time_limit_s=_bind_limit(config)).bound
            if solved
            else {}
        )
    rows = build_rows(program, compiled, positions, bound) if solved else []
    violations = plan_violations(program, compiled, rows, check_plan(program, rows) if solved else [])
    hard = [v for v in violations if v.severity is Severity.HARD]
    ok = solved and kernel_ok and not hard
    claim = _claim(status, ok, config, solved, proof=not run.restricted, optimal=gap == 0.0)
    detail = run.solver_error or ("; ".join(kernel_kinds) if solved and not kernel_ok else "")
    if claim is Claim.FEASIBLE and status is SolverStatus.OPTIMAL:
        detail = _why_not_optimal(run, unproven)
    if status is SolverStatus.TIMEOUT and not solved and not detail:
        detail = "no plan found within the solver time limit"
        if run.restricted:
            detail += "; the model was restricted heuristically (fixpoint lifts or skill binding)"
    if result.metadata.get("unsupported_model") == "modes":
        claim = Claim.UNSUPPORTED_MODEL
        detail = detail or str(result.metadata.get("detail") or "")
    if status is SolverStatus.INFEASIBLE and claim is not Claim.INFEASIBLE:
        detail = detail or (
            "no plan found, but infeasibility is NOT proven: "
            + (
                "the model was restricted heuristically (fixpoint lifts or skill binding)"
                if run.restricted
                else "heuristic solver"
            )
        )
    outcome = Outcome(
        ok=ok,
        claim=claim,
        solver_status=status.value,
        solver_config=config.solver_config(),
        kernel_verified=kernel_ok,
        domain_hard_violations=len(hard),
        gap=gap if ok else None,
        detail=detail,
    )
    if rows:
        _mark_critical(program, float_windows or compiled, rows)
    kpi = compute_kpi(program, compiled, rows) if rows else None
    config_payload = {"solve": asdict(config), "adjustments": asdict(adjustments)}
    plan_result = PlanResult(
        scenario_id=scenario_id,
        label=label,
        tasks=rows,
        violations=violations,
        outcome=outcome,
        kpi=kpi,
        metadata={
            "iterations": run.iterations,
            "edge_mode": compiled.edge_mode,
            "kernel_operations": len(compiled.problem.operations),
            "kernel_edges": len(compiled.problem.precedence_edges),
            "kernel_orders": len(compiled.problem.orders),
            "axis_days": len(compiled.axis),
            "solve_ms": result.duration_ms,
            "determinism_violated": bool(result.metadata.get("determinism_violated", False)),
            "infeasible_windows": compiled.infeasible_windows[:20],
        },
    )
    plan_result.evidence = evidence_stamp(
        input_hash=fingerprint(program),
        config=config_payload,
        data_provenance=program.provenance.kind.value,
        extra={"plan_hash": plan_hash(plan_result)},
    )
    made_here(plan_result)
    return plan_result


def plan_violations(
    program: OKRProgram, compiled: Compiled, rows: list[TaskPlan], checked: list[Violation]
) -> list[Violation]:
    """The findings stored with a plan: the checker's on its rows, then the solver's own caveats."""
    violations = list(checked)
    if compiled.approximated:
        violations.append(
            Violation(
                code="APPROXIMATED_RELATION",
                severity=Severity.WARNING,
                message=f"{len(compiled.approximated)} max-lag relations only checked, not solved",
                task_ids=sorted({e.dst_task_id for e in compiled.approximated})[:20],
            )
        )
    return violations


def rebuild_rows(program: OKRProgram, result: PlanResult) -> tuple[list[TaskPlan], Compiled]:
    """Rows the planner writes for the dates, modes and people that ``result`` names.

    Only ``task_id``, ``start``, ``finish``, ``mode_code`` and ``bound`` are read
    from the stored rows; every other field comes from the program and the
    stored levers, the way ``finish_plan`` derives it. The publish gate
    requires the stored rows to equal these. Raises ``ValueError``,
    ``KeyError`` or ``TypeError`` when the stored rows or levers cannot be
    read against the program.
    """
    config = result.evidence.get("config")
    solve = config.get("solve") if isinstance(config, dict) else None
    stored_mode = solve.get("edge_mode", "native") if isinstance(solve, dict) else "native"
    edge_mode: EdgeMode
    if stored_mode == "native":
        edge_mode = "native"
    elif stored_mode == "windows":
        edge_mode = "windows"
    else:
        raise ValueError(f"unknown edge mode {stored_mode!r}")
    adjustments = adjustments_of(result)
    compiled = compile_program(
        program, edge_mode=edge_mode, extra_hi=adjustments.extra_hi, last_start=adjustments.last_start
    )
    axis = compiled.axis
    stored = {row.task_id: row for row in result.tasks}
    positions: dict[str, tuple[int, int]] = {}
    bound: dict[str, dict[str, str]] = {}
    for task in program.tasks:
        if task.status is TaskStatus.DONE:
            continue
        row = stored[task.id]
        if task.status is TaskStatus.IN_PROGRESS:
            start, end = compiled.windows[task.id].lo, axis.boundary_after(row.finish)
        elif task.duration_wd == 0:
            start = end = axis.boundary_after(row.finish)
        else:
            start, end = axis.index_on_or_after(row.start), axis.boundary_after(row.finish)
        positions[task.id] = (start, end)
        if task.modes and row.mode_code in {mode.code for mode in task.modes}:
            compiled.selected_mode[task.id] = str(row.mode_code)
        if end > start:
            skills = {d.skill_id for d in task.demands_for(compiled.selected_mode.get(task.id))}
            bound[task.id] = {skill: person for skill, person in row.bound.items() if skill in skills}
    rows = build_rows(program, compiled, positions, bound)
    if rows:
        _mark_critical(program, compiled, rows)
    return rows, compiled


def plan_hash(result: PlanResult) -> str:
    """Hash of the plan content (dates, binding, violations, verdict); labels excluded."""
    return fingerprint(result.model_dump(mode="json", include={"tasks", "violations", "outcome"}))


def _claim(
    status: SolverStatus, ok: bool, config: SolveConfig, solved: bool, *, proof: bool, optimal: bool = False
) -> Claim:
    """``optimal``: the plan meets the bound CP-SAT proved over every choice (``_objective_bound``)."""
    if status is SolverStatus.INFEASIBLE:
        # Only exact CP-SAT on the unrestricted model proves infeasibility.
        return Claim.INFEASIBLE if proof and config.solver == "cpsat" else Claim.ERROR
    if not solved:
        return Claim.ERROR
    if not ok:
        return Claim.REJECTED
    if config.solver == "greedy":
        return Claim.HEURISTIC_FEASIBLE
    # The bound is one of the kernel objective on the compiled problem; the left-shift can only
    # improve that objective, so the plan as published is measured, not the raw solution.
    return Claim.OPTIMAL if optimal else Claim.FEASIBLE


def _why_not_optimal(run: SolveRun, unproven: str) -> str:
    """The solver finished with an optimum that is not one of the program: what it left out."""
    if run.iterations > 1:
        return (
            f"windows edge mode raised start windows over {run.iterations} passes: "
            "the last solve is optimal for those windows only, so optimality is not proven"
        )
    if unproven:
        return unproven
    if run.restricted:
        return "the best plan for the people named; a better choice of people is not ruled out"
    return "the objective does not fit 64 bits: the kernel minimised the makespan only"


def build_rows(
    program: OKRProgram,
    compiled: Compiled,
    positions: dict[str, tuple[int, int]],
    bound: dict[str, dict[str, str]],
) -> list[TaskPlan]:
    axis = compiled.axis
    refs = program.reference_dates()
    ref_index = reference_index(compiled, program)
    rows: list[TaskPlan] = []
    for task in program.tasks:
        reference = refs.get(task.id)
        if task.status is TaskStatus.DONE:
            assert task.actual_start is not None and task.actual_finish is not None
            start, finish = task.actual_start, task.actual_finish
            s_idx, e_idx = compiled.fixed_anchor[task.id]
            s_idx = s_idx or 0
            e_idx = e_idx or 0
        else:
            s_idx, e_idx = positions[task.id]
            if task.duration_wd == 0:
                start = finish = axis.event_date(e_idx)
            else:
                start = axis.start_date(s_idx)
                finish = axis.finish_date(s_idx, e_idx)
            if task.status is TaskStatus.IN_PROGRESS and task.actual_start is not None:
                start = task.actual_start
        shift = s_idx - ref_index[task.id] if task.id in ref_index and task.id in positions else None
        mode_code = compiled.selected_mode.get(task.id)
        chosen = next((mode for mode in task.modes if mode.code == mode_code), None)
        demand_ids = [
            demand.resource_id or demand.skill_id or ""
            for demand in (chosen.demands if chosen is not None else [])
        ]
        rows.append(
            TaskPlan(
                task_id=task.id,
                project_id=task.project_id,
                name=task.name,
                start=start,
                finish=finish,
                duration_wd=chosen.duration_wd if chosen is not None else task.duration_wd,
                status=task.status,
                is_milestone=task.duration_wd == 0,
                mode_code=mode_code,
                demand_ids=demand_ids,
                bound=bound.get(task.id, {}),
                start_index=s_idx,
                end_index=e_idx,
                reference_start=reference[0] if reference else None,
                reference_finish=reference[1] if reference else None,
                shift_wd=shift,
            )
        )
    return rows


def _mark_critical(program: OKRProgram, compiled: Compiled, rows: list[TaskPlan]) -> None:
    """Precedence + resource links of the final plan; zero float = critical."""
    by_id = {row.task_id: row for row in rows if row.task_id in compiled.windows}
    durations = {task_id: row.end_index - row.start_index for task_id, row in by_id.items()}
    arcs: list[tuple[str, str, int]] = []
    for edge in _active_edges(program, compiled):
        # The compiler's rule for started work: a link into its start is history, and a link
        # from its actual start is a bound already in the successor's window, not an arc from
        # the row (which starts at index 0 of the axis, not at the actual start).
        if edge.dst_task_id in compiled.fixed_anchor and not anchor_is_end_dst(edge.type):
            continue
        if edge.src_task_id in compiled.fixed_anchor and not anchor_is_end_src(edge.type):
            continue
        d_src, d_dst = durations[edge.src_task_id], durations[edge.dst_task_id]
        base = {"FS": d_src, "SS": 0, "FF": d_src - d_dst, "SF": -d_dst}[edge.type.value]
        arcs.append((edge.src_task_id, edge.dst_task_id, base + edge.lag_wd))
    arcs.extend(_resource_links(program, by_id, compiled))
    lower = {task_id: row.start_index for task_id, row in by_id.items()}
    upper = {task_id: compiled.windows[task_id].last_end(durations[task_id]) for task_id in by_id}
    result = cpm(durations, arcs, lower, upper_end=upper)
    for task_id, row in by_id.items():
        slack = result.late_start[task_id] - row.start_index
        row.total_float_wd = slack
        row.critical = slack <= 0


def _resource_links(
    program: OKRProgram, rows: dict[str, TaskPlan], compiled: Compiled | None = None
) -> list[tuple[str, str, int]]:
    """A -> B when B takes a resource exactly when A releases it.

    A job on a changeover stand takes its resources with the changeover before
    it (``changeover_leads``), so B may start that much later than A ends. On
    the stand itself B may also start exactly when the changeover after A ends:
    that gap is owed to A, so the link carries it.
    """
    users: dict[str, list[TaskPlan]] = defaultdict(list)
    tasks = {task.id: task for task in program.tasks}
    spans = {task_id: (row.start_index, row.end_index) for task_id, row in rows.items()}
    leads = changeover_leads(compiled, spans) if compiled is not None else {}
    for task_id, row in rows.items():
        for demand in tasks[task_id].demands_for(row.mode_code):
            key = demand.resource_id or row.bound.get(demand.skill_id or "") or ""
            if key:
                users[key].append(row)
    links: list[tuple[str, str, int]] = []
    for group in users.values():
        by_end: dict[int, list[TaskPlan]] = defaultdict(list)
        for row in group:
            by_end[row.end_index].append(row)
        for row in group:
            lead = leads.get(row.task_id, 0)
            for previous in by_end.get(row.start_index - lead, []):
                if previous.task_id != row.task_id and previous.end_index > previous.start_index:
                    span = previous.end_index - previous.start_index
                    links.append((previous.task_id, row.task_id, span + lead))
    if compiled is not None and compiled.stand_task:
        links.extend(_changeover_links(compiled, rows))
    return links


def _changeover_links(compiled: Compiled, rows: dict[str, TaskPlan]) -> list[tuple[str, str, int]]:
    """A -> B on a changeover stand when B starts exactly when the changeover after A ends."""
    jobs: dict[str, list[TaskPlan]] = defaultdict(list)
    for task_id, (resource_id, _state) in compiled.stand_task.items():
        job = rows.get(task_id)
        if job is not None and job.end_index > job.start_index:
            jobs[resource_id].append(job)
    links: list[tuple[str, str, int]] = []
    for resource_id, sequence in jobs.items():
        sequence.sort(key=lambda item: (item.start_index, item.task_id))
        for previous, current in zip(sequence, sequence[1:], strict=False):
            states = (compiled.stand_task[previous.task_id][1], compiled.stand_task[current.task_id][1])
            gap = compiled.changeover_wd.get((resource_id, *states), 0)
            if gap > 0 and current.start_index == previous.end_index + gap:
                span = previous.end_index - previous.start_index
                links.append((previous.task_id, current.task_id, span + gap))
    return links


def lateness_targets(program: OKRProgram) -> dict[str, tuple[date | None, bool]]:
    """Per task: the date lateness is counted from, and whether it is a directive (hard) one.

    The planned (due) date of the task when it has one: an accepted plan never
    misses a deadline, so with both dates only the due date can show lateness.
    A task its OKR ends with (``model.okr_ends``) takes the planned date of the OKR,
    as the solver's objective gives it (``compiler._soft_due``).
    Otherwise the tightest hard finish of the task (deadline or "finish no later than").
    """
    ends = okr_ends(program)
    project_due = {project.id: project.due_date for project in program.projects}
    out: dict[str, tuple[date | None, bool]] = {}
    for task in program.tasks:
        okr_due = project_due.get(task.project_id) if task.id in ends else None
        if task.due_date is not None:
            out[task.id] = (task.due_date, False)
        elif okr_due is not None:
            out[task.id] = (okr_due, False)
        else:
            out[task.id] = (task.hard_finish, task.hard_finish is not None)
    return out


def compute_kpi(program: OKRProgram, compiled: Compiled, rows: list[TaskPlan]) -> KPI:
    by_id = {row.task_id: row for row in rows}
    project_finish: dict[str, Any] = {}
    for row in rows:
        current = project_finish.get(row.project_id)
        if current is None or row.finish > current:
            project_finish[row.project_id] = row.finish
    milestones: list[MilestoneKPI] = []
    tardiness = 0
    late = 0
    # Working days counted the way the checker counts them, also before the
    # status date: a target missed in the past is not clipped at the axis.
    counter = DayCounter(program_calendar(program))
    targets = lateness_targets(program)
    for task in program.tasks:
        target, hard = targets[task.id]
        if task.duration_wd != 0 and target is None:
            continue
        row = by_id[task.id]
        lateness = 0
        if target is not None and row.finish > target:
            late_by = counter.boundary_after(row.finish) - counter.boundary_after(max(target, counter.origin))
            lateness = max(1, late_by)
            late += 1
            tardiness += lateness
        milestones.append(
            MilestoneKPI(
                task_id=task.id,
                name=task.name,
                date=row.finish,
                target=target,
                hard=hard,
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
        late_count=late,
        tardiness_wd=tardiness,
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
    """Daily demand of each skill against the calendars of everyone who has it.

    A person holds capacity in every pool of their skills, the same way the
    kernel bounds each pool. Days count up to the end of the plan.
    """
    tasks = {task.id: task for task in program.tasks}
    last = min(len(compiled.axis), max((row.end_index for row in rows), default=0))
    demand: dict[str, list[int]] = {}
    for row in rows:
        task = tasks[row.task_id]
        if task.status is TaskStatus.DONE:
            continue
        for item in task.demands_for(row.mode_code):
            if item.skill_id is None:
                continue
            profile = demand.setdefault(item.skill_id, [0] * last)
            for day in range(max(0, row.start_index), min(last, row.end_index)):
                profile[day] += item.units
    pools: list[PoolKPI] = []
    tight = [False] * last
    for skill_id in sorted(demand):
        members = [r.id for r in program.resources if skill_id in r.skills]
        available = [sum(compiled.availability[m][day] for m in members) for day in range(last)]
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
