"""Facade: compile -> SynAPS solve -> decode -> compact -> double check -> second look -> evidence.

A plan is accepted (``outcome.ok``) only when a solver found it, the SynAPS FeasibilityChecker
passes on the FINAL assignments, and the independent domain checker reports no hard violation.

People are chosen in up to three steps. The dates are solved with every skill
demand booked on its group, a relaxation of the program; ``binding`` then names
one person per skill. When no choice of people fits those dates, the dates are
solved again for the people that fit best (step 2), and when that gives no plan,
or one the bound does not prove, the choice of people goes into the solve itself
(step 3).

Then a second model of the program, written from the rules and not from the kernel's problem
(``second_model``), looks for a better plan and bounds the objective from below. A bound proved
over every choice of people, by either model, is what the plan is measured against: OPTIMAL is a
plan that meets one, INFEASIBLE a program that one of the models proved to have no plan, and
``Outcome.proofs`` says how many of the two did.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from synaps.model import Assignment, ScheduleProblem, ScheduleResult, SolverStatus
from synaps.portfolio import PortfolioValidationError, solve_schedule
from synaps.validation import verify_schedule_result

from synaps_programplan.binding import bind_exact
from synaps_programplan.checker import check_plan
from synaps_programplan.compaction import compact, decided_links
from synaps_programplan.compiler import (
    MAX_WAYS,
    Compiled,
    EdgeMode,
    Way,
    anchor_is_end_dst,
    anchor_is_end_src,
    changeover_leads,
    compile_program,
    named_ways,
    reference_index,
    staffed_ways,
)
from synaps_programplan.cpm import cpm
from synaps_programplan.evidence import evidence_stamp, fingerprint
from synaps_programplan.kpi import compute_kpi
from synaps_programplan.levers import Adjustments, adjustments_of
from synaps_programplan.model import OKRProgram, TaskStatus, anchor_offset
from synaps_programplan.result import (
    REFUTED_PROOF,
    Claim,
    Outcome,
    PlanResult,
    Severity,
    TaskPlan,
    Violation,
)
from synaps_programplan.second_model import LOOKS_CLOCK, Schedule, SecondLook, second_look
from synaps_programplan.signing import made_here

Objective = Literal["due", "finish", "stability"]


# CP-SAT takes a 32-bit seed: the command line and the API refuse a larger one up front.
MAX_SEED = 2**31 - 1
# Below this limit (seconds) the kernel does not spend time on a greedy plan to start CP-SAT from.
_GREEDY_START_FROM_S = 5
# The most solves of the kernel in one plan: for the groups, for the people named, for every choice
# of people, for the people that one chose. Each runs up to this many time limits by the clock.
_KERNEL_SOLVES, _KERNEL_CLOCK = 4, 2


@dataclass(frozen=True)
class SolveConfig:
    solver: Literal["cpsat", "greedy"] = "cpsat"
    time_limit_s: int = 20
    seed: int = 42
    objective: Objective = "finish"
    edge_mode: EdgeMode = "native"
    max_fixpoint_iter: int = 30
    compact: bool = True

    @property
    def longest_s(self) -> int:
        """Seconds by the clock after which a plan of these settings is stuck, not slow.

        ``time_limit_s`` limits the work of one solve, and a plan can take several (``_solve``, then
        the second model). Each stops by the clock at the latest: this is the sum of those stops,
        with a minute for the work between them. A plan usually takes a small part of it.
        """
        passes = self.max_fixpoint_iter if self.edge_mode == "windows" else 1
        kernel = _KERNEL_SOLVES * passes * _KERNEL_CLOCK * self.time_limit_s + _bind_limit(self)
        # The stability objective plans once more when the approved starts leave no plan.
        rounds = 2 if self.objective == "stability" else 1
        return math.ceil(rounds * (kernel + LOOKS_CLOCK * self.time_limit_s)) + 60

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
class SolveRun:
    """One solve: the problem, the solver's answer and the dates read from it, compacted."""

    compiled: Compiled
    result: ScheduleResult
    positions: dict[str, tuple[int, int]]
    iterations: int
    solver_error: str = ""
    # Solved over a part of the choices only (people named beforehand, start windows raised):
    # neither INFEASIBLE nor the bound says anything about the program.
    restricted: bool = False

    @property
    def solved(self) -> bool:
        return bool(self.positions) and self.result.status in (SolverStatus.FEASIBLE, SolverStatus.OPTIMAL)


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
    any_plan: bool = False,
) -> PlanResult:
    """``warm_start``: an accepted plan whose dates seed CP-SAT (a hint, not a constraint).
    ``unproven``: what the levers rest on that no solve proved: an optimum under them is not one
    of the program. ``any_plan``: the caller asks whether there is a plan, not for the best one,
    so an accepted plan gets no second look. Raises ``NothingToPlan`` when every task is finished.

    The stability objective is the total delay of the tasks against their approved finishes. It
    asks every task to hold its approved start as well (``approved_dates``), unless the levers
    name other dates. A hold is a wish, not a requirement of the program: when it leaves no plan,
    the plan is made without it (``starts_held`` in the metadata), and only that second solve can
    say INFEASIBLE.
    """
    if all(task.status is TaskStatus.DONE for task in program.tasks):
        raise NothingToPlan
    config = config or SolveConfig()
    levers = adjustments or Adjustments()
    hint = None
    if warm_start is not None and warm_start.outcome.ok:
        hint = {row.task_id: (row.start_index, row.end_index) for row in warm_start.tasks}
    if config.objective == "stability" and levers.due_override is None:
        ends, starts = approved_dates(program, levers)
        levers = replace(levers, due_override=ends, hold=starts)

    def planned(under: Adjustments) -> PlanResult:
        answer = _solve(program, config, under, hint)
        first = _judge(program, config, answer.run, answer.people)
        look = _look_again(program, config, under, first, any_plan=any_plan)
        return _finish(
            program,
            config,
            answer,
            _better(program, config, under, first, look) or first,
            look,
            scenario_id=scenario_id,
            label=label,
            adjustments=under,
            unproven=unproven,
        )

    result = planned(levers)
    if result.outcome.ok or not levers.hold:
        return result
    held = result.outcome.claim.value
    result = planned(replace(levers, hold={}))
    result.metadata["starts_held"] = {"held": False, "claim": held}
    return result


def approved_dates(program: OKRProgram, levers: Adjustments) -> tuple[dict[str, int], dict[str, int]]:
    """Per open task with approved dates: the end its delay counts from, and the start to hold.

    The end is the approved start plus the days the work takes: as the approved dates have it
    when that is one of its execution modes, in its shortest mode otherwise. The start is the
    approved one, or the latest one its bounds still allow (``holdable``).
    """
    base = compile_program(program, levers)
    tasks = {task.id: task for task in program.tasks}
    refs = program.reference_dates()
    ends: dict[str, int] = {}
    starts: dict[str, int] = {}
    for task_id, ref in reference_index(base, program).items():
        window = base.windows[task_id]
        if window.fixed:
            continue
        approved = base.axis.boundary_after(refs[task_id][1]) - ref
        known = approved in {mode.duration_wd for mode in tasks[task_id].modes}
        ends[task_id] = ref + (approved if known else window.duration)
        starts[task_id] = ref
    return ends, holdable(program, base, starts)


def holdable(program: OKRProgram, compiled: Compiled, starts: dict[str, int]) -> dict[str, int]:
    """``starts``, each no later than the windows and the links let its task start at all.

    One hold that no dates can keep takes all the others with it (``plan``): a deadline brought
    before the approved finish, or a task moved earlier by hand, asks the work before it to give
    way, and only as far as it has to. Resources are left aside, and execution modes are read the
    way that asks the least.
    """
    windows = compiled.windows
    arcs: list[tuple[str, str, int]] = []
    for edge in decided_links(program, compiled):
        src, dst = edge.src_task_id, edge.dst_task_id
        least = anchor_offset(edge.type, windows[src].duration, windows[dst].longest)
        arcs.append((src, dst, least + edge.lag_wd))
        if edge.max_lag_wd is not None:
            most = anchor_offset(edge.type, windows[src].longest, windows[dst].duration)
            arcs.append((dst, src, -(most + edge.max_lag_wd)))
    latest = cpm(
        {task_id: window.duration for task_id, window in windows.items()},
        arcs,
        {},
        upper_end={task_id: window.last_end(window.duration) for task_id, window in windows.items()},
        project_end=len(compiled.axis),
    ).late_start
    return {task_id: min(start, latest[task_id]) for task_id, start in starts.items()}


@dataclass
class _Answer:
    """What the kernel's solves gave: the run to publish, its people and how they were chosen."""

    run: SolveRun
    people: dict[str, dict[str, str]] = field(default_factory=dict)
    facts: dict[str, Any] = field(default_factory=dict)
    # The solves over every choice of people that came before ``run``, the pooled one first: the
    # best plan for people named beforehand is the best one only when no other choice beats it.
    whole: list[SolveRun] = field(default_factory=list)

    @property
    def solves(self) -> list[SolveRun]:
        return [*self.whole, self.run]

    def bound(self, config: SolveConfig) -> int | None:
        """The highest bound of the kernel on every plan of the program."""
        bounds = [_objective_bound(solve, config) for solve in self.solves]
        return max((bound for bound in bounds if bound is not None), default=None)

    @property
    def no_plan(self) -> bool:
        """The kernel proved that the program has no plan; the greedy solver proves nothing."""
        return any(
            solve.result.status is SolverStatus.INFEASIBLE and not solve.restricted for solve in self.solves
        )


def _solve(
    program: OKRProgram, config: SolveConfig, levers: Adjustments, hint: dict[str, tuple[int, int]] | None
) -> _Answer:
    run = solve_positions(program, config, levers, hint=hint)
    if not run.solved:
        return _Answer(run)
    binding = bind_exact(
        program, run.compiled, run.positions, seed=config.seed, time_limit_s=_bind_limit(config)
    )
    if binding.exact:
        return _Answer(run, binding.bound, {"skill_binding": "exact"})
    # A group that holds the demand does not prove that people can be named
    # (three 0.6-FTE jobs on two people, a job split across two vacations), so
    # every inexact binding is solved again with the people it named.
    named = _named_rerun(program, config, levers, binding.full, run)
    people, how, whole = binding.full, "two_phase", [run]
    value = _value(named, config) if named.solved else None
    floor = _objective_bound(run, config)
    if value is None or floor is None or value > floor:
        # Those people cannot do the work in time, or others may do it sooner: the choice of people
        # goes into the solve itself, which finds such a plan or proves that there is none.
        staffed = _staffed_rerun(
            program,
            config,
            levers,
            named.positions or run.positions,
            run.compiled,
            most=MAX_WAYS if value is None else IMPROVED_WAYS,
        )
        if staffed is not None:
            other, others, choice = staffed
            whole.append(choice)
            if value is None or (other.solved and _value(other, config) < value):
                named, people, how = other, others, "in_solve"
    facts = {"skill_binding": how, "binding_overload_units": binding.overload_units}
    return _Answer(named, people, facts, whole)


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


def _value(run: SolveRun, config: SolveConfig) -> int:
    """The objective (``_objective``) of the dates of ``run``."""
    final = _final_assignments(run.compiled, run.result.assignments, run.positions)
    return _objective(run.compiled.problem, final, config)


def _named_rerun(
    program: OKRProgram,
    config: SolveConfig,
    levers: Adjustments,
    people: dict[str, dict[str, str]],
    pooled: SolveRun,
) -> SolveRun:
    """Step 2: no exact binding for the pooled dates - solve again with the people it named.

    The binding minimises overload, so the kernel only has to move the few
    tasks that collide. A task with execution modes keeps the mode its people
    were named for. The run is marked ``restricted``: the chosen people and
    modes are a heuristic decision, so an INFEASIBLE answer here proves nothing,
    and an optimum is the best plan for these people only.
    """
    ways = named_ways(program, pooled.compiled, people, pooled.compiled.selected_mode)
    named = solve_positions(program, config, levers, hint=pooled.positions, ways=ways)
    named.restricted = True
    return named


# Step 3 looks for a better plan than step 2 has only on programmes with this many ways to staff
# their tasks or fewer (two study OKR have 84). There one solve over dates and people settles the
# choice in well under a second, as a rule; on the demonstration programme (168 ways) it returns
# worse dates than step 2 in the same time. A count, not a time: the plan must not depend on the
# speed of the machine.
IMPROVED_WAYS = 100


def _staffed_rerun(
    program: OKRProgram,
    config: SolveConfig,
    levers: Adjustments,
    positions: dict[str, tuple[int, int]],
    pooled: Compiled,
    *,
    most: int,
) -> tuple[SolveRun, dict[str, dict[str, str]], SolveRun] | None:
    """Step 3: dates and people in one solve, when step 2 found no plan or not a proven one.

    Every way to staff a task becomes a kernel mode (``compiler.staffed_ways``),
    so nobody is chosen beforehand: INFEASIBLE is a proof, and so is OPTIMAL.
    On a changeover stand the kernel does not hold those people over the
    changeover. When the checker finds one of them busy there, the dates are
    solved again with the people this solve chose, as in step 2.

    Returns the run to publish, its people and the solve over every choice of
    people. None when step 3 cannot run (a solver without modes, more than
    ``most`` ways to staff the tasks) or settles nothing.
    """
    if config.solver != "cpsat":
        return None
    ways = staffed_ways(program, pooled)
    if not ways or sum(map(len, ways.values())) > most:
        return None
    unstaffed = [task_id for task_id, choice in ways.items() if not choice]
    if unstaffed:
        # Each skill has someone, but no choice of people carries the task's demands together.
        empty = ScheduleResult(solver_name="precheck", status=SolverStatus.INFEASIBLE)
        detail = "; ".join(f"{task_id}: no choice of people covers its demands" for task_id in unstaffed[:5])
        proof = SolveRun(pooled, empty, {}, 1, detail)
        return proof, {}, proof
    run = solve_positions(program, config, levers, hint=positions, ways=ways)
    if not run.solved:
        proven = run.result.status is SolverStatus.INFEASIBLE and not run.restricted
        return (run, {}, run) if proven else None
    people = {task_id: run.compiled.picked[task_id].people for task_id in ways}
    rows = build_rows(program, run.compiled, run.positions, people)
    if any(violation.severity is Severity.HARD for violation in check_plan(program, rows)):
        again = _named_rerun(program, config, levers, people, run)
        return (again, people, run) if again.solved else None
    return run, people, run


def solve_positions(
    program: OKRProgram,
    config: SolveConfig,
    levers: Adjustments,
    *,
    hint: dict[str, tuple[int, int]] | None = None,
    ways: dict[str, list[Way]] | None = None,
) -> SolveRun:
    extra_lo = dict(levers.extra_lo)
    iterations = 0
    while True:
        iterations += 1
        compiled = compile_program(
            program,
            replace(levers, extra_lo=extra_lo),
            edge_mode=config.edge_mode,
            finish=config.objective == "finish",
            ways=ways,
        )
        raised = iterations > 1
        if compiled.infeasible_windows:
            empty = ScheduleResult(solver_name="precheck", status=SolverStatus.INFEASIBLE)
            detail = "; ".join(compiled.infeasible_windows[:5])
            return SolveRun(compiled, empty, {}, iterations, detail, restricted=raised)
        try:
            result = _kernel_solve(compiled, config, hint)
        except PortfolioValidationError as exc:
            rejected = ScheduleResult(solver_name=config.solver_config(), status=SolverStatus.ERROR)
            return SolveRun(compiled, rejected, {}, iterations, f"kernel rejected plan: {exc}")
        if result.status is SolverStatus.ERROR:
            detail = str(
                result.metadata.get("detail") or result.metadata.get("error") or "kernel solver error"
            )
            return SolveRun(compiled, result, {}, iterations, detail)
        if result.status not in (SolverStatus.FEASIBLE, SolverStatus.OPTIMAL):
            return SolveRun(compiled, result, {}, iterations, restricted=raised)
        positions = _positions(compiled, result.assignments)
        lifted = bool(compiled.cross_edges) and _lift_cross_edges(compiled, positions, extra_lo)
        if not lifted or iterations >= config.max_fixpoint_iter:
            if config.compact:
                positions = compact(program, compiled, positions, levers.due_override)
            return SolveRun(compiled, result, positions, iterations, restricted=raised)


def _kernel_solve(
    compiled: Compiled, config: SolveConfig, hint: dict[str, tuple[int, int]] | None
) -> ScheduleResult:
    """One solve of the compiled problem. CP-SAT gets the closures as frozen work, so they take
    no part in the search or in the objective; the greedy solver gets them as operations."""
    if config.solver == "greedy":
        return solve_schedule(
            compiled.whole, solver_config=config.solver_config(), solve_kwargs={}, verify_feasibility=True
        )
    kwargs = config.solve_kwargs()
    start = _assignments(compiled, hint) if hint else _greedy_start(compiled, config)
    if start:
        kwargs["warm_start_assignments"] = start
    closed = compiled.closures
    if closed.operations:
        kwargs["frozen_assignments"] = closed.assignments
        kwargs["frozen_context_operations"] = closed.operations
        kwargs["frozen_aux_requirements"] = [*compiled.problem.aux_requirements, *closed.requirements]
    return solve_schedule(
        compiled.problem, solver_config=config.solver_config(), solve_kwargs=kwargs, verify_feasibility=True
    )


def _greedy_start(compiled: Compiled, config: SolveConfig) -> list[Assignment]:
    """The greedy plan CP-SAT starts from. The kernel makes one of its own, but without the
    closures: it does not show them to its greedy solver."""
    problem = compiled.problem
    if (
        config.time_limit_s < _GREEDY_START_FROM_S
        or not compiled.closures.operations
        or any(operation.modes for operation in problem.operations)
    ):
        return []
    known = {operation.id for operation in problem.operations}
    greedy = solve_schedule(compiled.whole, solver_config="GREED", solve_kwargs={}, verify_feasibility=False)
    return [row for row in greedy.assignments if row.operation_id in known]


def _assignments(compiled: Compiled, positions: dict[str, tuple[int, int]]) -> list[Assignment]:
    """The kernel's assignments for these dates; a task without dates has none."""
    out: list[Assignment] = []
    for op in compiled.problem.operations:
        span = _kernel_span(compiled, op.id, positions)
        if span is None:
            if op.id in compiled.op_task or op.id in compiled.crew_task or op.id in compiled.okr_op:
                continue
            start = compiled.index_of(op.earliest_start) if op.earliest_start else 0
            span = (start, start + op.base_duration_min)
        out.append(
            Assignment(
                operation_id=op.id,
                work_center_id=op.eligible_wc_ids[0],
                start_time=compiled.offset(span[0]),
                end_time=compiled.offset(span[1]),
            )
        )
    return out


def _kernel_span(
    compiled: Compiled, operation: UUID, positions: dict[str, tuple[int, int]]
) -> tuple[int, int] | None:
    """The kernel interval of an operation in a plan with these dates; None when they do not give it.

    The finish of an OKR is the last minute of its last day, a milestone the minute beside its
    boundary (``TaskWindow.minute``).
    """
    ends = compiled.okr_op.get(operation)
    if ends is not None:
        if any(task_id not in positions for task_id in ends):
            return None
        end = max(positions[task_id][1] + compiled.windows[task_id].opens for task_id in ends)
        return end - 1, end
    task_id = compiled.op_task.get(operation) or compiled.crew_task.get(operation)
    if task_id is None or task_id not in positions:
        return None
    start, end = positions[task_id]
    window = compiled.windows[task_id]
    return (start, end) if window.duration else window.minute(end)


def _positions(compiled: Compiled, assignments: list[Assignment]) -> dict[str, tuple[int, int]]:
    """Dates per task, and the way each task is done (``Compiled.pick``)."""
    out: dict[str, tuple[int, int]] = {}
    for row in assignments:
        task_id = compiled.op_task.get(row.operation_id)
        chosen = task_id or compiled.crew_task.get(row.operation_id)
        if chosen is not None and row.mode_code:
            compiled.pick(chosen, next(way for way in compiled.ways[chosen] if way.code == row.mode_code))
        if task_id is None:
            continue
        start, end = compiled.index_of(row.start_time), compiled.index_of(row.end_time)
        window = compiled.windows[task_id]
        boundary = start if window.opens else end
        out[task_id] = (start, end) if window.duration else (boundary, boundary)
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


# ---------- the plan against the objective ----------


def _final_assignments(
    compiled: Compiled, solved: list[Assignment], positions: dict[str, tuple[int, int]]
) -> list[Assignment]:
    """The kernel's assignments moved to the final dates."""
    rows: list[Assignment] = []
    for row in solved:
        span = _kernel_span(compiled, row.operation_id, positions)
        if span is not None:
            row = row.model_copy(
                update={"start_time": compiled.offset(span[0]), "end_time": compiled.offset(span[1])}
            )
        rows.append(row)
    return rows


def _kernel_recheck(
    compiled: Compiled, result: ScheduleResult, final: list[Assignment]
) -> tuple[bool, list[str]]:
    """The checker of the kernel on the final dates, with the closures among the operations."""
    placed = {row.operation_id for row in final}
    closed = [row for row in compiled.closures.assignments if row.operation_id not in placed]
    verification = verify_schedule_result(
        compiled.whole, result.model_copy(update={"assignments": [*final, *closed]})
    )
    return verification.feasible, list(verification.violation_kinds)


def _objective(problem: ScheduleProblem, final: list[Assignment], config: SolveConfig) -> int:
    """What the plan minimises in ``problem``, for these dates of its operations.

    As the kernel weighs it, total tardiness x (horizon + 1) + makespan: lateness first, the
    finish of the program second. The stability objective is the lateness alone: the finish only
    settles ties in the search, and ``compact`` gives those days back to the approved dates.
    Assignments of operations the problem does not have (closures) add nothing.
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
    finish = 0 if config.objective == "stability" else max(ends.values(), default=0)
    return late * (minutes(problem.planning_horizon_end) + 1) + finish


def _gap(value: int, bound: int) -> float:
    """The largest share of ``value`` a better plan can save, rounded up: 0.0 only when there is none."""
    return -(-10_000 * (value - bound) // max(1, value)) / 10_000


def _objective_bound(run: SolveRun, config: SolveConfig) -> int | None:
    """The value of ``_objective`` CP-SAT proved no plan of the program can go below, or None.

    A solve of the program, or of a relaxation of it (people as pools), bounds it. A
    restricted one (people chosen beforehand, start windows raised) bounds only its own choice.
    """
    facts = run.result.metadata
    bound = facts.get("scalarized_objective_bound")
    if run.restricted or not isinstance(bound, int | float) or not _minimised_tardiness(run.result):
        return None
    proven = math.ceil(bound - 1e-6)
    if config.objective != "stability":
        return proven
    # The finish the kernel adds to the lateness is at most the horizon, one less than ``day``.
    day = len(run.compiled.axis) + 1
    return max(0, -((day - 1 - proven) // day)) * day


def _minimised_tardiness(result: ScheduleResult) -> bool:
    """False when the objective outgrew 64 bits and the kernel minimised the makespan alone."""
    facts = result.metadata
    units = facts.get("objective_bound_units")
    return units == "scalarized_objective" and not facts.get("objective_bigm_overflow_degraded")


# ---------- the two checks and the second model ----------


@dataclass
class _Judged:
    """The dates of a run as both checks see them."""

    run: SolveRun
    rows: list[TaskPlan]
    violations: list[Violation]
    kernel_ok: bool
    kernel_kinds: list[str]
    value: int  # ``_objective``; 0 without a plan

    @property
    def hard(self) -> int:
        return sum(violation.severity is Severity.HARD for violation in self.violations)

    @property
    def ok(self) -> bool:
        return self.run.solved and self.kernel_ok and not self.hard


def _judge(
    program: OKRProgram, config: SolveConfig, run: SolveRun, people: dict[str, dict[str, str]]
) -> _Judged:
    """The checker of the kernel and the domain checker on the final dates of ``run``."""
    if not run.solved:
        return _Judged(run, [], plan_violations(program, run.compiled, [], []), False, [], 0)
    final = _final_assignments(run.compiled, run.result.assignments, run.positions)
    kernel_ok, kinds = _kernel_recheck(run.compiled, run.result, final)
    rows = build_rows(program, run.compiled, run.positions, people)
    return _Judged(
        run,
        rows,
        plan_violations(program, run.compiled, rows, check_plan(program, rows)),
        kernel_ok,
        kinds,
        _objective(run.compiled.problem, final, config),
    )


def _look_again(
    program: OKRProgram, config: SolveConfig, levers: Adjustments, judged: _Judged, *, any_plan: bool
) -> SecondLook | None:
    """The second model on an accepted plan, or on a program the kernel found no plan of.

    None when there is nothing to ask: the greedy solver claims no proof, a plan the checks refuse
    and an error of the kernel are defects to show, not verdicts to improve on.
    """
    none_found = judged.run.result.status in (SolverStatus.INFEASIBLE, SolverStatus.TIMEOUT)
    if config.solver != "cpsat" or not (none_found or (judged.ok and not any_plan)):
        return None
    in_hand = Schedule(
        judged.run.positions,
        {row.task_id: row.mode_code for row in judged.rows if row.mode_code is not None},
        {row.task_id: row.bound for row in judged.rows},
    )
    return second_look(
        program,
        levers,
        config.objective,
        in_hand if judged.ok else None,
        limit_s=config.time_limit_s,
        seed=config.seed,
        any_plan=any_plan,
    )


def _better(
    program: OKRProgram, config: SolveConfig, levers: Adjustments, judged: _Judged, look: SecondLook | None
) -> _Judged | None:
    """The plan the second model found, when both checks accept it and it beats the one in hand."""
    if look is None or look.found is None:
        return None
    other = _judge(program, config, _found_run(program, config, levers, look.found), look.found.people)
    return other if other.ok and (not judged.ok or other.value < judged.value) else None


def _found_run(program: OKRProgram, config: SolveConfig, levers: Adjustments, found: Schedule) -> SolveRun:
    """A plan of the second model on the kernel's problem for its people and modes, compacted.

    It says nothing about other choices, so the run is ``restricted``.
    """
    finish = config.objective == "finish"
    pooled = compile_program(program, levers, edge_mode=config.edge_mode, finish=finish)
    ways = named_ways(program, pooled, found.people, found.modes)
    compiled = compile_program(program, levers, edge_mode=config.edge_mode, finish=finish, ways=ways)
    positions = found.dates
    if config.compact:
        positions = compact(program, compiled, positions, levers.due_override)
    placed = ScheduleResult(
        solver_name="second model",
        status=SolverStatus.FEASIBLE,
        assignments=_assignments(compiled, positions),
    )
    return SolveRun(compiled, placed, positions, 1, restricted=True)


# ---------- assembly ----------


def _finish(
    program: OKRProgram,
    config: SolveConfig,
    answer: _Answer,
    judged: _Judged,
    look: SecondLook | None,
    *,
    scenario_id: str,
    label: str,
    adjustments: Adjustments,
    unproven: str,
) -> PlanResult:
    """``judged`` with its verdict, figures and stamps: the plan that leaves the planner."""
    run, bound = judged.run, answer.bound(config)
    if judged.rows:
        _mark_critical(program, run.compiled, judged.rows)
    result = PlanResult(
        scenario_id=scenario_id,
        label=label,
        tasks=judged.rows,
        violations=judged.violations,
        outcome=_verdict(config, answer, judged, look, unproven),
        kpi=compute_kpi(program, run.compiled, judged.rows) if judged.rows else None,
        metadata={
            "iterations": answer.run.iterations,
            "edge_mode": run.compiled.edge_mode,
            "kernel_operations": len(run.compiled.problem.operations),
            "kernel_closures": len(run.compiled.closures.operations),
            "kernel_edges": len(run.compiled.problem.precedence_edges),
            "kernel_orders": len(run.compiled.problem.orders),
            "axis_days": len(run.compiled.axis),
            "solve_ms": sum(solve.result.duration_ms for solve in answer.solves),
            "determinism_violated": bool(look and look.on_clock)
            or any(solve.result.metadata.get("determinism_violated", False) for solve in answer.solves),
            "infeasible_windows": run.compiled.infeasible_windows[:20],
            **answer.facts,
        },
    )
    if judged.ok:
        # What the gap of the verdict is made of, in the units of ``_objective``.
        result.metadata["objective"] = {"value": judged.value, "kernel_bound": bound}
    if look is not None:
        # "refused": the second model found a plan that a check does not accept or that is no better,
        # so the two models read the program differently. That is a defect to report, not a plan.
        found = "none" if look.found is None else "refused" if run is answer.run else "better"
        result.metadata["second_look"] = {"plan": found, "bound": look.bound, "work": round(look.work, 3)}
        if found == "better":
            result.metadata["skill_binding"] = "second_look"
    result.evidence = evidence_stamp(
        input_hash=fingerprint(program),
        config={"solve": asdict(config), "adjustments": asdict(adjustments)},
        data_provenance=program.provenance.kind.value,
        extra={"plan_hash": plan_hash(result)},
    )
    made_here(result)
    return result


def _verdict(
    config: SolveConfig, answer: _Answer, judged: _Judged, look: SecondLook | None, unproven: str
) -> Outcome:
    """What is proven about ``judged``, and by how many of the two models."""
    run, exact = judged.run, config.solver == "cpsat"
    claim, proofs, gap, detail = Claim.ERROR, 0, None, run.solver_error
    if judged.ok and not exact:
        claim = Claim.HEURISTIC_FEASIBLE
    elif judged.ok:
        proven = [answer.bound(config), None if look is None else look.bound]
        # No plan is below a value of 0, so a bound of 0 says something about such a plan only.
        bounds = [bound for bound in proven if bound or (bound == 0 and judged.value == 0)]
        sound = [bound for bound in bounds if bound <= judged.value]
        if unproven:
            detail = unproven
        elif sound:
            gap = _gap(judged.value, max(sound))
            proofs = sum(bound == judged.value for bound in sound)
        claim = Claim.OPTIMAL if gap == 0.0 else Claim.FEASIBLE
        if len(sound) < len(bounds) or answer.no_plan:
            detail = REFUTED_PROOF
    elif run.solved:
        claim, detail = Claim.REJECTED, detail or "; ".join(judged.kernel_kinds)
    elif run.result.metadata.get("unsupported_model") == "modes":
        claim, detail = Claim.UNSUPPORTED_MODEL, detail or str(run.result.metadata.get("detail") or "")
    elif run.result.status is not SolverStatus.ERROR:
        proofs = int(exact and answer.no_plan) + int(look is not None and look.no_plan)
        if proofs:
            claim = Claim.INFEASIBLE
        elif run.result.status is SolverStatus.TIMEOUT:
            detail = "no plan found within the solver time limit"
        elif exact:
            detail = "no plan found, but infeasibility is NOT proven: the solver saw a part of the choices"
        else:
            detail = detail or "no plan found, but infeasibility is NOT proven: heuristic solver"
    return Outcome(
        ok=judged.ok,
        claim=claim,
        proofs=proofs,
        solver_status=run.result.status.value,
        solver_config=config.solver_config(),
        kernel_verified=judged.kernel_ok,
        domain_hard_violations=judged.hard,
        gap=gap,
        detail=detail,
    )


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
    stored levers, the way the planner derives it. The publish gate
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
    compiled = compile_program(program, adjustments_of(result), edge_mode=edge_mode)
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
        elif task.opens_day:
            start = end = axis.index_on_or_after(row.start)
        elif task.closes_day:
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
            if task.opens_day:
                start = finish = axis.start_date(s_idx)
            elif task.closes_day:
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
    for edge in decided_links(program, compiled):
        d_src, d_dst = durations[edge.src_task_id], durations[edge.dst_task_id]
        base = {"FS": d_src, "SS": 0, "FF": d_src - d_dst, "SF": -d_dst}[edge.type.value]
        arcs.append((edge.src_task_id, edge.dst_task_id, base + edge.lag_wd))
    arcs.extend(_resource_links(program, by_id, compiled))
    lower = {task_id: row.start_index for task_id, row in by_id.items()}
    upper = {task_id: compiled.windows[task_id].last_end(durations[task_id]) for task_id in by_id}
    opens = frozenset(task_id for task_id in by_id if compiled.windows[task_id].opens)
    result = cpm(durations, arcs, lower, upper_end=upper, opens=opens)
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
