"""A stand keeps a changeover interval between states. The interval is not added to the task."""

from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from synaps_programplan.checker import check_plan
from synaps_programplan.compiler import compile_program
from synaps_programplan.explanations import explain, fact_errors
from synaps_programplan.model import (
    Changeover,
    ExecutionMode,
    OKRProgram,
    Product,
    ProductConfiguration,
    StandState,
    Task,
    TaskKind,
)
from synaps_programplan.montecarlo import _model, _schedule
from synaps_programplan.planner import SolveConfig, plan
from synaps_programplan.result import CauseKind, Claim
from tests.conftest import dep, program, stand, task, uses

START = date(2026, 10, 5)


def _states() -> list[StandState]:
    return [
        StandState(id="alpha", resource_id="st", code="ALPHA"),
        StandState(id="beta", resource_id="st", code="BETA"),
    ]


def _matrix() -> list[Changeover]:
    return [
        Changeover(resource_id="st", from_state_id="alpha", to_state_id="beta", duration_wd=4),
        Changeover(resource_id="st", from_state_id="beta", to_state_id="alpha", duration_wd=4),
    ]


def _job(task_id: str, state_id: str):
    return task(
        task_id,
        2,
        demands=uses("st"),
        stand_state_id=state_id,
        planned_start=START,
        planned_finish=date(2026, 10, 6),
    )


def _bench():
    jobs = [_job("a", "alpha"), _job("c", "alpha"), _job("b", "beta")]
    return program(jobs, resources=[stand()], stand_states=_states(), changeovers=_matrix())


def test_the_stand_groups_one_state_and_keeps_the_changeover_gap() -> None:
    prog = _bench()
    result = plan(prog, SolveConfig(time_limit_s=10))
    assert result.outcome.claim is Claim.OPTIMAL
    assert check_plan(prog, result.tasks) == []
    ordered = sorted(result.tasks, key=lambda row: row.start_index)
    states = [prog.task(row.task_id).stand_state_id for row in ordered]
    assert states in (["alpha", "alpha", "beta"], ["beta", "alpha", "alpha"])
    for previous, nxt in zip(ordered, ordered[1:], strict=False):
        same = prog.task(previous.task_id).stand_state_id == prog.task(nxt.task_id).stand_state_id
        assert nxt.start_index - previous.end_index == (0 if same else 4)
    result.explanations = explain(prog, result)
    assert fact_errors(prog, result) == []
    told = [
        item for item in result.explanations if item.fact and item.fact.kind is CauseKind.SETUP_TRANSITION
    ]
    assert told
    assert "переналадка" in told[0].text


def test_a_missing_changeover_and_an_overlap_are_rejected() -> None:
    prog = _bench()
    result = plan(prog, SolveConfig(time_limit_s=10))
    ordered = sorted(result.tasks, key=lambda row: row.start_index)
    previous, nxt = next(
        (left, right)
        for left, right in zip(ordered, ordered[1:], strict=False)
        if prog.task(left.task_id).stand_state_id != prog.task(right.task_id).stand_state_id
    )
    compiled = compile_program(prog)
    start = compiled.axis.start_date(previous.end_index)
    finish = compiled.axis.finish_date(previous.end_index, previous.end_index + nxt.duration_wd)
    forged = [
        row.model_copy(update={"start": start, "finish": finish}) if row.task_id == nxt.task_id else row
        for row in result.tasks
    ]
    codes = {item.code for item in check_plan(prog, forged)}
    assert "CHANGEOVER_SHORT" in codes
    assert "CHANGEOVER_OVERLAP" in codes


def _same_state_bench(**extra):
    """Two jobs in one state on a stand that is armed again, 3 working days, before the next job."""
    approved = {"planned_start": START, "planned_finish": date(2026, 10, 9)}
    jobs = [
        task(name, 5, demands=uses("st"), stand_state_id="alpha", **approved, **extra) for name in ("a", "b")
    ]
    cells = [Changeover(resource_id="st", from_state_id="alpha", to_state_id="alpha", duration_wd=3)]
    return program(jobs, resources=[stand()], stand_states=_states(), changeovers=[*cells, *_matrix()])


def test_a_cell_from_a_state_to_itself_holds_everywhere() -> None:
    prog = _same_state_bench()
    result = plan(prog, SolveConfig(time_limit_s=10))
    assert result.outcome.claim is Claim.OPTIMAL
    first, second = sorted(result.tasks, key=lambda row: row.start_index)
    assert (first.end_index, second.start_index, second.end_index) == (5, 8, 13)
    # The check refuses the same two jobs back to back, as the solver does.
    early = second.model_copy(update={"start": date(2026, 10, 12), "finish": date(2026, 10, 16)})
    assert "CHANGEOVER_SHORT" in {item.code for item in check_plan(prog, [first, early])}
    assert plan(_same_state_bench(deadline=date(2026, 10, 20))).outcome.claim is Claim.INFEASIBLE
    # So does the risk scheme, and the reason of the later job names the changeover.
    model, _ = _model(prog, result)
    assert _schedule(model, model.base) == {first.task_id: 0, second.task_id: 8}
    told = {item.task_id: item for item in explain(prog, result)}[second.task_id]
    assert told.fact is not None and told.fact.kind is CauseKind.SETUP_TRANSITION


def test_a_task_of_zero_duration_takes_no_stand() -> None:
    """It names a state of the stand but occupies no working day, so nobody waits for a changeover."""
    event = Task(
        id="z",
        project_id="p1",
        name="z",
        duration_wd=0,
        kind=TaskKind.WORK,
        demands=uses("st"),
        stand_state_id="beta",
    )
    jobs = [_job("a", "alpha"), event, _job("c", "alpha")]
    links = [dep("a", "z"), dep("z", "c")]
    prog = program(jobs, links, resources=[stand()], stand_states=_states(), changeovers=_matrix())
    result = plan(prog, SolveConfig(time_limit_s=10))
    assert result.outcome.claim is Claim.OPTIMAL, result.outcome.detail
    spans = {row.task_id: (row.start_index, row.end_index) for row in result.tasks}
    assert spans == {"a": (0, 2), "z": (2, 2), "c": (2, 4)}


def test_an_incompatible_configuration_is_refused() -> None:
    product = Product(id="eng", project_id="p1", code="E", name="E")
    configs = [
        ProductConfiguration(id="cfg-a", product_id="eng", code="A", name="A"),
        ProductConfiguration(id="cfg-b", product_id="eng", code="B", name="B"),
    ]
    hot = StandState(id="hot", resource_id="st", code="HOT", configuration_id="cfg-a")
    with pytest.raises(ValidationError, match="incompatible"):
        program(
            [task("a", 2, demands=uses("st"), stand_state_id="hot", configuration_id="cfg-b")],
            resources=[stand()],
            products=[product],
            configurations=configs,
            stand_states=[hot],
            changeovers=[Changeover(resource_id="st", from_state_id="hot", to_state_id="hot", duration_wd=1)],
        )


def test_a_mode_on_another_task_does_not_block_the_stand() -> None:
    other = task(
        "m",
        2,
        modes=[
            ExecutionMode(code="fast", duration_wd=2),
            ExecutionMode(code="slow", duration_wd=5),
        ],
    )
    jobs = [_job("a", "alpha"), _job("c", "alpha"), _job("b", "beta"), other]
    prog = program(jobs, resources=[stand()], stand_states=_states(), changeovers=_matrix())
    result = plan(prog, SolveConfig(time_limit_s=10))
    assert result.outcome.ok
    chosen = next(row for row in result.tasks if row.task_id == "m")
    assert chosen.mode_code == "fast"


def test_modes_and_changeover_on_one_task_are_refused() -> None:
    with pytest.raises(ValidationError, match="modes"):
        program(
            [
                task(
                    "a",
                    2,
                    modes=[ExecutionMode(code="fast", duration_wd=2, demands=uses("st"))],
                )
            ],
            resources=[stand()],
            stand_states=_states(),
            changeovers=_matrix(),
        )


def test_a_program_without_changeover_omits_the_new_fields() -> None:
    dumped = program([task("a", 2)]).model_dump(mode="json")
    assert "stand_states" not in dumped
    assert "changeovers" not in dumped
    assert "stand_state_id" not in dumped["tasks"][0]


@pytest.mark.parametrize("hall_has_changeovers", [False, True])
def test_work_on_two_stands_names_the_state_of_the_only_one_with_changeovers(
    hall_has_changeovers: bool,
) -> None:
    """One task has one state: the changeovers of a second stand would be passed over in silence."""
    both = task("a", 2, demands=[*uses("st"), *uses("hall")], stand_state_id="alpha")
    states, matrix = _states(), _matrix()
    if hall_has_changeovers:
        states += [StandState(id=key, resource_id="hall", code=key) for key in ("dry", "wet")]
        matrix.append(Changeover(resource_id="hall", from_state_id="dry", to_state_id="wet", duration_wd=1))

    def made() -> OKRProgram:
        return program([both], resources=[stand(), stand("hall")], stand_states=states, changeovers=matrix)

    if hall_has_changeovers:
        with pytest.raises(ValidationError, match="also uses hall, which has changeovers of its own"):
            made()
    else:
        assert plan(made(), SolveConfig(time_limit_s=2)).outcome.claim is Claim.OPTIMAL
