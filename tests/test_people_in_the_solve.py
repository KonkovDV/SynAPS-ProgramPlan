"""Small programs whose best plan no person named beforehand can give, or that a solver got wrong.

Every case was found by comparing plans of random programs with a second model written from the
rules of the domain, and cut down to the few tasks that matter. They cover the three steps of
naming people (``planner._solve``): dates for the groups, dates for the people named, and dates
and people in one solve.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

import pytest
from scripts.random_programs import random_program
from synaps.model import ScheduleResult
from synaps.solvers import cpsat_solver

from synaps_programplan import planner
from synaps_programplan.checker import check_plan
from synaps_programplan.model import (
    CapacityException,
    Changeover,
    Demand,
    ExecutionMode,
    OKRProgram,
    Resource,
    StandState,
    Task,
)
from synaps_programplan.planner import SolveConfig, plan
from synaps_programplan.result import Claim, Severity
from tests.conftest import START, dep, person, program, stand, task


def _crew(**people: tuple[int, str]) -> list[Resource]:
    """``h0=(8, "s0 s1")``: a person with eight units and two skills."""
    return [
        person(name, skills.split()).model_copy(update={"capacity_units": units})
        for name, (units, skills) in people.items()
    ]


def _asks(text: str) -> list[Demand]:
    """``"h1 5, ~s0 8"``: five units of a person by name, eight of anyone with the skill."""
    out: list[Demand] = []
    for item in filter(None, text.split(", ")):
        name, units = item.split()
        ref = {"skill_id": name[1:]} if name.startswith("~") else {"resource_id": name}
        out.append(Demand(units=int(units), **ref))
    return out


def _job(name: str, days: int, asks: str = "", project: str = "p1", **extra: Any) -> Task:
    return task(name, days, project, demands=_asks(asks), **extra)


def _either(name: str, fast: tuple[int, str], slow: tuple[int, str], project: str = "p1") -> Task:
    modes = [
        ExecutionMode(code=code, duration_wd=days, demands=_asks(asks))
        for code, (days, asks) in (("fast", fast), ("slow", slow))
    ]
    return task(name, fast[0], project, modes=modes)


@dataclass
class Case:
    program: OKRProgram
    # task -> start, end, and the people or the mode the best plan needs.
    best: dict[str, tuple[int, int, Any]] = field(default_factory=dict)
    binding: str = "in_solve"


def _closed(name: str, first: date, last: date, units: int = 0) -> CapacityException:
    return CapacityException(resource_id=name, start=first, end=last, units_available=units)


def _day(offset: int) -> date:
    return START + timedelta(days=offset)


CASES = {
    # The person who can take the last job is the one the first job was given to.
    "the wrong person was named first": Case(
        program(
            [
                _job("t0", 1, "~s0 8", "p0", earliest_start=_day(6)),
                _job("t1", 1, "", "p0"),
                _job("t2", 1, "", "p1"),
                _job("t5", 3, "~s0 3, ~s1 6", "p1"),
            ],
            [dep("t1", "t2", lag=1), dep("t2", "t5")],
            _crew(h0=(8, "s0 s1"), h1=(8, "s0")),
            skills=["s0", "s1"],
        ),
        {"t5": (3, 6, {"s0": "h1", "s1": "h0"})},
    ),
    # The fast way asks more of one person than anyone has; the slow way asks for nobody.
    "a mode one person cannot carry": Case(
        program([_either("t3", (2, "h3 3, ~s1 8"), (4, ""))], None, _crew(h3=(10, "s1")), skills=["s1"]),
        {"t3": (0, 4, "slow")},
        "exact",
    ),
    "two modes and a link with a longest lag": Case(
        program(
            [_either("t0", (3, "~s0 8"), (5, "")), _either("t1", (1, "h0 5"), (2, ""))],
            [dep("t0", "t1", "SF", 1, max_lag_wd=2)],
            _crew(h0=(10, "s0")),
            skills=["s0"],
        ),
        {"t0": (0, 3, "fast"), "t1": (0, 2, "slow")},
        "exact",
    ),
    # Whoever is away early is the right one for the later days.
    "a person with days off": Case(
        program(
            [_either("t0", (2, "h2 8"), (4, "~s0 2, ~s0 8"))],
            None,
            _crew(h0=(8, "s0"), h1=(8, "s0"), h2=(10, "s0")),
            skills=["s0"],
            capacity_exceptions=[_closed("h2", date(2026, 10, 6), date(2026, 10, 7))],
        ),
        {"t0": (3, 5, "fast")},
    ),
    "a named demand and a skill one person has": Case(
        program(
            [
                _job("t0", 1, "~s1 7, h3 7", "p1"),
                _job("t4", 2, "~s2 2", "p0"),
                _job("t5", 2, "~s2 9", "p1"),
            ],
            None,
            _crew(h0=(10, "s2"), h2=(8, "s1 s2"), h3=(10, "s1")),
            skills=["s1", "s2"],
        ),
        {"t0": (0, 1, {"s1": "h2"}), "t5": (0, 2, {"s2": "h0"})},
    ),
}


@pytest.mark.parametrize("name", CASES)
def test_the_best_choice_of_people_is_found_and_proven(name: str) -> None:
    case = CASES[name]
    result = plan(case.program, SolveConfig(time_limit_s=5))
    assert (result.outcome.claim, result.outcome.gap) == (Claim.OPTIMAL, 0.0), result.outcome.detail
    assert result.metadata["skill_binding"] == case.binding
    for task_id, (start, end, how) in case.best.items():
        row = result.task(task_id)
        assert (row.start_index, row.end_index) == (start, end), task_id
        assert how in (row.bound, row.mode_code), task_id
    assert [v for v in check_plan(case.program, result.tasks) if v.severity is Severity.HARD] == []


def test_a_changeover_that_needs_the_people_of_the_next_job_waits_for_them() -> None:
    """The kernel does not hold the people a solve chooses over the changeover before their job."""
    states = [StandState(id=f"q{k}", resource_id="st0", code=f"q{k}") for k in (0, 1)]
    prog = program(
        [
            _job("t0", 1, "st0 1", "p1", stand_state_id="q1"),
            _job("t1", 1, "h0 2, ~s0 7, st0 1", "p2", stand_state_id="q0"),
        ],
        None,
        [stand("st0"), *_crew(h0=(8, "s0"), h1=(10, "s0"))],
        skills=["s0"],
        stand_states=states,
        changeovers=[Changeover(resource_id="st0", from_state_id="q1", to_state_id="q0", duration_wd=3)],
        capacity_exceptions=[_closed("h1", START, date(2026, 10, 10), 5)],
    )
    result = plan(prog, SolveConfig(time_limit_s=5))
    assert result.outcome.ok
    second = result.task("t1")
    assert (result.task("t0").start_index, second.start_index) == (0, 8)  # h1 is back on day 5
    assert second.bound == {"s0": "h1"}


def test_the_longest_way_to_a_plan_is_what_its_time_limit_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    """``SolveConfig.longest_s``: for the groups, the people named, every choice of people, its people."""
    solves: list[tuple[Any, ...]] = []
    real = planner._kernel_solve

    def counted(*args: Any) -> ScheduleResult:
        solves.append(args)
        return real(*args)

    monkeypatch.setattr(planner, "_kernel_solve", counted)
    assert plan(random_program(720531, changeover=True), SolveConfig(time_limit_s=2)).outcome.ok
    assert len(solves) == planner._KERNEL_SOLVES
    assert planner._KERNEL_CLOCK == cpsat_solver._STRICT_WALL_SAFETY_FACTOR
