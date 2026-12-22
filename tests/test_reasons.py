"""Why no plan is possible: the compiler finds the reason before the solver starts, the screens say it."""

from __future__ import annotations

from datetime import date

import pytest

from synaps_programplan.levers import Adjustments, on_terms_of_its_own
from synaps_programplan.model import ExecutionMode, FreezePolicy, OKRProgram, Resource, Task, TaskStatus
from synaps_programplan.planner import SolveConfig, plan
from synaps_programplan.result import Claim
from synaps_programplan.wording import verdict
from tests.conftest import dep, needs, person, program, stand, task, uses

# The status date is Monday 5 October 2026.
FIFTH, WEEK_LATER, NEXT_DAY = date(2026, 10, 5), date(2026, 10, 12), date(2026, 10, 13)


def _done() -> Task:
    dates = {"actual_start": date(2026, 9, 28), "actual_finish": date(2026, 9, 30)}
    return task("d", 3, status=TaskStatus.DONE, **dates)


def _begun(task_id: str, left: int, **extra: object) -> Task:
    return task(
        task_id, 10, status=TaskStatus.IN_PROGRESS, actual_start=date(2026, 9, 28), remaining_wd=left, **extra
    )


def _approved(start: date, finish: date, **extra: object) -> Task:
    return task("t", 3, planned_start=start, planned_finish=finish, **extra)


def _half(resource_id: str) -> Resource:
    return person(resource_id, ["S"]).model_copy(update={"capacity_units": 5})


HEAVY = [
    ExecutionMode(code="x", duration_wd=5, demands=needs("S", 20)),
    ExecutionMode(code="y", duration_wd=9, demands=needs("S", 30)),
]
CASES: dict[str, tuple[OKRProgram, str]] = {
    "started work past its deadline": (
        program([_begun("t", 5, deadline=date(2026, 10, 7))]),
        "«t» (P1): нужно 5\u00a0р.д., а помещается 3: начало — с даты статуса, потому что работа уже идёт, "
        "окончание — не позже жёсткого срока работы",
    ),
    "not before a day too close to the deadline": (
        program([task("t", 3, earliest_start=WEEK_LATER, deadline=NEXT_DAY)]),
        "«t» (P1): нужно 3\u00a0р.д., а помещается 2: начало — не раньше заданной даты, "
        "окончание — не позже жёсткого срока работы",
    ),
    "a milestone between dates that cross": (
        program([task("t", 0, earliest_start=WEEK_LATER, deadline=FIFTH)]),
        "«t» (P1): даты несовместимы: начало — не раньше заданной даты, "
        "окончание — не позже жёсткого срока работы",
    ),
    "a pin past the deadline": (
        program([_approved(WEEK_LATER, date(2026, 10, 14), pinned=True, deadline=NEXT_DAY)]),
        "«t» (P1): нужно 3\u00a0р.д., а помещается 2: начало — в закреплённый день, "
        "окончание — не позже жёсткого срока работы",
    ),
    "a pin before the status date": (
        program([_approved(date(2026, 10, 2), date(2026, 10, 6), pinned=True)]),
        "«t» (P1): нужно 3\u00a0р.д., а помещается 2: начало — не раньше даты статуса, "
        "окончание — по закреплённому дню начала",
    ),
    "a frozen day past the deadline": (
        program(
            [_approved(WEEK_LATER, date(2026, 10, 14), deadline=NEXT_DAY)],
            freeze=FreezePolicy(freeze_until=date(2026, 10, 20)),
        ),
        "«t» (P1): нужно 3\u00a0р.д., а помещается 2: начало — в замороженный день, "
        "окончание — не позже жёсткого срока работы",
    ),
    "a shift limit spent before the status date": (
        program([_approved(date(2026, 9, 28), date(2026, 9, 30), shift_limit_wd=2)]),
        "«t» (P1): нужно 3\u00a0р.д., а помещается 0: начало — не раньше даты статуса, "
        "окончание — не позже, чем разрешает предел сдвига",
    ),
    "a wait after finished work": (
        program([_done(), task("t", 3, deadline=NEXT_DAY)], [dep("d", "t", lag=9)]),
        "«t» (P1): нужно 3\u00a0р.д., а помещается 0: начало — после работы «d» (P1), "
        "окончание — не позже жёсткого срока работы",
    ),
    "the largest lag after finished work": (
        program([_done(), task("t", 3, earliest_start=WEEK_LATER)], [dep("d", "t", max_lag_wd=5)]),
        "«t» (P1): нужно 3\u00a0р.д., а помещается 1: начало — не раньше заданной даты, "
        "окончание — не позже наибольшего лага после работы «d» (P1)",
    ),
    "nobody has as much of the skill": (
        program([task("t", 3, demands=needs("S"))], resources=[_half("A"), _half("B")], skills=["S"]),
        "«t» (P1): нужен один человек с компетенцией «S» на 100 % ставки, а у каждого не больше 50 %",
    ),
    "nobody has the skill": (
        program([task("t", 3, demands=needs("S"))], skills=["S"]),
        "«t» (P1): нужен один человек с компетенцией «S» на 100 % ставки, а такой компетенции нет ни у кого",
    ),
    "no mode has its people": (
        program([task("t", 5, modes=HEAVY)], resources=[person("A", ["S"])], skills=["S"]),
        "«t» (P1): ни один режим не укомплектовать людьми: нужен один человек с компетенцией «S» "
        "на 200 % ставки, а у каждого не больше 100 %",
    ),
    "started work on one stand": (
        program(
            [_begun("t", 3, demands=uses("st")), _begun("u", 1, demands=uses("st"))], resources=[stand()]
        ),
        "«st»: занято 2 при ёмкости 1 (05.10.2026, 1\u00a0р.д.): начатые работы «t» (P1), «u» (P1) идут "
        "с даты статуса без перерыва",
    ),
    "started work of one skill": (
        program(
            [_begun("t", 2, demands=needs("S")), _begun("u", 3, demands=needs("S", 5))],
            resources=[person("A", ["S"])],
            skills=["S"],
        ),
        "Компетенция «S»: спрос 150 % ставки при доступных 100 % (05.10.2026–06.10.2026, 2\u00a0р.д.): "
        "начатые работы «t» (P1), «u» (P1) идут с даты статуса без перерыва",
    ),
}


@pytest.mark.parametrize("name", CASES)
def test_the_verdict_says_why_no_plan_is_possible(name: str) -> None:
    prog, reason = CASES[name]
    result = plan(prog, SolveConfig(time_limit_s=5))
    assert result.outcome.claim is Claim.INFEASIBLE and result.outcome.proofs == 2
    assert verdict(result.outcome, prog).split(". ", 1)[1] == reason


def test_a_verdict_about_a_variant_says_so() -> None:
    """Without the reserve there is a plan, so "there is no plan" would be false."""
    due = date(2026, 10, 7)
    halves = [task(name, 3, demands=uses("A", 5), deadline=due) for name in ("t", "u")]
    prog = program(halves, resources=[person("A")])
    assert plan(prog, SolveConfig(time_limit_s=5)).outcome.ok
    kept = plan(prog, SolveConfig(time_limit_s=5), adjustments=Adjustments(capacity_scale={"A": 0.8}))
    assert kept.outcome.claim is Claim.INFEASIBLE and on_terms_of_its_own(kept)
    assert verdict(kept.outcome, prog, variant=True) == (
        "в условиях этого варианта доказано двумя независимыми расчётами: "
        "плана, который выполняет все требования, нет"
    )
