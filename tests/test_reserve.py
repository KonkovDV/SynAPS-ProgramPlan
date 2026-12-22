"""The capacity reserve of variant B: how much work goes on at once, never whether it can be done.

A share of a person or a stand held back must not forbid what no date can help: a task that takes
all of the resource, work already under way, work whose start is pinned or frozen. Both models of
the program read the rule on their own, so every plan here is proven twice.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from synaps_programplan.levers import Adjustments
from synaps_programplan.model import (
    CapacityException,
    ExecutionMode,
    FreezePolicy,
    OKRProgram,
    Resource,
    Task,
    TaskStatus,
)
from synaps_programplan.planner import SolveConfig, plan
from synaps_programplan.result import Claim, PlanResult
from synaps_programplan.scenarios import reserve_of, run_scenarios, shared_resources
from tests.conftest import START, dep, needs, person, program, stand, task, uses

FAST = SolveConfig(time_limit_s=5)


def _keeping(prog: OKRProgram, scale: float = 0.8) -> PlanResult:
    """The best plan of ``prog`` with a reserve on everything it has, proven by both models."""
    levers = Adjustments(capacity_scale={resource.id: scale for resource in prog.resources})
    result = plan(prog, FAST, adjustments=levers)
    assert (result.outcome.claim, result.outcome.proofs) == (Claim.OPTIMAL, 2), result.outcome.detail
    return result


def _days(result: PlanResult) -> dict[str, tuple[int, int]]:
    return {row.task_id: (row.start_index, row.end_index) for row in result.tasks}


def _begun(task_id: str, left: int, **extra: Any) -> Task:
    began = date(2026, 9, 28)
    return task(task_id, 10, status=TaskStatus.IN_PROGRESS, actual_start=began, remaining_wd=left, **extra)


def test_a_reserve_limits_the_work_that_goes_on_at_once() -> None:
    halves = [task(name, 3, demands=uses("crew", 5)) for name in ("a", "b")]
    prog = program(halves, resources=[stand("crew", capacity=10)])
    assert sorted(_days(plan(prog, FAST)).values()) == [(0, 3), (0, 3)]
    assert sorted(_days(_keeping(prog)).values()) == [(0, 3), (3, 6)]


def _absent(resource_id: str) -> CapacityException:
    return CapacityException(resource_id=resource_id, start=START, end=date(2027, 12, 31), units_available=0)


WHOLE = {
    "a person on full time": program([task("t", 3, demands=uses("A", 10))], resources=[person("A")]),
    "a crew taken whole": program([task("t", 3, demands=uses("c", 7))], resources=[stand("c", capacity=7)]),
    "the only one with the skill": program(
        [task("t", 3, demands=needs("S"))], resources=[person("A", ["S"])], skills=["S"]
    ),
    "a colleague who is away": program(
        [task("t", 3, demands=needs("S"))],
        resources=[person("A", ["S"]), person("B", ["S"])],
        skills=["S"],
        capacity_exceptions=[_absent("B")],
    ),
    "the fast mode": program(
        [
            task(
                "t",
                3,
                modes=[
                    ExecutionMode(code="fast", duration_wd=3, demands=uses("A", 10)),
                    ExecutionMode(code="slow", duration_wd=9, demands=uses("A", 5)),
                ],
            )
        ],
        resources=[person("A")],
    ),
}


@pytest.mark.parametrize("name", WHOLE)
def test_a_reserve_bans_no_task_on_its_own(name: str) -> None:
    assert _days(_keeping(WHOLE[name])) == {"t": (0, 3)}


def test_a_reserve_does_not_stop_work_under_way() -> None:
    begun = [_begun("t", 3, demands=uses("A", 6)), _begun("u", 2, demands=uses("A", 4))]
    prog = program([*begun, task("next", 2, demands=uses("A", 4))], resources=[person("A")])
    assert _days(plan(prog, FAST))["next"] == (2, 4)
    # Together the two take all of A. The next one waits until the reserve is there again.
    assert _days(_keeping(prog)) == {"t": (0, 3), "u": (0, 2), "next": (3, 5)}


@pytest.mark.parametrize("freeze", [FreezePolicy(), FreezePolicy(freeze_until=date(2026, 10, 9))])
def test_a_reserve_leaves_fixed_starts_alone(freeze: FreezePolicy) -> None:
    dates = {"planned_start": date(2026, 10, 7), "planned_finish": date(2026, 10, 9)}
    pinned = freeze.freeze_until is None
    fixed = [task(name, 3, demands=uses("A", 5), pinned=pinned, **dates) for name in ("a", "b")]
    prog = program([*fixed, task("c", 2, demands=uses("A", 5))], resources=[person("A")], freeze=freeze)
    assert _days(_keeping(prog)) == {"a": (2, 5), "b": (2, 5), "c": (0, 2)}


def _shared(units: int, *people: Resource, **extra: Any) -> OKRProgram:
    asks = needs("S", units) if extra.pop("by_skill", False) else uses("A", units)
    return program(
        [task("a", 2, "p1", demands=asks), task("b", 2, "p2", demands=asks)], None, [*people], **extra
    )


def test_the_resource_variant_is_made_when_there_is_something_to_keep() -> None:
    # Both OKRs take the whole person: a reserve would change nothing but the name of the plan.
    whole = _shared(10, person("A"))
    levers = Adjustments(capacity_scale={"A": 0.8})
    assert reserve_of(whole, levers) == {"resources": {"A": 0}, "skills": {}}
    assert [item.scenario_id for item in run_scenarios(whole, FAST).plans] == ["A"]

    half = _shared(5, person("A"))
    assert reserve_of(half, levers) == {"resources": {"A": 2}, "skills": {}}
    base, kept = run_scenarios(half, FAST).plans
    assert kept.scenario_id == "B" and kept.metadata["capacity_reserve_units"] == reserve_of(half, levers)
    assert sorted(_days(base).values()) == [(0, 2), (0, 2)]
    assert sorted(_days(kept).values()) == [(0, 2), (2, 4)]


def test_the_reserve_of_a_group_is_kept_together() -> None:
    group = _shared(
        10, person("A", ["S"]), person("B", ["S"]), person("C", ["S"]), by_skill=True, skills=["S"]
    )
    levers = Adjustments(capacity_scale=dict.fromkeys("ABC", 0.8))
    assert reserve_of(group, levers) == {"resources": {}, "skills": {"S": 6}}
    assert sorted(_days(_keeping(group)).values()) == [(0, 2), (0, 2)]


def test_finished_work_shares_nothing() -> None:
    done = {"status": TaskStatus.DONE, "actual_start": date(2026, 9, 28), "actual_finish": date(2026, 9, 29)}
    jobs = [task("a", 2, "p1", demands=uses("st"), **done), task("b", 2, "p2", demands=uses("st"))]
    assert shared_resources(program(jobs, [dep("a", "b")], [stand()])) == []
    jobs.append(task("c", 2, "p1", demands=uses("st")))
    assert shared_resources(program(jobs, [dep("a", "b")], [stand()])) == ["st"]
