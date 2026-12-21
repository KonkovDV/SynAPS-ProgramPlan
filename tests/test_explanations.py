from __future__ import annotations

from datetime import date
from typing import Any

from synaps_programplan.explanations import explain, explanation_gaps, fact_errors
from synaps_programplan.levers import Adjustments
from synaps_programplan.model import OKRProgram
from synaps_programplan.planner import SolveConfig, plan
from synaps_programplan.result import CauseKind, Explanation
from synaps_programplan.scenarios import WhatIf, program_for_plan, run_scenarios
from tests.conftest import START, dep, needs, person, program, stand, task, uses


def test_stored_explanation_matches_a_fresh_reading_of_the_plan() -> None:
    monday = date(2026, 10, 5)
    wednesday = date(2026, 10, 7)
    prog = program(
        [
            task(
                "a",
                3,
                "p1",
                demands=uses("st"),
                planned_start=monday,
                planned_finish=wednesday,
            ),
            task(
                "b",
                3,
                "p2",
                demands=uses("st"),
                planned_start=monday,
                planned_finish=wednesday,
            ),
        ],
        resources=[stand()],
    )
    result = plan(prog, SolveConfig(solver="greedy"))
    assert result.outcome.ok
    result.explanations = explain(prog, result)
    assert result.explanations
    assert result.explanations[0].text == (
        "«b» сдвинута на 3\u00a0р.д. позже: ресурс «st» занят 07.10.2026 работой «a» (P1)"
    )
    assert explanation_gaps(prog, result) == []
    result.explanations[0].text = "работа сдвинута по другой причине"
    assert explanation_gaps(prog, result)


def test_what_if_reasons_are_read_from_the_changed_program() -> None:
    monday = date(2026, 10, 5)
    wednesday = date(2026, 10, 7)
    prog = program(
        [
            task("a", 3, "p1", demands=uses("st"), planned_start=monday, planned_finish=wednesday),
            task("b", 3, "p2", demands=uses("st"), planned_start=monday, planned_finish=wednesday),
        ],
        resources=[stand()],
    )
    bundle = run_scenarios(
        prog,
        SolveConfig(solver="greedy", time_limit_s=2),
        what_ifs=[WhatIf(label="второй стенд", add_capacity={"st": 1})],
    )
    found = bundle.by_id("E1")
    assert found.outcome.ok
    found.explanations = explain(prog, found)
    assert explanation_gaps(prog, found)
    solved = program_for_plan(prog, found)
    found.explanations = explain(solved, found)
    assert explanation_gaps(solved, found) == []
    assert explanation_gaps(prog, found)


def _reasons(prog: OKRProgram, objective: str = "finish", **levers: Any) -> dict[str, Explanation]:
    """Accepted plan of ``prog`` under ``levers`` -> the reason of each task, checked against the plan."""
    config = SolveConfig(time_limit_s=6, objective=objective)  # type: ignore[arg-type]
    result = plan(prog, config, adjustments=Adjustments(**levers))
    assert result.outcome.ok, result.outcome.detail
    result.explanations = explain(prog, result)
    assert explanation_gaps(prog, result) == []
    assert fact_errors(prog, result) == []
    return {item.task_id: item for item in result.explanations}


def test_a_capacity_reserve_is_not_called_a_vacation() -> None:
    week = {"planned_start": START, "planned_finish": date(2026, 10, 7)}
    prog = program(
        [task(name, 3, demands=uses("eng", 5), **week) for name in ("a", "b")], resources=[person("eng")]
    )
    assert _reasons(prog) == {}  # both fit the person at once
    (late,) = _reasons(prog, capacity_scale={"eng": 0.8}).values()
    assert late.cause_code == "CAPACITY_RESERVE"
    assert late.fact is not None and late.fact.resource_id == "eng"
    assert late.text == (
        f"«{late.task_id}» сдвинута на 3\u00a0р.д. позже: у ресурса «eng» резерв варианта оставил "
        "80 % из 100 %, из них занято 50 %, а работе нужно 50 % (07.10.2026)"
    )


def test_a_person_who_is_busy_is_named_before_the_reserve() -> None:
    week = {"planned_start": START, "planned_finish": date(2026, 10, 7)}
    prog = program(
        [
            task("a", 3, "p1", demands=uses("eng", 6), **week),
            task("b", 3, "p2", demands=uses("eng", 6), **week),
        ],
        resources=[person("eng")],
    )
    (late,) = _reasons(prog, capacity_scale={"eng": 0.8}).values()
    other, code = ("a", "P1") if late.task_id == "b" else ("b", "P2")
    assert late.cause_code == "RESOURCE_CONTENTION"
    assert late.fact is not None and late.fact.kind is CauseKind.RESOURCE_CAPACITY
    assert late.text == (
        f"«{late.task_id}» сдвинута на 3\u00a0р.д. позже: ресурс «eng» занят 07.10.2026 "
        f"работой «{other}» ({code})"
    )


def test_the_reserve_of_a_group_is_explained_by_the_group() -> None:
    """Every one of the three people has room for the third job; the group of them keeps a reserve."""
    week = {"planned_start": START, "planned_finish": date(2026, 10, 7)}
    prog = program(
        [task(name, 3, demands=needs("s", 5), **week) for name in ("a", "b", "c")],
        resources=[person("h1", ["s"]), person("h2", ["s"]), person("h3", ["s"])],
        skills=["s"],
    )
    assert _reasons(prog) == {}
    (late,) = _reasons(prog, capacity_scale={"h1": 0.4, "h2": 0.4, "h3": 0.4}).values()
    assert late.cause_code == "CAPACITY_RESERVE" and late.cause_refs[0] == "s"
    assert late.fact is not None and late.fact.kind is CauseKind.SKILL_CAPACITY
    assert "у группы «s» резерв варианта оставил 120 % из 300 %, из них занято 100 %" in late.text
    assert late.text.endswith("а работе нужно 50 % (07.10.2026)")


def _deadline_before_approved() -> OKRProgram:
    """``b`` was approved for a week past its new deadline; ``a`` feeds it, ``c`` follows it."""
    return program(
        [
            task("a", 5, planned_start=date(2026, 10, 19), planned_finish=date(2026, 10, 23)),
            task(
                "b",
                5,
                planned_start=date(2026, 10, 26),
                planned_finish=date(2026, 10, 30),
                deadline=date(2026, 10, 23),
            ),
            task("c", 2, "p2", planned_start=date(2026, 11, 2), planned_finish=date(2026, 11, 3)),
        ],
        [dep("a", "b"), dep("b", "c")],
    )


def test_work_put_earlier_than_approved_is_explained_by_what_does_not_let_it_wait() -> None:
    told = _reasons(_deadline_before_approved(), "stability")
    assert {name: (item.shift_wd, item.cause_code, item.chain) for name, item in told.items()} == {
        "a": (-5, "SUCCESSOR", ["a", "b"]),
        "b": (-5, "WINDOW_DEADLINE", ["b"]),
    }
    assert told["a"].text == (
        "«a» перенесена на 5\u00a0р.д. раньше, позже нельзя: её ждёт «b» (связь «окончание — начало»); "
        "первопричина через 1 звено: «b» — у неё директивный срок"
    )


def test_work_put_as_early_as_it_can_is_explained_by_what_does_not_let_it_start_earlier_still() -> None:
    told = _reasons(_deadline_before_approved())
    assert [told[name].shift_wd for name in "abc"] == [-10, -10, -10]
    assert told["a"].text == (
        "«a» перенесена на 10\u00a0р.д. раньше, ещё раньше нельзя: "
        "не может начаться раньше даты статуса программы"
    )
    assert told["c"].cause_code == "CROSS_PROJECT_DEPENDENCY" and told["c"].chain == ["c", "b", "a"]


def test_every_moved_task_has_a_fact_that_matches_the_plan() -> None:
    monday = date(2026, 10, 5)
    prog = program(
        [
            task("a", 3, planned_start=monday, planned_finish=date(2026, 10, 7)),
            task("b", 1, planned_start=monday, planned_finish=monday),
        ],
        [dep("a", "b")],
    )
    result = plan(prog, SolveConfig(solver="greedy"))
    assert result.outcome.ok
    result.explanations = explain(prog, result)
    moved = {row.task_id for row in result.tasks if row.shift_wd}
    assert moved
    assert moved <= {item.task_id for item in result.explanations if item.fact is not None}
    assert fact_errors(prog, result) == []
    held = next(item for item in result.explanations if item.task_id == "b")
    assert held.fact is not None
    assert held.fact.kind in (CauseKind.PRECEDENCE, CauseKind.MAX_LAG)
    assert held.fact.blocker_task_id == "a"
    assert CauseKind.SETUP_TRANSITION.value == "SETUP_TRANSITION"
    assert CauseKind.MODE_SELECTION.value == "MODE_SELECTION"
    held.fact.dates = ["1999-01-01"]
    assert any("1999-01-01" in item or "даты начала" in item for item in fact_errors(prog, result))


def test_a_start_the_stability_variant_holds_is_explained_by_that_hold() -> None:
    """The variant keeps every task no earlier than approved: a late task there is not «free to choose»."""
    prog = program(
        [
            task(
                "z",
                5,
                planned_start=date(2026, 10, 19),
                planned_finish=date(2026, 10, 23),
                due_date=date(2026, 10, 9),
            )
        ]
    )
    result = plan(prog, SolveConfig(time_limit_s=5, objective="stability"))
    assert result.task("z").start == date(2026, 10, 19)
    assert [item.cause_code for item in explain(prog, result)] == ["WINDOW_SCENARIO"]
