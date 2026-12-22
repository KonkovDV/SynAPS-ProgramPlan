"""Plans whose dates can be counted on paper, one for each rule that a solver model got wrong once.

START is Monday 5 October 2026, the calendar is the five-day week.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest
from scripts.random_programs import random_program

from synaps_programplan import scenarios
from synaps_programplan.model import (
    CapacityException,
    ExceptionReason,
    ExecutionMode,
    OKRProgram,
    Project,
    TaskStatus,
)
from synaps_programplan.montecarlo import simulate
from synaps_programplan.planner import SolveConfig, plan, plan_hash
from synaps_programplan.publish import attestation_error
from synaps_programplan.result import REFUTED_PROOF, Claim, Outcome, PlanResult
from synaps_programplan.wording import verdict
from tests.conftest import dep, morning, program, stand, task, uses

FAST = SolveConfig(time_limit_s=2)


def _october(day: int) -> date:
    return date(2026, 10, day)


def _closed(first: date, last: date, resource: str = "st") -> CapacityException:
    return CapacityException(
        resource_id=resource, start=first, end=last, units_available=0, reason=ExceptionReason.MAINTENANCE
    )


def _dates(result: PlanResult) -> dict[str, tuple[int, int]]:
    """Task -> its first and last day of October."""
    assert result.outcome.ok, result.outcome.detail
    return {row.task_id: (row.start.day, row.finish.day) for row in result.tasks}


def _proven(prog: OKRProgram) -> PlanResult:
    result = plan(prog, FAST)
    assert result.outcome.proofs == 2, result.outcome
    return result


# ---------- days ----------


def test_milestones_take_no_day_however_many_there_are() -> None:
    """The kernel gives every operation a minute; a chain of milestones must not cost days."""
    chain = [task("a", 2), task("m1", 0), task("m2", 0), morning("s1"), morning("s2"), task("b", 1)]
    links = [dep(left.id, right.id) for left, right in zip(chain, chain[1:], strict=False)]
    result = _proven(program(chain, links))
    assert _dates(result) == {
        "a": (5, 6),
        "m1": (6, 6),
        "m2": (6, 6),
        "s1": (7, 7),
        "s2": (7, 7),
        "b": (7, 7),
    }


def test_a_closure_a_year_away_is_not_the_finish_of_the_plan() -> None:
    """Closures are work of the kernel's own; counted into the finish they left the gap open."""
    far = _closed(date(2027, 10, 4), date(2027, 10, 29))
    result = _proven(program([task("a", 3, demands=uses("st"))], [], [stand()], capacity_exceptions=[far]))
    assert _dates(result) == {"a": (5, 7)}
    assert result.metadata["objective"]["kernel_bound"] == result.metadata["objective"]["value"]


# ---------- modes, held starts and lags ----------


def _two_ways(first: str | None, second: str | None, days: tuple[int, int], **extra: Any) -> dict[str, Any]:
    ways = zip(("fast", "slow"), (first, second), days, strict=True)
    modes = [
        ExecutionMode(code=code, duration_wd=length, demands=uses(where) if where else [])
        for code, where, length in ways
    ]
    return {"modes": modes, **extra}


def test_a_pinned_start_holds_in_every_mode() -> None:
    """The faster way has no stand that week. The slower one ends later and still starts on the day."""
    pinned = _two_ways(
        "st", None, (3, 5), pinned=True, planned_start=_october(12), planned_finish=_october(14)
    )
    prog = program(
        [task("a", 3, **pinned), task("b", 1)],
        [dep("a", "b", max_lag_wd=0)],
        [stand()],
        capacity_exceptions=[_closed(_october(12), _october(16))],
    )
    result = _proven(prog)
    assert _dates(result) == {"a": (12, 16), "b": (19, 19)}
    assert result.task("a").mode_code == "slow"


@pytest.mark.parametrize("slow_needs", [None, "st"])
def test_a_shift_limit_counts_from_the_approved_start_in_every_mode(slow_needs: str | None) -> None:
    limited = _two_ways(
        "st",
        slow_needs,
        (2, 4),
        shift_limit_wd=1,
        planned_start=_october(14),
        planned_finish=_october(15),
    )
    prog = program(
        [task("a", 2, **limited)],
        [],
        [stand()],
        capacity_exceptions=[_closed(_october(12), _october(20))],
    )
    result = _proven(prog)
    if slow_needs is None:  # a day earlier than approved and no more, whatever its end is
        assert _dates(result) == {"a": (13, 16)} and result.task("a").mode_code == "slow"
    else:  # both ways need the stand, and it opens too late for the limit
        assert result.outcome.claim is Claim.INFEASIBLE


@pytest.mark.parametrize(("closed_until", "start"), [(None, 8), (8, 9), (9, None)])
def test_a_lag_counts_from_the_day_the_work_was_done(closed_until: int | None, start: int | None) -> None:
    """Done on Friday 2 October. Three to four working days later is the 8th or the 9th."""
    done = task("a", 5, status=TaskStatus.DONE, actual_start=date(2026, 9, 28), actual_finish=_october(2))
    lost = [] if closed_until is None else [_closed(_october(8), _october(closed_until))]
    prog = program(
        [done, task("b", 1, demands=uses("st"))],
        [dep("a", "b", lag=3, max_lag_wd=4)],
        [stand()],
        capacity_exceptions=lost,
    )
    result = _proven(prog)
    if start is None:
        assert result.outcome.claim is Claim.INFEASIBLE
    else:
        assert _dates(result)["b"] == (start, start)


# ---------- the priority variant ----------


def _two_levels() -> OKRProgram:
    """The junior OKR is due first, the senior one has the same stand."""
    base = program(
        [
            task("senior", 3, "p1", demands=uses("st"), due_date=_october(7)),
            task("junior", 2, "p2", demands=uses("st"), due_date=_october(6)),
        ],
        [],
        [stand()],
    )
    projects = [
        Project(id=key, code=key, name=key, priority=rank) for key, rank in (("p1", 700), ("p2", 500))
    ]
    return base.model_copy(update={"projects": projects})


def test_the_priority_variant_is_no_optimum_over_a_level_that_was_not_proven(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prog, real = _two_levels(), scenarios.plan

    def hesitant(*args: Any, **kwargs: Any) -> PlanResult:
        result = real(*args, **kwargs)
        if kwargs["adjustments"].ignore_due_projects:  # the step of the senior level
            result.outcome = result.outcome.model_copy(
                update={"claim": Claim.FEASIBLE, "proofs": 0, "gap": 0.1}
            )
        return result

    sure = scenarios.priority_plan(prog, FAST)
    assert sure is not None and sure.outcome.claim is Claim.OPTIMAL and _dates(sure)["senior"] == (5, 7)
    monkeypatch.setattr(scenarios, "plan", hesitant)
    unsure = scenarios.priority_plan(prog, FAST)
    assert unsure is not None and unsure.outcome.claim is Claim.FEASIBLE
    assert (unsure.outcome.proofs, unsure.outcome.gap) == (0, None)
    assert "priority 700" in unsure.outcome.detail and attestation_error(prog, unsure) is None


def test_the_result_of_an_okr_is_the_end_of_its_last_day() -> None:
    """The OKR ends with a milestone on the morning of the 8th; other last work may use that day too."""
    prog = program([task("a", 3), morning("s"), task("other", 2)], [dep("a", "s")])
    result = _proven(prog)
    assert _dates(result) == {"a": (5, 7), "s": (8, 8), "other": (5, 6)}
    assert scenarios._reached(prog, result, {"p1"}) == {"s": 3, "other": 4}


# ---------- what is said about a plan ----------


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"proofs": 0}, "contradicts its number of proofs"),
        ({"gap": 0.2}, "contradicts its gap to the proven bound"),
        ({"claim": Claim.FEASIBLE}, "contradicts its gap to the proven bound"),
        ({"claim": Claim.FEASIBLE, "gap": 0.2}, "contradicts its number of proofs"),
    ],
)
def test_the_gate_reads_the_verdict_with_its_proof(change: dict[str, Any], said: str) -> None:
    prog = program([task("a", 3)])
    result = _proven(prog)
    assert attestation_error(prog, result) is None
    result.outcome = result.outcome.model_copy(update=change)
    result.evidence["plan_hash"] = plan_hash(result)
    assert said in (attestation_error(prog, result) or "")


@pytest.mark.parametrize(
    ("outcome", "variant", "says"),
    [
        (
            {"claim": Claim.OPTIMAL, "proofs": 2, "gap": 0.0},
            False,
            "доказано двумя независимыми расчётами: по",
        ),
        ({"claim": Claim.OPTIMAL, "proofs": 1, "gap": 0.0}, False, "доказано одним из двух независимых"),
        ({"claim": Claim.OPTIMAL, "proofs": 2, "gap": 0.0}, True, "в условиях этого варианта доказано"),
        ({"claim": Claim.FEASIBLE, "gap": 0.08041}, False, "не больше чем на 8,1 % по цели расчёта"),
        ({"claim": Claim.FEASIBLE, "gap": None}, False, "расчёт не оценил"),
        ({"claim": Claim.HEURISTIC_FEASIBLE}, False, "план построен быстрым методом"),
        (
            {"claim": Claim.OPTIMAL, "proofs": 1, "gap": 0.0, "detail": REFUTED_PROOF},
            False,
            "его вывод не учтён",
        ),
        (
            {"claim": Claim.INFEASIBLE, "ok": False, "proofs": 2},
            False,
            "плана, который выполняет все требования, нет",
        ),
        (
            {"claim": Claim.INFEASIBLE, "ok": False, "proofs": 1},
            True,
            "в условиях этого варианта доказано одним",
        ),
    ],
)
def test_the_verdict_in_words(outcome: dict[str, Any], variant: bool, says: str) -> None:
    fields: dict[str, Any] = {"ok": True, "solver_status": "optimal", "solver_config": "CPSAT-30"}
    fields.update(kernel_verified=True, domain_hard_violations=0)
    said = verdict(Outcome(**{**fields, **outcome}), program([task("a", 1)]), variant=variant)
    assert says in said


def test_a_plan_the_publish_gate_refuses_is_not_called_proven() -> None:
    result = _proven(program([task("a", 1)]))
    said = verdict(result.outcome, program([task("a", 1)]), published=False)
    assert said == "план не прошёл проверку перед публикацией и не принят"


def test_a_risk_run_that_cannot_repeat_the_plan_says_so() -> None:
    """Its scheme never moves what it has placed: a changeover can find its people busy already."""
    prog = random_program(1_200_176, events=True)
    result = _proven(prog)
    risk = simulate(prog, result, runs=1, low_factor=1.0, high_factor=1.0, rank_drivers=False)
    assert any("ставит не на даты плана работ: 2 (t1, t6)" in text for text in risk.warnings)
