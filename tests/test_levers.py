"""What a plan was solved under is stored with it, and whatever reads the plan reads that too.

A capacity reserve, a cap on the finish and an edit made by hand are not in the program. The
reasons, the "what if it stayed" answers and the risk draws of such a plan take them from the
plan (``levers.adjustments_of``): read without them, a plan contradicts its own explanation.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from synaps_programplan.compiler import compile_program
from synaps_programplan.edits import repair_with_moves
from synaps_programplan.explanations import attach_counterfactuals, counterfactual, explain
from synaps_programplan.levers import Adjustments, adjustments_of
from synaps_programplan.model import (
    Baseline,
    BaselineDates,
    CapacityException,
    Changeover,
    OKRProgram,
    StandState,
)
from synaps_programplan.montecarlo import simulate
from synaps_programplan.planner import SolveConfig, plan
from synaps_programplan.result import PlanResult
from synaps_programplan.scenarios import run_scenarios
from tests.conftest import START, dep, needs, person, program, stand, task, uses

FAST = SolveConfig(time_limit_s=5)
WEEK = BaselineDates(start=START, finish=date(2026, 10, 9))
NEXT_WEEK = BaselineDates(start=date(2026, 10, 12), finish=date(2026, 10, 16))


def _quiet_draws(prog: OKRProgram, result: PlanResult) -> tuple[int, date | None]:
    """Draws kept of three without any spread, and the finish they give: those of the plan."""
    found = simulate(prog, result, runs=3, seed=1, low_factor=1, high_factor=1)
    assert found.warnings == [w for w in found.warnings if "доверительного интервала" in w]
    return found.scheduled_runs, found.program_finish["p50"]


def test_the_levers_of_a_plan_are_read_back_from_it() -> None:
    levers = Adjustments(
        extra_lo={"a": 1},
        extra_hi={"a": 9},
        last_start={"a": 3},
        capacity_scale={"eng": 0.8},
        due_override={"a": 5},
        ignore_due_projects=frozenset({"p2"}),
    )
    prog = program([task("a", 5, demands=uses("eng", 5))], resources=[person("eng")])
    assert adjustments_of(plan(prog, FAST, adjustments=levers)) == levers


def test_risk_draws_of_the_reserve_variant_reproduce_its_dates() -> None:
    """A reserve on a group still lets one of its people work full time, and so do the draws."""
    prog = program(
        [
            task("a", 5, "p1", demands=needs("weld", 10)),
            task("b", 5, "p2", demands=needs("weld", 10)),
        ],
        resources=[person("ivanov", ["weld"]), person("petrov", ["weld"])],
        skills=["weld"],
    )
    plans = run_scenarios(prog, FAST)
    apart = plans.by_id("B")
    assert (plans.by_id("A").kpi or apart.kpi).program_finish == date(2026, 10, 9)  # type: ignore[union-attr]
    assert apart.kpi is not None and apart.kpi.program_finish == date(2026, 10, 16)
    assert _quiet_draws(prog, apart) == (3, date(2026, 10, 16))


def test_risk_draws_take_the_slot_right_after_the_next_job_of_a_stand() -> None:
    days = compile_program(program([task("x", 1)])).axis.days
    states = [StandState(id=f"s{code}", resource_id="st", code=code) for code in "ABC"]
    prog = program(
        [
            task("j1", 1, demands=uses("st"), stand_state_id="sA"),
            task("j2", 1, demands=uses("st"), stand_state_id="sB", earliest_start=days[20]),
            task("j3", 1, demands=[*uses("st"), *uses("p", 10)], stand_state_id="sC"),
        ],
        [dep("j1", "j2"), dep("j1", "j3")],
        resources=[stand(), person("p")],
        stand_states=states,
        changeovers=[
            Changeover(resource_id="st", from_state_id="sA", to_state_id="sB", duration_wd=1),
            Changeover(resource_id="st", from_state_id="sA", to_state_id="sC", duration_wd=10),
        ],
        capacity_exceptions=[
            CapacityException(resource_id="p", start=days[k], end=days[k], units_available=0) for k in (5, 12)
        ],
    )
    result = plan(prog, FAST)
    assert result.task("j3").start_index == 21  # after j2, whose state needs no changeover to C
    assert _quiet_draws(prog, result) == (3, result.kpi.program_finish)  # type: ignore[union-attr]


def _one_stand(**baseline: BaselineDates) -> dict[str, Any]:
    return {"resources": [stand()], "baseline": Baseline(id="bl", task_dates=baseline)}


def test_the_what_if_of_an_edited_plan_is_about_the_program_not_the_edited_plan() -> None:
    """A gave its week on the stand to B; dragging C later does not make A's own dates impossible."""
    prog = program(
        [task("A", 5, demands=uses("st")), task("B", 5, demands=uses("st")), task("C", 3)],
        **_one_stand(A=WEEK, B=WEEK, C=BaselineDates(start=START, finish=date(2026, 10, 7))),
    )
    base = plan(prog, FAST, scenario_id="A")
    edited = repair_with_moves(prog, base, {"C": date(2026, 10, 19)}, FAST)
    late = next(row.task_id for row in edited.tasks if row.task_id != "C" and row.shift_wd)
    answer = counterfactual(prog, edited, late)
    assert answer["claim"] == "OPTIMAL"
    assert answer["text"] == (
        f"Если оставить «{late}» на утверждённых датах: окончание программы +0\u00a0р.д., "
        "просроченных вех +0, сдвинется других работ: 1"
    )


def test_the_what_if_of_the_stability_variant_may_start_other_work_early() -> None:
    prog = program(
        [
            task("A", 5, demands=uses("st")),
            task("B", 5, demands=uses("st"), deadline=date(2026, 10, 16)),
        ],
        **_one_stand(A=NEXT_WEEK, B=NEXT_WEEK),
    )
    stable = run_scenarios(prog, FAST).by_id("C")
    assert {row.task_id: row.start_index for row in stable.tasks} == {"A": 10, "B": 5}
    stable.explanations = explain(prog, stable)
    attach_counterfactuals(prog, stable)
    (moved,) = stable.explanations
    assert moved.task_id == "A" and moved.counterfactual is not None
    assert moved.counterfactual["claim"] == "OPTIMAL"  # B a week early and A in its week: a plan


def test_a_what_if_the_variant_does_not_allow_says_that_the_program_does() -> None:
    """The reserve of variant B leaves one unit of a stand of two, and a cap leaves no later finish."""
    pair = program(
        [
            task("P", 5, demands=uses("st")),
            task("Q", 5, "p2", demands=uses("st"), deadline=date(2026, 10, 9)),
        ],
        resources=[stand(capacity=2)],
        baseline=Baseline(id="bl", task_dates={"P": WEEK, "Q": WEEK}),
    )
    kept = plan(pair, FAST, adjustments=Adjustments(capacity_scale={"st": 0.5}))
    tail = program(
        [task("X", 5, demands=uses("st")), task("Q", 5, demands=uses("st")), task("W", 40)],
        [dep("Q", "W")],
        **_one_stand(X=WEEK, Q=NEXT_WEEK),
    )
    capped = plan(tail, FAST, adjustments=Adjustments(extra_hi={"W": 47}))
    for prog, result, task_id in ((pair, kept, "P"), (tail, capped, "X")):
        assert result.task(task_id).shift_wd == 5
        answer = counterfactual(prog, result, task_id)
        assert (answer["claim"], answer["scope"]) == ("INFEASIBLE", "variant")
        assert answer["text"] == (
            f"Оставить «{task_id}» на утверждённых датах нельзя в условиях этого варианта; "
            "без его резерва и пределов такой план есть"
        )


def test_a_what_if_no_plan_allows_says_so_about_the_program() -> None:
    both = {"demands": uses("st"), "deadline": date(2026, 10, 16)}
    prog = program(
        [task("A", 5, **both), task("B", 5, **both, earliest_start=START)],
        [dep("B", "A")],
        **_one_stand(A=WEEK, B=WEEK),
    )
    result = plan(prog, FAST)
    answer = counterfactual(prog, result, "A")
    assert (answer["claim"], answer["scope"]) == ("INFEASIBLE", "program")
