"""Corrections to the scheduling core. Each test names the rule the core now keeps."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Any

import pytest

from synaps_programplan import planner
from synaps_programplan.binding import bind_exact
from synaps_programplan.checker import check_plan
from synaps_programplan.compiler import compile_program
from synaps_programplan.conflicts import ConflictKind, analyze
from synaps_programplan.disrupt import Disruption, apply_disruption, roll_forward
from synaps_programplan.edits import classify_churn
from synaps_programplan.enterprises import enterprise_rollups
from synaps_programplan.explanations import infeasibility_witness
from synaps_programplan.model import (
    CalendarBase,
    CapacityException,
    Changeover,
    ExecutionMode,
    FreezePolicy,
    OKRProgram,
    Resource,
    ResourceKind,
    StandState,
    TaskStatus,
)
from synaps_programplan.planner import SolveConfig, compute_kpi, plan, plan_hash
from synaps_programplan.publish import attestation_error
from synaps_programplan.result import Claim, PlanResult, Severity, TaskPlan, Violation
from synaps_programplan.scenarios import WhatIf, apply_what_if, shared_resources
from tests.conftest import START, dep, needs, person, program, stand, task, uses

CONFIG = SolveConfig(time_limit_s=10)


def _hard(violations: list[Violation]) -> list[str]:
    return sorted({v.code for v in violations if v.severity is Severity.HARD})


def _member(resource_id: str, skills: list[str], capacity: int) -> Resource:
    return Resource(
        id=resource_id,
        kind=ResourceKind.PERSON,
        code=resource_id.upper(),
        name=resource_id,
        capacity_units=capacity,
        skills=skills,
    )


def _dated(rows: list[TaskPlan], dates: dict[str, tuple[date, date]]) -> list[TaskPlan]:
    return [
        row.model_copy(update={"start": dates[row.task_id][0], "finish": dates[row.task_id][1]})
        if row.task_id in dates
        else row
        for row in rows
    ]


def _published(prog: OKRProgram, config: SolveConfig = CONFIG) -> PlanResult:
    result = plan(prog, config)
    assert result.outcome.ok, result.outcome.detail
    assert attestation_error(prog, result) is None
    return result


# ---------- the publish gate rebuilds what it publishes ----------


def _shifted_bench() -> OKRProgram:
    """Two projects on one stand with the same approved start: one of them has to move."""
    a = task("a", 3, demands=uses("st"), planned_start=START, planned_finish=date(2026, 10, 7))
    b = task("b", 2, project="p2", demands=uses("st"), planned_start=START, planned_finish=date(2026, 10, 6))
    return program([a, b, task("m", 0, project="p2")], [dep("b", "m")], [stand()])


@pytest.fixture(scope="module")
def shifted() -> tuple[OKRProgram, PlanResult]:
    prog = _shifted_bench()
    return prog, _published(prog)


def _restamped(prog: OKRProgram, result: PlanResult, rows: list[TaskPlan]) -> PlanResult:
    """What anyone who edits the file can do: new rows, the KPI and the plan hash recomputed."""
    forged = result.model_copy(deep=True)
    forged.tasks = rows
    forged.kpi = compute_kpi(prog, compile_program(prog), rows)
    forged.evidence["plan_hash"] = plan_hash(forged)
    return forged


REWRITES: dict[str, Callable[[TaskPlan], Any]] = {
    "project_id": lambda row: "p1" if row.project_id != "p1" else "p2",
    "name": lambda row: "Уточнение документации",
    "duration_wd": lambda row: row.duration_wd + 1,
    "start_index": lambda row: row.start_index + 1,
    "end_index": lambda row: row.start_index,
    "status": lambda row: TaskStatus.DONE,
    "is_milestone": lambda row: not row.is_milestone,
    "critical": lambda row: not row.critical,
    "total_float_wd": lambda row: (row.total_float_wd or 0) + 5,
    "shift_wd": lambda row: (row.shift_wd or 0) + 3,
    "mode_code": lambda row: "turbo",
}


@pytest.mark.parametrize("field", sorted(REWRITES))
def test_the_gate_rebuilds_every_row_field_from_the_dates(
    shifted: tuple[OKRProgram, PlanResult], field: str
) -> None:
    prog, result = shifted
    rows = [
        row.model_copy(update={field: REWRITES[field](row)}) if row.task_id == "a" else row
        for row in result.tasks
    ]
    # The dates did not change, so the independent checker alone accepts the edit.
    assert _hard(check_plan(prog, rows)) == []
    error = attestation_error(prog, _restamped(prog, result, rows))
    assert error == f"plan rows do not match the program and the dates: task a, field {field}"


def test_the_gate_reads_a_milestone_as_one_event(shifted: tuple[OKRProgram, PlanResult]) -> None:
    prog, result = shifted
    finish = result.task("m").finish
    assert finish > START
    rows = [row.model_copy(update={"start": START}) if row.task_id == "m" else row for row in result.tasks]
    assert _hard(check_plan(prog, rows)) == ["DURATION_MISMATCH"]
    error = attestation_error(prog, _restamped(prog, result, rows))
    assert error == (
        "plan fails the independent check (1 hard): DURATION_MISMATCH "
        f"milestone m is one event, not a span from {START} to {finish}"
    )


def test_the_gate_refuses_a_person_named_for_a_skill_the_task_does_not_need() -> None:
    prog = program(
        [task("t", 2, demands=needs("S"))],
        resources=[person("A", ["S"]), person("B", ["T"])],
        skills=["S", "T"],
    )
    result = _published(prog)
    rows = [row.model_copy(update={"bound": {**row.bound, "T": "B"}}) for row in result.tasks]
    assert _hard(check_plan(prog, rows)) == []
    error = attestation_error(prog, _restamped(prog, result, rows))
    assert error == "plan rows do not match the program and the dates: task t, field bound"


def test_the_gate_recomputes_every_kpi_figure(shifted: tuple[OKRProgram, PlanResult]) -> None:
    prog, result = shifted
    assert result.kpi is not None
    resources = [row.model_copy(update={"peak_pct": 0.0}) for row in result.kpi.resources]
    edits = (
        {"resources": resources},
        {"moved_count": 0, "shift_sum_wd": 0, "shift_max_wd": 0},
        {"project_finish": {key: START for key in result.kpi.project_finish}},
    )
    for update in edits:
        forged = result.model_copy(update={"kpi": result.kpi.model_copy(update=update)})
        assert attestation_error(prog, forged) == "plan kpi does not match the plan dates"


def test_the_gate_refuses_a_dropped_or_added_finding() -> None:
    prog = program([task("w", 3), task("m", 0, due_date=START)], [dep("w", "m")])
    result = _published(prog)
    assert [v.code for v in result.violations] == ["DUE_MISSED"]
    extra = Violation(code="DUE_MISSED", severity=Severity.WARNING, message="task w misses its due date")
    for violations in ([], [*result.violations, extra]):
        forged = result.model_copy(update={"violations": violations})
        forged.evidence = {**result.evidence, "plan_hash": plan_hash(forged)}
        assert attestation_error(prog, forged) == "plan violations do not match the plan dates"


def test_the_gate_refuses_a_verdict_the_stored_settings_do_not_give() -> None:
    prog = program([task("a", 2, demands=uses("st")), task("b", 2, demands=uses("st"))], resources=[stand()])
    greedy = _published(prog, SolveConfig(solver="greedy"))
    assert greedy.outcome.claim is Claim.HEURISTIC_FEASIBLE

    def relabelled(**update: Any) -> str | None:
        forged = greedy.model_copy(update={"outcome": greedy.outcome.model_copy(update=update)})
        forged.evidence = {**greedy.evidence, "plan_hash": plan_hash(forged)}
        return attestation_error(prog, forged)

    named = relabelled(claim=Claim.OPTIMAL, solver_status="optimal", solver_config="CPSAT-30")
    assert named == "plan verdict names solver CPSAT-30, the stored settings name greedy"
    assert "does not follow from solver greedy" in str(relabelled(claim=Claim.OPTIMAL))
    assert "without the kernel check" in str(relabelled(kernel_verified=False))
    settings = greedy.model_copy(deep=True)
    settings.evidence["config"]["solve"]["solver"] = "cpsat"
    error = attestation_error(prog, settings)
    assert error == "plan evidence.config_hash does not match the stored solver settings"


def test_a_two_phase_binding_and_a_windows_solve_publish() -> None:
    jobs = [
        task("x", 1, demands=needs("S")),
        task("z", 1, demands=needs("S")),
        task("y", 1, demands=needs("T")),
        task("u", 1, demands=needs("T")),
    ]
    staff = [person("A", ["S", "T"]), person("B", ["S"]), person("C", ["T"])]
    named = _published(program(jobs, resources=staff, skills=["S", "T"]))
    assert named.metadata["skill_binding"] == "two_phase"
    assert all(row.bound for row in named.tasks)
    linked = program([task("a", 2), task("b", 2)], [dep("a", "b", max_lag_wd=1)])
    windows = _published(linked, SolveConfig(time_limit_s=10, edge_mode="windows"))
    assert windows.metadata["edge_mode"] == "windows"


def test_people_are_named_when_the_binding_solver_runs_out_of_time(monkeypatch: pytest.MonkeyPatch) -> None:
    # A large programme can spend the whole binding limit in presolve. An empty
    # binding used to send the planner into phase 2 with nobody named, and the
    # plan came back REJECTED with every skill demand unbound.
    jobs = [
        task("x", 1, demands=needs("S")),
        task("z", 1, demands=needs("S")),
        task("y", 1, demands=needs("T")),
        task("u", 1, demands=needs("T")),
    ]
    staff = [person("A", ["S", "T"]), person("B", ["S"]), person("C", ["T"])]
    prog = program(jobs, resources=staff, skills=["S", "T"])
    same_day = {job.id: (0, 1) for job in prog.tasks}
    hurried = bind_exact(prog, compile_program(prog), same_day, time_limit_s=0.0)
    assert hurried.status.endswith("+GREEDY")
    assert sorted(hurried.full) == ["u", "x", "y", "z"]
    # Four one-FTE demands on three people on one day: one FTE over, whoever is named.
    assert hurried.overload_units == 10
    # Naming people gets the time of one solver call, and never less than 10 s.
    assert [planner._bind_limit(SolveConfig(time_limit_s=t)) for t in (8, 60)] == [10.0, 60.0]
    monkeypatch.setattr(planner, "_bind_limit", lambda config: 0.0)
    result = _published(prog)
    assert result.metadata["skill_binding"] == "two_phase"
    assert all(row.bound for row in result.tasks)


def test_a_solve_that_runs_out_of_time_says_so() -> None:
    prog = program([task(f"t{i}", 3, demands=uses("st")) for i in range(30)], resources=[stand()])
    result = plan(prog, SolveConfig(time_limit_s=0))
    assert result.outcome.claim is Claim.ERROR
    assert result.outcome.detail == "no plan found within the solver time limit"


# ---------- started work: what is left is what the plan shows ----------


def test_started_work_without_remaining_days_keeps_the_rest_of_its_duration() -> None:
    started = task("w", 20, status=TaskStatus.IN_PROGRESS, actual_start=date(2026, 9, 21))
    prog = program([started, task("m", 0)], [dep("w", "m")])
    result = _published(prog)
    # Ten working days are done before 05.10, ten are left.
    assert result.task("w").finish == date(2026, 10, 16)
    for finish in (START, date(2027, 6, 30)):
        rows = _dated(result.tasks, {"w": (date(2026, 9, 21), finish), "m": (finish, finish)})
        assert _hard(check_plan(prog, rows)) == ["DURATION_MISMATCH"]


def test_overdue_started_work_takes_the_status_day() -> None:
    overdue = task("w", 5, status=TaskStatus.IN_PROGRESS, actual_start=date(2026, 9, 1))
    reported_done = task(
        "z", 4, status=TaskStatus.IN_PROGRESS, actual_start=date(2026, 9, 28), remaining_wd=0
    )
    prog = program([overdue, reported_done, task("n", 2)], [dep("w", "n"), dep("z", "n")])
    result = _published(prog)
    assert result.task("w").finish == START
    assert result.task("z").finish == START
    assert result.task("n").start == date(2026, 10, 6)


def test_started_work_past_its_deadline_is_infeasible() -> None:
    late = task(
        "run",
        10,
        status=TaskStatus.IN_PROGRESS,
        actual_start=date(2026, 9, 28),
        remaining_wd=5,
        deadline=date(2026, 10, 7),
    )
    prog = program([late, task("m", 0)], [dep("run", "m")])
    result = plan(prog, CONFIG)
    assert result.outcome.claim is Claim.INFEASIBLE
    assert result.outcome.detail.startswith("run: window [0, 3) cannot hold 5 working days")
    assert "deadline" in result.outcome.detail
    assert infeasibility_witness(prog, time_limit_s=10)["infeasible"] is True
    shortfall = [c for c in analyze(prog).conflicts if c.kind is ConflictKind.DEADLINE_IMPOSSIBLE]
    assert shortfall and "не хватает 2 р.д." in shortfall[0].message


def test_pinned_work_past_its_deadline_is_infeasible() -> None:
    pinned = task(
        "p",
        3,
        pinned=True,
        planned_start=date(2026, 10, 8),
        planned_finish=date(2026, 10, 12),
        deadline=date(2026, 10, 9),
    )
    prog = program([pinned])
    assert plan(prog, CONFIG).outcome.claim is Claim.INFEASIBLE
    assert infeasibility_witness(prog, time_limit_s=10)["infeasible"] is True


def test_the_pre_solve_check_counts_only_the_work_left() -> None:
    def analysed(remaining: int) -> list[str]:
        run = task(
            "run",
            30,
            status=TaskStatus.IN_PROGRESS,
            actual_start=date(2026, 8, 24),
            remaining_wd=remaining,
            deadline=date(2026, 10, 9),
        )
        prog = program([run, task("m", 0, deadline=date(2026, 10, 9))], [dep("run", "m")])
        found = analyze(prog).conflicts
        return [c.message for c in found if c.kind is ConflictKind.DEADLINE_IMPOSSIBLE]

    assert analysed(2) == []
    impossible = analysed(10)
    assert len(impossible) == 2
    assert all("не хватает 5 р.д." in message for message in impossible)


# ---------- skills: a plan names a person for every demand ----------


def _vacations() -> list[CapacityException]:
    return [
        CapacityException(resource_id="A", start=date(2026, 10, 6), end=date(2026, 10, 6), reason="VACATION"),
        CapacityException(resource_id="B", start=START, end=START, reason="VACATION"),
    ]


@pytest.mark.parametrize("case", ["three part-time jobs on two people", "a job across two vacations"])
def test_pooled_capacity_alone_does_not_publish(case: str) -> None:
    staff = [person("A", ["S"]), person("B", ["S"])]
    if case == "three part-time jobs on two people":
        jobs = [task(f"t{i}", 5, demands=needs("S", 6), deadline=date(2026, 10, 9)) for i in range(3)]
        prog = program(jobs, resources=staff, skills=["S"])
    else:
        job = task("t", 2, demands=needs("S"), deadline=date(2026, 10, 6))
        prog = program([job], resources=staff, skills=["S"], capacity_exceptions=_vacations())
    result = plan(prog, CONFIG)
    assert not result.outcome.ok
    # The pool holds the work, no choice of people does. With the people chosen inside the
    # solve that is a proof, not "no plan found".
    assert result.outcome.claim is Claim.INFEASIBLE
    assert result.metadata["skill_binding"] == "in_solve"
    assert attestation_error(prog, result) is not None


def test_a_demand_no_single_person_can_carry_is_infeasible() -> None:
    halves = [_member("A", ["S"], 5), _member("B", ["S"], 5)]
    prog = program([task("t", 3, demands=needs("S"))], resources=halves, skills=["S"])
    result = plan(prog, CONFIG)
    assert result.outcome.claim is Claim.INFEASIBLE
    assert (
        result.outcome.detail == "t: skill S needs 10 units from one person, no one with it has more than 5"
    )


def test_a_group_resource_carries_a_demand_of_several_people() -> None:
    prog = program([task("t", 3, demands=needs("S", 20))], resources=[_member("G", ["S"], 30)], skills=["S"])
    assert _published(prog).task("t").bound == {"S": "G"}


def test_two_demands_for_one_skill_are_the_load_of_one_named_person() -> None:
    # A task names one person per skill, and the checker books both demands on that person.
    twice = task("t", 2, demands=[*needs("S"), *needs("S")])
    pair = program([twice], resources=[person("A", ["S"]), person("B", ["S"])], skills=["S"])
    refused = plan(pair, CONFIG)
    assert refused.outcome.claim is Claim.INFEASIBLE
    assert (
        refused.outcome.detail == "t: skill S needs 20 units from one person, no one with it has more than 10"
    )
    group = program([twice], resources=[_member("G", ["S"], 30), person("A", ["S"])], skills=["S"])
    assert _published(group).task("t").bound == {"S": "G"}


def test_every_skill_demand_needs_a_named_person() -> None:
    prog = program([task("t", 2, demands=needs("S"))], resources=[person("A", ["S"])], skills=["S"])
    result = _published(prog)
    assert result.task("t").bound == {"S": "A"}
    rows = [row.model_copy(update={"bound": {}}) for row in result.tasks]
    assert _hard(check_plan(prog, rows)) == ["SKILL_UNBOUND"]


def test_a_mode_nobody_can_staff_is_not_chosen() -> None:
    modes = [
        ExecutionMode(code="crowd", duration_wd=2, demands=needs("S", 20)),
        ExecutionMode(code="solo", duration_wd=5, demands=needs("S")),
    ]
    staff = [person("A", ["S"]), person("B", ["S"])]
    result = _published(program([task("w", 2, modes=modes)], resources=staff, skills=["S"]))
    assert result.task("w").mode_code == "solo"
    unstaffed = [modes[0], ExecutionMode(code="team", duration_wd=3, demands=needs("S", 15))]
    failed = plan(program([task("w", 2, modes=unstaffed)], resources=staff, skills=["S"]), CONFIG)
    assert failed.outcome.claim is Claim.INFEASIBLE
    assert failed.outcome.detail.startswith("w: no mode can be staffed")


def test_skill_demands_of_the_chosen_mode_are_named() -> None:
    modes = [
        ExecutionMode(code="fast", duration_wd=3, demands=[*needs("S"), *needs("T")]),
        ExecutionMode(code="slow", duration_wd=6, demands=needs("S", 5)),
    ]
    staff = [person("A", ["S", "T"]), person("B", ["S"]), person("C", ["T"])]
    prog = program(
        [task("w", 3, modes=modes), task("v", 4, demands=needs("T"))],
        resources=staff,
        skills=["S", "T"],
    )
    result = _published(prog)
    assert result.metadata["skill_binding"] == "exact"
    assert result.task("w").mode_code == "fast"
    assert set(result.task("w").bound) == {"S", "T"}
    assert set(result.task("v").bound) == {"T"}


# ---------- stands with states ----------


def _two_state_bench(second_state: str) -> OKRProgram:
    states = [StandState(id="X", resource_id="st", code="X"), StandState(id="Y", resource_id="st", code="Y")]
    matrix = [
        Changeover(resource_id="st", from_state_id="X", to_state_id="Y", duration_wd=0),
        Changeover(resource_id="st", from_state_id="Y", to_state_id="X", duration_wd=5),
    ]
    jobs = [
        task("A", 10, demands=uses("st"), stand_state_id="X"),
        task("B", 2, demands=uses("st"), stand_state_id=second_state),
    ]
    return program(jobs, resources=[stand("st", capacity=2)], stand_states=states, changeovers=matrix)


@pytest.mark.parametrize("second_state", ["Y", "X"])
def test_a_stand_with_a_changeover_matrix_runs_one_job_at_a_time(second_state: str) -> None:
    # The stand has room for two jobs; the kernel still runs it as one machine.
    prog = _two_state_bench(second_state)
    rows = _published(prog).tasks
    inside = _dated(rows, {"A": (START, date(2026, 10, 16)), "B": (date(2026, 10, 7), date(2026, 10, 8))})
    assert _hard(check_plan(prog, inside)) == ["CHANGEOVER_SHORT"]
    after = _dated(rows, {"A": (START, date(2026, 10, 16)), "B": (date(2026, 10, 19), date(2026, 10, 20))})
    assert _hard(check_plan(prog, after)) == []


def test_the_changeover_gap_follows_the_previous_job() -> None:
    prog = _two_state_bench("Y")
    rows = _published(prog).tasks
    # B (state Y) first: the stand owes 5 wd of changeover before A (state X) starts.
    early = _dated(rows, {"B": (START, date(2026, 10, 6)), "A": (date(2026, 10, 7), date(2026, 10, 20))})
    assert _hard(check_plan(prog, early)) == ["CHANGEOVER_OVERLAP", "CHANGEOVER_SHORT"]
    kept = _dated(rows, {"B": (START, date(2026, 10, 6)), "A": (date(2026, 10, 14), date(2026, 10, 27))})
    assert _hard(check_plan(prog, kept)) == []


# ---------- approved dates off the working calendar ----------


@pytest.mark.parametrize(
    ("prog", "task_id", "start", "finish"),
    [
        pytest.param(
            program(
                [
                    task(
                        "w",
                        5,
                        pinned=True,
                        planned_start=date(2026, 11, 4),
                        planned_finish=date(2026, 11, 11),
                    )
                ],
                calendar=CalendarBase.RU_PRODUCTION,
            ),
            "w",
            date(2026, 11, 5),
            date(2026, 11, 11),
            id="pinned work approved on a holiday",
        ),
        pytest.param(
            program(
                [
                    task(
                        "m",
                        0,
                        pinned=True,
                        planned_start=date(2026, 10, 10),
                        planned_finish=date(2026, 10, 10),
                    )
                ]
            ),
            "m",
            date(2026, 10, 9),
            date(2026, 10, 9),
            id="pinned milestone approved on a Saturday",
        ),
        pytest.param(
            program(
                [task("w", 3, planned_start=date(2026, 10, 11), planned_finish=date(2026, 10, 14))],
                freeze=FreezePolicy(freeze_until=date(2026, 10, 20)),
            ),
            "w",
            date(2026, 10, 12),
            date(2026, 10, 14),
            id="frozen work approved on a Sunday",
        ),
    ],
)
def test_an_approved_date_off_the_calendar_is_the_next_working_day(
    prog: OKRProgram, task_id: str, start: date, finish: date
) -> None:
    row = _published(prog).task(task_id)
    assert (row.start, row.finish) == (start, finish)
    assert row.shift_wd == 0


def test_a_shift_limit_already_spent_before_the_status_date_is_infeasible() -> None:
    late = task("w", 3, shift_limit_wd=5, planned_start=date(2026, 9, 21), planned_finish=date(2026, 9, 23))
    result = plan(program([late]), CONFIG)
    assert result.outcome.claim is Claim.INFEASIBLE
    assert "shift_limit" in result.outcome.detail


# ---------- KPI lateness ----------


def test_kpi_lateness_is_the_checkers_count_of_working_days() -> None:
    prog = program([task("w", 10), task("m", 0, due_date=date(2026, 8, 3))], [dep("w", "m")])
    result = _published(prog)
    assert result.kpi is not None
    milestone = next(m for m in result.kpi.milestones if m.task_id == "m")
    missed = next(v for v in result.violations if v.code == "DUE_MISSED")
    assert milestone.lateness_wd == missed.details["late_wd"] == 54
    assert result.kpi.tardiness_wd == 54


def test_kpi_lateness_of_a_finished_milestone_counts_from_its_target() -> None:
    done = task(
        "d",
        0,
        status=TaskStatus.DONE,
        actual_start=date(2026, 9, 1),
        actual_finish=date(2026, 9, 1),
        deadline=date(2026, 8, 3),
    )
    result = _published(program([done, task("w", 3)]))
    assert result.kpi is not None
    assert next(m for m in result.kpi.milestones if m.task_id == "d").lateness_wd == 21


# ---------- execution modes outside the solver ----------


def _stand_modes() -> list[ExecutionMode]:
    return [
        ExecutionMode(code="fast", duration_wd=2, demands=uses("st")),
        ExecutionMode(code="slow", duration_wd=4),
    ]


def test_a_stand_used_by_a_mode_is_shared_between_projects() -> None:
    prog = program(
        [task("w", 2, modes=_stand_modes()), task("v", 3, project="p2", demands=uses("st"))],
        resources=[stand()],
    )
    assert shared_resources(prog) == ["st"]


def test_the_pre_solve_overload_reads_the_shortest_mode() -> None:
    w = task("w", 2, modes=_stand_modes(), planned_start=START, planned_finish=date(2026, 10, 6))
    v = task("v", 2, demands=uses("st"), planned_start=START, planned_finish=date(2026, 10, 6))
    found = analyze(program([w, v], resources=[stand()])).conflicts
    assert [(c.kind, sorted(c.tasks)) for c in found] == [(ConflictKind.OVERLOAD, ["v", "w"])]


def test_replan_churn_counts_the_stand_of_the_chosen_mode() -> None:
    prog = program(
        [task("p", 1, demands=uses("st")), task("w", 2, modes=_stand_modes())], resources=[stand()]
    )
    base = _published(prog)
    assert base.task("w").mode_code == "fast"
    first, second = sorted(base.tasks, key=lambda row: row.start_index)
    swapped = base.model_copy(deep=True)
    swapped.tasks = [
        row.model_copy(
            update={"start_index": second.start_index if row.task_id == first.task_id else first.start_index}
        )
        for row in base.tasks
    ]
    churn = classify_churn(prog, base, swapped, {"p"})
    assert (churn["resource"], churn["other"]) == (1, 0)
    assert churn["stand_order_changes"] == 1


def test_rolling_forward_keeps_the_mode_of_started_work() -> None:
    modes = [
        ExecutionMode(code="one", duration_wd=10, demands=uses("st")),
        ExecutionMode(code="two", duration_wd=6, demands=uses("st", 2)),
    ]
    prog = program([task("w", 6, modes=modes), task("m", 0)], [dep("w", "m")], [stand("st", 2)])
    result = _published(prog)
    assert result.task("w").mode_code == "two"
    rolled = roll_forward(prog, result, date(2026, 10, 7))
    started = next(t for t in rolled.tasks if t.id == "w")
    assert started.status is TaskStatus.IN_PROGRESS
    assert (started.modes, started.duration_wd, started.demands) == ([], 6, uses("st", 2))
    again = _published(rolled)
    assert again.task("w").finish == result.task("w").finish


def test_a_delay_lengthens_every_mode() -> None:
    prog = program([task("w", 2, modes=_stand_modes())], resources=[stand()])
    delayed = next(t for t in apply_disruption(prog, Disruption(delay_wd={"w": 3})).tasks if t.id == "w")
    assert delayed.duration_wd == 5
    assert [mode.duration_wd for mode in delayed.modes] == [5, 7]


def test_the_enterprise_rollup_counts_the_stand_of_the_chosen_mode() -> None:
    prog = program([task("w", 2, modes=_stand_modes())], resources=[stand()])
    result = _published(prog)
    assert result.task("w").mode_code == "fast"
    assert [row["stand_demand_wd"] for row in enterprise_rollups(prog, result)] == [2]


def test_a_what_if_delay_lengthens_every_mode() -> None:
    prog = program([task("w", 2, modes=_stand_modes())], resources=[stand()])
    delayed = next(t for t in apply_what_if(prog, WhatIf(delay_task_wd={"w": 3})).tasks if t.id == "w")
    assert delayed.duration_wd == 5
    assert [mode.duration_wd for mode in delayed.modes] == [5, 7]
