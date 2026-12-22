"""The second model of the program: a verdict it confirms, a plan it improves, a proof it refutes."""

from __future__ import annotations

import ast
from collections.abc import Callable
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from ortools.sat.python import cp_model
from pydantic import ValidationError
from scripts.random_programs import random_program
from synaps.model import ScheduleResult, SolverStatus

from synaps_programplan import planner, second_model
from synaps_programplan.compiler import Compiled
from synaps_programplan.levers import Adjustments, adjustments_of
from synaps_programplan.model import OKRProgram
from synaps_programplan.planner import SolveConfig, plan
from synaps_programplan.publish import attestation_error
from synaps_programplan.result import REFUTED_PROOF, Claim
from synaps_programplan.second_model import PlanProof, Schedule, SecondLook, second_look
from synaps_programplan.synthetic import SyntheticSpec, generate
from synaps_programplan.wording import proven_again, verdict
from tests.conftest import dep, needs, person, program, stand, task, uses

SHORT = SolveConfig(time_limit_s=2)


def test_it_stays_independent_of_the_compiler_and_the_kernel() -> None:
    tree = ast.parse(Path(second_model.__file__).read_text(encoding="utf-8"))
    names = {node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    names |= {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    assert {name for name in names if name.startswith("synaps")} == {
        "synaps_programplan.calendar",
        "synaps_programplan.levers",
        "synaps_programplan.model",
        "synaps_programplan.result",
    }


# ---------- why there are two ----------


def _four_jobs() -> cp_model.CpModel:
    """b starts when a ends, c ends two days later at the earliest, d follows c: when is d done?

    Each job is done in one of two ways: its days, the units of one person (8 a day) and whether it
    needs the stand or a room. Both rooms are closed on days 10-14, and b starts on day 10 or later.
    """
    jobs = {
        "a": ((2, 3, []), (4, 0, ["stand"])),
        "b": ((1, 8, ["stand"]), (3, 0, ["room"])),
        "c": ((3, 6, []), (5, 0, ["room"])),
        "d": ((1, 0, []), (3, 8, [])),
    }
    m = cp_model.CpModel()
    closed = m.new_fixed_size_interval_var(10, 5, "closed")
    use: dict[str, list[tuple[Any, int]]] = {"person": [], "stand": [], "room": [(closed, 2)]}
    start, end = {}, {}
    for name, ways in jobs.items():
        first = 10 if name == "b" else 0
        start[name], end[name] = m.new_int_var(first, 25, name), m.new_int_var(first, 25, name)
        chosen = [m.new_bool_var(f"{name}{k}") for k in range(len(ways))]
        m.add_exactly_one(chosen)
        for (days, units, places), way in zip(ways, chosen, strict=True):
            m.add(end[name] == start[name] + days).only_enforce_if(way)
            span = m.new_optional_interval_var(start[name], days, end[name], way, name)
            for what, most in [("person", units), *((place, 1) for place in places)]:
                if most:
                    use[what].append((span, most))
    m.add(start["b"] == end["a"])
    m.add(end["c"] >= start["b"] + 2)
    m.add(start["d"] >= end["c"])
    for what, most in (("person", 8), ("stand", 1), ("room", 2)):
        m.add_cumulative([span for span, _units in use[what]], [units for _span, units in use[what]], most)
    done = m.new_int_var(0, 100, "done")
    m.add(done >= end["d"])
    m.minimize(done)
    return m


def test_the_pinned_solver_calls_a_worse_answer_the_best() -> None:
    """One proof of CP-SAT can be wrong, so a verdict says how many of two different models gave it.

    On paper: a on days 8-9, b on 10, c on 11-13, d on 14, the first way each; d is done when day 14
    ends, at 15. The solver proves 17. When a new version gives 15, LIMITS.md names a mistake that is
    no longer there.
    """
    answers = []
    for presolve in (True, False):
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.cp_model_presolve = presolve
        assert solver.solve(_four_jobs()) == cp_model.OPTIMAL
        answers.append(solver.objective_value)
    assert answers == [17, 15]


# ---------- the two models on the same programs ----------


@pytest.mark.parametrize(
    ("first", "objective", "force"),
    [
        (700000, "finish", {}),
        (710000, "stability", {"modes": True, "refs": True}),
        (720000, "finish", {"changeover": True}),
        (740100, "due", {}),
        (750000, "finish", {"events": True}),
        (760000, "due", {"events": True, "modes": True}),
    ],
)
def test_two_models_give_one_verdict_on_random_programs(
    first: int, objective: Any, force: dict[str, Any]
) -> None:
    solved = 0
    for seed in range(first, first + 30):
        try:
            prog = random_program(seed, **force)
        except ValidationError:
            continue
        result = plan(prog, SolveConfig(time_limit_s=2, objective=objective))
        outcome = result.outcome
        assert outcome.claim in (Claim.OPTIMAL, Claim.INFEASIBLE), (seed, outcome)
        assert outcome.proofs >= 1 and outcome.detail != REFUTED_PROOF, (seed, outcome)
        assert result.metadata["second_look"]["plan"] != "refused", seed
        if outcome.ok:
            assert attestation_error(prog, result) is None, seed
            # Both models give the published dates one value.
            rules = second_model._Rules(prog, adjustments_of(result), objective)
            dates = {row.task_id: (row.start_index, row.end_index) for row in result.tasks}
            value = rules.score(Schedule(dates, {}, {})).value
            assert value == result.metadata["objective"]["value"], seed
        solved += 1
    assert solved > 20


@pytest.mark.parametrize("seed", [510627, 510867, 511499])
def test_it_finds_the_plan_the_steps_of_the_kernel_miss(seed: int, monkeypatch: pytest.MonkeyPatch) -> None:
    """The kernel does not hold the people a solve chooses over the changeover before their job."""
    prog = random_program(seed, changeover=True)
    both = plan(prog, SHORT)
    assert (both.outcome.claim, both.metadata["second_look"]["plan"]) == (Claim.OPTIMAL, "better")
    assert both.metadata["skill_binding"] == "second_look"
    assert attestation_error(prog, both) is None
    monkeypatch.setattr(planner, "second_look", lambda *args, **settings: SecondLook())
    alone = plan(prog, SHORT)
    assert alone.outcome.claim is Claim.FEASIBLE
    assert alone.metadata["objective"]["value"] > both.metadata["objective"]["value"]


def test_it_improves_the_plan_of_a_program_too_large_to_prove(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[tuple[Any, ...], dict[str, Any], SecondLook]] = []

    def listen(*args: Any, **settings: Any) -> SecondLook:
        asked.append((args, settings, second_look(*args, **settings)))
        return asked[-1][-1]

    monkeypatch.setattr(planner, "second_look", listen)
    prog = generate(SyntheticSpec(projects=5, seed=2, deadline_slack=3.0))
    result = plan(prog, SolveConfig(time_limit_s=3, objective="stability"))
    assert attestation_error(prog, result) is None
    assert (result.outcome.claim, result.metadata["second_look"]["plan"]) == (Claim.FEASIBLE, "better")
    [(args, settings, look)] = asked
    program_, levers, objective, in_hand = args
    rules = second_model._Rules(program_, levers, objective)
    before, after = rules.score(in_hand).value, result.metadata["objective"]["value"]
    assert after < before
    # The bound is the higher of the two models' and never above the plan.
    kernel_bound = result.metadata["objective"]["kernel_bound"]
    assert 0 < max(look.bound, kernel_bound) < after
    # The answer does not depend on how the turns of its search fell on the cores of the machine.
    assert second_look(*args, **settings) == look


# ---------- a kernel that is wrong ----------


def _queue() -> OKRProgram:
    """One stand, a long job and a short one of two OKR: the short one goes first."""
    jobs = [task("long", 10, "p1", demands=uses("st")), task("short", 1, "p2", demands=uses("st"))]
    return program(jobs, resources=[stand()])


def _kernel(monkeypatch: pytest.MonkeyPatch, answer: Callable[..., ScheduleResult]) -> None:
    real = planner.solve_schedule
    monkeypatch.setattr(planner, "solve_schedule", lambda *args, **kwargs: answer(real, *args, **kwargs))


def test_a_false_optimum_of_the_kernel_is_refuted(monkeypatch: pytest.MonkeyPatch) -> None:
    prog, real = _queue(), planner._kernel_solve
    honest = plan(prog, SHORT)
    assert (honest.outcome.claim, honest.outcome.proofs) == (Claim.OPTIMAL, 2)
    assert (honest.task("short").start_index, honest.task("long").start_index) == (0, 1)

    def misled(compiled: Compiled, *rest: Any) -> ScheduleResult:
        """Solves the program with the short job kept back and calls the answer the best plan."""
        held = [
            op.model_copy(update={"earliest_start": compiled.offset(10)})
            if compiled.op_task.get(op.id) == "short"
            else op
            for op in compiled.problem.operations
        ]
        return real(
            replace(compiled, problem=compiled.problem.model_copy(update={"operations": held})), *rest
        )

    monkeypatch.setattr(planner, "_kernel_solve", misled)
    result = plan(prog, SHORT)
    assert [(r.start_index, r.end_index) for r in result.tasks] == [
        (r.start_index, r.end_index) for r in honest.tasks
    ]
    objective = result.metadata["objective"]
    assert objective["kernel_bound"] > objective["value"] == honest.metadata["objective"]["value"]
    assert (result.outcome.claim, result.outcome.proofs, result.outcome.gap) == (Claim.OPTIMAL, 1, 0.0)
    assert result.outcome.detail == REFUTED_PROOF
    assert "один из расчётов ошибся" in verdict(result.outcome, prog)
    assert attestation_error(prog, result) is None


def test_a_false_infeasible_of_the_kernel_is_refuted(monkeypatch: pytest.MonkeyPatch) -> None:
    prog = _queue()
    _kernel(
        monkeypatch,
        lambda *args, **kwargs: ScheduleResult(solver_name="CPSAT-30", status=SolverStatus.INFEASIBLE),
    )
    result = plan(prog, SHORT)
    assert (result.outcome.claim, result.outcome.proofs) == (Claim.OPTIMAL, 1)
    assert result.outcome.detail == REFUTED_PROOF
    assert attestation_error(prog, result) is None


def test_it_answers_where_the_kernel_ran_out_of_time(monkeypatch: pytest.MonkeyPatch) -> None:
    _kernel(
        monkeypatch,
        lambda *args, **kwargs: ScheduleResult(solver_name="CPSAT-30", status=SolverStatus.TIMEOUT),
    )
    prog = _queue()
    found = plan(prog, SHORT)
    assert (found.outcome.claim, found.outcome.proofs) == (Claim.OPTIMAL, 1)
    assert attestation_error(prog, found) is None
    tight = program(
        [task(name, 3, demands=uses("st"), deadline=date(2026, 10, 9)) for name in "ab"], resources=[stand()]
    )
    assert plan(tight, SHORT).outcome.claim is Claim.INFEASIBLE


def test_an_error_of_the_kernel_is_not_covered_up(monkeypatch: pytest.MonkeyPatch) -> None:
    _kernel(
        monkeypatch,
        lambda *args, **kwargs: ScheduleResult(solver_name="CPSAT-30", status=SolverStatus.ERROR),
    )
    result = plan(_queue(), SHORT)
    assert (result.outcome.ok, result.outcome.claim) == (False, Claim.ERROR)
    assert "second_look" not in result.metadata


# ---------- what it is asked, and what it answers ----------


def test_a_question_whether_there_is_a_plan_takes_no_second_look() -> None:
    assert "second_look" not in plan(_queue(), SHORT, any_plan=True).metadata
    greedy = plan(_queue(), SolveConfig(solver="greedy"))
    assert "second_look" not in greedy.metadata and greedy.outcome.proofs == 0


def test_people_by_groups_bound_the_plan_and_one_by_one_give_it(monkeypatch: pytest.MonkeyPatch) -> None:
    # Three jobs of 0.6 of a person on two people: the group has room for all three at once.
    jobs = [task(f"t{k}", 5, demands=needs("S", 6)) for k in range(3)]
    prog = program(jobs, resources=[person("A", ["S"]), person("B", ["S"])], skills=["S"])
    rules = second_model._Rules(prog, Adjustments(), "finish")

    def look_at(found: Schedule | None) -> SecondLook:
        return second_look(prog, Adjustments(), "finish", found, limit_s=2, seed=42)

    look = look_at(None)
    assert look.found is not None
    assert {who["S"] for who in look.found.people.values()} == {"A", "B"}
    worth = rules.score(look.found)
    assert (worth.late, worth.value) == (10, 10 * (rules.size + 1) + 10) and look.bound == worth.value
    assert look_at(look.found) == replace(look, found=None, work=look_at(look.found).work)
    monkeypatch.setattr(second_model, "_LOOKS", second_model._LOOKS[:1])
    by_groups = look_at(look.found)
    assert (by_groups.bound, by_groups.found) == (5 * (rules.size + 1) + 5, None)


def test_a_look_the_clock_stopped_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(second_model, "LOOKS_CLOCK", 0.0)
    prog = generate(SyntheticSpec(projects=3, seed=7))
    result = plan(prog, SolveConfig(time_limit_s=1))
    assert result.metadata["determinism_violated"] is True


def test_the_longest_lag_and_the_order_of_a_stand_hold_in_its_plan() -> None:
    prog = program(
        [task("a", 3, demands=uses("st")), task("b", 2), task("c", 4, demands=uses("st"))],
        [dep("a", "b", lag=1, max_lag_wd=2)],
        resources=[stand()],
    )
    look = second_look(prog, Adjustments(), "finish", None, limit_s=2, seed=42)
    assert look.found is not None
    dates = look.found.dates
    assert 1 <= dates["b"][0] - dates["a"][1] <= 2
    assert dates["a"][1] <= dates["c"][0] or dates["c"][1] <= dates["a"][0]


# ---------- a saved plan asked about again ----------


def test_a_saved_plan_is_proven_again_or_beaten() -> None:
    prog = generate(SyntheticSpec(projects=1, seed=3, deadline_slack=1.8))
    best, quick = plan(prog, SolveConfig(time_limit_s=5)), plan(prog, SolveConfig(solver="greedy"))
    assert best.outcome.claim is Claim.OPTIMAL
    proof = second_model.prove(prog, best, limit_s=5)
    assert proof.value == proof.bound == best.metadata["objective"]["value"]
    assert (proof.gap, proof.better) == (0.0, None)
    assert proven_again(proof) == "повторный расчёт доказал: по цели расчёта лучшего плана нет"
    beaten = second_model.prove(prog, quick, limit_s=5)
    assert beaten.better == proof.value < beaten.value
    assert proven_again(beaten).startswith("повторный расчёт нашёл план лучше: на ")


@pytest.mark.parametrize(
    ("proof", "says"),
    [
        (PlanProof(1000, 1001), "проверка и расчёт поняли правила по-разному"),
        (PlanProof(1000, 999), "лучше не больше чем на 0,1 % по цели расчёта"),
        (PlanProof(10_000, 9_199), "лучше не больше чем на 8,1 % по цели расчёта"),
        (PlanProof(10_000, 0, better=9_781), "нашёл план лучше: на 2,1 % по цели расчёта"),
        (PlanProof(10_000, 0, better=9_999), "нашёл план лучше: меньше чем на 0,1 % по цели расчёта"),
    ],
)
def test_what_is_said_about_a_plan_asked_again(proof: PlanProof, says: str) -> None:
    """What can still be won is rounded up, what was won is rounded down."""
    assert proven_again(proof).endswith(says)
