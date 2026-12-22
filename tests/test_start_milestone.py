"""A milestone on the morning of its day, from the model to the exports.

The start of a stage is an event before the work of its day, so that work begins on the very date of
the milestone. A delivery is an event after it. Taken for the other kind, one costs the plan a day.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from openpyxl import load_workbook
from pydantic import ValidationError
from scripts.random_programs import random_program

from synaps_programplan import explanations
from synaps_programplan.checker import check_plan
from synaps_programplan.conflicts import ConflictKind, analyze
from synaps_programplan.dcma import CRITICAL_DELAY_WD, Verdict, assess
from synaps_programplan.disrupt import roll_forward
from synaps_programplan.edits import apply_moves, check_moves
from synaps_programplan.io.excel import read_excel, write_excel
from synaps_programplan.io.mspdi import read_mspdi
from synaps_programplan.io.plan_excel import write_plan_excel
from synaps_programplan.io.plan_mspdi import write_plan_mspdi
from synaps_programplan.merge import merge_projects
from synaps_programplan.model import (
    FreezePolicy,
    OKRProgram,
    Project,
    Task,
    TaskKind,
    TaskStatus,
)
from synaps_programplan.montecarlo import simulate
from synaps_programplan.planner import NothingToPlan, SolveConfig, plan
from synaps_programplan.publish import attestation_error
from synaps_programplan.report import report_data
from synaps_programplan.result import Claim, PlanResult, Severity
from synaps_programplan.scenarios import run_scenarios
from tests.conftest import START, dep, morning, program, stand, task, uses


def day(index: int) -> date:
    """The working day ``index`` of the plan, 0 is the status date, a Monday."""
    return START + timedelta(days=index + index // 5 * 2)


def solved(prog: OKRProgram) -> PlanResult:
    result = plan(prog, SolveConfig(time_limit_s=5))
    assert (result.outcome.claim, result.outcome.proofs) == (Claim.OPTIMAL, 2), result.outcome
    assert attestation_error(prog, result) is None
    return result


def hard(prog: OKRProgram, result: PlanResult, **changed: dict[str, date]) -> list[str]:
    """Codes of the hard violations of the plan with other dates for some of its tasks."""
    rows = [row.model_copy(update=changed.get(row.task_id, {})) for row in result.tasks]
    return [row.code for row in check_plan(prog, rows) if row.severity is Severity.HARD]


# ---------- the model ----------


@pytest.mark.parametrize(
    ("fields", "said"),
    [
        ({"duration_wd": 1}, "must have duration_wd = 0"),
        ({"demands": uses("st")}, "cannot demand resources"),
        ({"status": "IN_PROGRESS", "actual_start": START}, "never under way"),
        ({"status": "DONE", "actual_start": START, "actual_finish": day(1)}, "are one day"),
    ],
)
def test_it_is_an_event(fields: dict[str, Any], said: str) -> None:
    bare = {"id": "m", "project_id": "p1", "name": "m", "duration_wd": 0, "kind": "START_MILESTONE"}
    with pytest.raises(ValidationError, match=said):
        Task.model_validate(bare | fields)


# ---------- the plan ----------


@pytest.mark.parametrize(
    ("kind", "lag", "opens"),
    [("FS", 0, 3), ("FS", 2, 5), ("FS", -1, 2), ("SS", 2, 2), ("FF", 0, 3), ("FF", 1, 4), ("SF", 1, 1)],
)
def test_a_link_into_it_ends_at_its_morning(kind: str, lag: int, opens: int) -> None:
    prog = program([task("x", 3), morning("m")], [dep("x", "m", kind, lag)])
    result = solved(prog)
    row = result.task("m")
    assert (row.start, row.finish) == (day(opens), day(opens))
    before = {"start": day(opens - 1), "finish": day(opens - 1)}
    assert hard(prog, result, m=before) == [f"PRECEDENCE_{kind}_BROKEN"]


@pytest.mark.parametrize(
    ("kind", "lag", "first"),
    [("FS", 0, 4), ("FS", 1, 5), ("SS", 0, 4), ("SS", 2, 6), ("FF", 4, 5), ("SF", 3, 4)],
)
def test_a_link_out_of_it_counts_from_its_morning(kind: str, lag: int, first: int) -> None:
    prog = program([morning("m", earliest_start=day(4)), task("y", 3)], [dep("m", "y", kind, lag)])
    result = solved(prog)
    assert (result.task("m").start, result.task("y").start) == (day(4), day(first))
    before = {"start": day(first - 1), "finish": day(first + 1)}
    assert hard(prog, result, y=before) == [f"PRECEDENCE_{kind}_BROKEN"]


def test_work_begins_on_its_day_and_after_the_day_of_the_other_kind() -> None:
    def second_work(event: Task) -> date:
        chain = [dep("x", "m"), dep("m", "y")]
        return solved(program([task("x", 2), event, task("y", 2)], chain)).task("y").start

    # Between two works both are the same moment, so neither costs a day.
    assert second_work(morning("m")) == second_work(task("m", 0)) == day(2)
    # A date of its own puts them at different ends of that day.
    assert second_work(morning("m", earliest_start=day(4))) == day(4)
    assert second_work(task("m", 0, earliest_start=day(4))) == day(5)


def test_its_date_is_a_whole_day_of_the_plan() -> None:
    chain = [dep("x", "m")]
    due = [Project(id="p1", code="P1", name="p1", due_date=day(4))]
    prog = program([task("x", 5), morning("m", due_date=day(3))], chain)
    prog = prog.model_copy(update={"projects": due})
    result = solved(prog)
    assert result.kpi is not None and result.kpi.project_finish == {"p1": day(5)}
    (row,) = result.kpi.milestones
    assert (row.date, row.lateness_wd) == (day(5), 2)
    # The day of the deadline itself is in time, the day after it is not.
    held = [task("x", 5), morning("m", deadline=day(5))]
    assert hard(prog, solved(program(held, chain))) == []
    late = program([task("x", 5), morning("m", deadline=day(4))], chain)
    refused = plan(late, SolveConfig(time_limit_s=5))
    assert (refused.outcome.claim, refused.outcome.proofs) == (Claim.INFEASIBLE, 2)
    assert hard(late, result) == ["DEADLINE_MISSED"]


def test_it_may_stand_on_the_first_and_on_the_last_day_of_the_plan() -> None:
    last = date(2027, 12, 31)  # a Friday, the end of the horizon
    result = solved(program([morning("a"), morning("z", earliest_start=last)]))
    assert (result.task("a").start, result.task("z").start) == (START, last)


@pytest.mark.parametrize("held", [{"pinned": True}, {"shift_limit_wd": 0}, {}])
def test_approved_dates_hold_its_morning(held: dict[str, Any]) -> None:
    # 17 October is a Saturday: the event of that date opens the Monday after it.
    approved = {"planned_start": date(2026, 10, 17), "planned_finish": date(2026, 10, 17)}
    freeze = {} if held else {"freeze": FreezePolicy(freeze_until=date(2026, 10, 18))}
    tasks = [task("x", 1), morning("m", **approved, **held), task("y", 1)]
    result = solved(program(tasks, [dep("x", "m"), dep("m", "y")], **freeze))
    assert [result.task(key).start for key in "xmy"] == [START, date(2026, 10, 19), date(2026, 10, 19)]
    assert result.task("m").shift_wd == 0


def test_a_lag_counts_from_the_morning_of_a_finished_one() -> None:
    fact = {"status": TaskStatus.DONE, "actual_start": date(2026, 10, 1), "actual_finish": date(2026, 10, 1)}

    def after(event: Task) -> date:
        return solved(program([event, task("y", 1)], [dep("m", "y", lag=3)])).task("y").start

    assert after(morning("m", **fact)) == date(2026, 10, 6)  # 1, 2 and 5 October lie between
    assert after(task("m", 0, **fact)) == date(2026, 10, 7)


def test_an_okr_that_ends_with_it_keeps_its_place_among_the_priorities() -> None:
    tasks = [
        task("a", 3, "p1", demands=uses("st")),
        morning("end", "p1", due_date=day(1)),
        task("b", 4, "p2", demands=uses("st"), due_date=day(1)),
    ]
    prog = program(tasks, [dep("a", "end")], resources=[stand()])
    ranked = [row.model_copy(update={"priority": 9 if row.id == "p1" else 1}) for row in prog.projects]
    prog = prog.model_copy(update={"projects": ranked})
    result = run_scenarios(prog, SolveConfig(time_limit_s=5)).by_id("P")
    assert result is not None and result.outcome.ok
    assert result.task("end").start == day(3) and result.task("b").start == day(3)


# ---------- the check ----------


def test_the_check_reads_its_dates_as_one_working_day() -> None:
    prog = program([morning("m")])
    result = solved(prog)
    saturday = date(2026, 10, 10)
    assert hard(prog, result, m={"finish": day(1)}) == ["DURATION_MISMATCH"]
    assert "CALENDAR_BROKEN" in hard(prog, result, m={"start": saturday, "finish": saturday})


def test_an_edit_moves_its_morning() -> None:
    prog = program([task("x", 2), morning("m"), task("y", 2)], [dep("x", "m"), dep("m", "y")])
    result = solved(prog)
    moved = {row.task_id: row for row in apply_moves(prog, result, {"m": day(4)})}["m"]
    assert (moved.start, moved.finish, moved.start_index, moved.end_index) == (day(4), day(4), 4, 4)
    later = check_moves(prog, result, {"m": day(4)})
    assert [row["code"] for row in later["violations"]] == ["PRECEDENCE_FS_BROKEN"]
    assert check_moves(prog, result, {"m": day(4), "y": day(4)})["ok"]


# ---------- the source plan ----------


def _source(event: Task, *, on: date) -> OKRProgram:
    dates = {"m": (on, on), "x": (day(0), day(2)), "y": (day(3), day(4))}
    tasks = [task("x", 3), event, task("y", 2)]
    for index, row in enumerate(tasks):
        start, finish = dates[row.id]
        tasks[index] = row.model_copy(update={"planned_start": start, "planned_finish": finish})
    return program(tasks, [dep("x", "m"), dep("m", "y")])


def _broken(prog: OKRProgram) -> list[tuple[str, ...]]:
    return [tuple(row.tasks) for row in analyze(prog).conflicts if row.kind is ConflictKind.LINK_BROKEN]


def test_the_source_plan_keeps_a_link_to_the_morning_of_its_day() -> None:
    assert _broken(_source(morning("m"), on=day(3))) == []
    assert _broken(_source(morning("m"), on=day(2))) == [("x", "m")]
    assert _broken(_source(morning("m"), on=day(4))) == [("m", "y")]
    # At the end of its day the milestone would leave no time for the work of that day.
    assert _broken(_source(task("m", 0), on=day(3))) == [("m", "y")]


@pytest.mark.parametrize("first", [task, morning])
@pytest.mark.parametrize("last", [task, morning])
def test_the_float_of_a_plan_between_two_events_does_not_depend_on_their_kind(first: Any, last: Any) -> None:
    def event(make: Any, task_id: str) -> Task:
        return make(task_id, 0) if make is task else make(task_id)

    works = [task(key, 10, demands=uses("st")) for key in ("a", "b")]
    links = [dep("s", "a"), dep("a", "b"), dep("b", "f")]
    prog = program([event(first, "s"), *works, event(last, "f")], links, resources=[stand()])
    found = assess(prog).program
    assert {number: found.check(number).verdict for number in (6, 7, 12)} == dict.fromkeys(
        (6, 7, 12), Verdict.PASS
    )
    assert f"сдвинула окончание на {CRITICAL_DELAY_WD} р.д." in found.check(12).value


# ---------- what goes out and comes back ----------


def test_exports_tell_the_two_kinds_apart(tmp_path: Path) -> None:
    tasks = [task("x", 2), morning("m"), task("y", 3), task("end", 0)]
    prog = program(tasks, [dep("x", "m"), dep("m", "y"), dep("y", "end")])
    result = solved(prog)
    shown = report_data(prog, [result])["scenarios"][0]["tasks"]
    assert [(row["id"], row["milestone"], row.get("opens")) for row in shown] == [
        *(("x", False, None), ("m", True, True), ("y", False, None), ("end", True, None))
    ]
    book, xml = tmp_path / "plan.xlsx", tmp_path / "plan.xml"
    write_plan_excel(prog, result, book)
    sheet = list(load_workbook(book)["План"].iter_rows(values_only=True))
    head = next(index for index, row in enumerate(sheet) if "Веха" in row)
    column = sheet[head].index("Веха")
    assert [row[column] for row in sheet[head + 1 : head + 5]] == [None, "на начало дня", None, "да"]
    write_plan_mspdi(prog, result, xml)
    again, _ = merge_projects([read_mspdi(xml, code="p1")], program_id="p", name="п")
    kinds = {row.name: (row.kind, row.planned_start) for row in again.tasks if row.is_milestone}
    assert kinds == {"m": (TaskKind.START_MILESTONE, day(2)), "end": (TaskKind.MILESTONE, day(4))}
    assert _broken(again) == []


def test_the_book_of_a_program_keeps_the_kind(tmp_path: Path) -> None:
    path = tmp_path / "program.xlsx"
    write_excel(program([morning("m"), task("end", 0)]), path)
    assert [row.kind for row in read_excel(path).tasks] == [TaskKind.START_MILESTONE, TaskKind.MILESTONE]


# ---------- everything at once ----------


def test_reasons_and_risk_runs_agree_with_the_plan_on_random_programs() -> None:
    """Half of the milestones of these programmes open their day, some are finished."""
    seen = 0
    for seed in range(991000, 991040):
        try:
            prog = random_program(seed, events=True)
            result = plan(prog, SolveConfig(time_limit_s=2))
        except (ValidationError, NothingToPlan):
            continue
        if not result.outcome.ok:
            continue
        assert attestation_error(prog, result) is None, seed
        result.explanations = explanations.explain(prog, result)
        assert explanations.explanation_gaps(prog, result) == [], seed
        assert explanations.fact_errors(prog, result) == [], seed
        calm = simulate(prog, result, runs=1, seed=1, low_factor=1, high_factor=1)
        assert {row.task_id: row.p50 for row in calm.milestone_risk} == {
            row.task_id: result.task(row.task_id).finish for row in calm.milestone_risk
        }, seed
        seen += any(row.opens_day and row.status is TaskStatus.PLANNED for row in prog.tasks)
    assert seen > 10


def test_links_between_two_events_count_from_the_moment_of_each() -> None:
    """The end of one day and the morning of the next are one moment."""
    evening = partial(task, duration=0)
    for first, second, between in ((evening, morning, 1), (morning, evening, 0), (morning, morning, 1)):
        lag = 1 if first is second else 0
        tasks = [first("a", earliest_start=day(3)), second("b")]
        result = solved(program(tasks, [dep("a", "b", lag=lag)]))
        assert result.task("b").start == day(3 + between), (first, second)


@pytest.mark.parametrize(("kind", "lag", "on"), [("SS", 0, 2), ("SS", 2, 4), ("SF", 0, 2), ("FS", 0, 4)])
def test_a_milestone_is_not_dated_before_the_date_it_follows_from(kind: str, lag: int, on: int) -> None:
    """The morning a work starts and the evening before are one boundary, but not one date."""
    tasks = [task("x", 3, earliest_start=day(2)), task("m", 0)]
    prog = program(tasks, [dep("x", "m", kind, lag, max_lag_wd=lag)])
    result = solved(prog)
    assert (result.task("x").start, result.task("m").start) == (day(2), day(on))
    before = {"start": day(on - 1), "finish": day(on - 1)}
    after = {"start": day(on + 1), "finish": day(on + 1)}
    assert hard(prog, result, m=before) == [f"PRECEDENCE_{kind}_BROKEN"]
    assert hard(prog, result, m=after) == ["MAX_LAG_BROKEN"]


def test_the_start_of_begun_and_finished_work_counts_the_same_way() -> None:
    begun = {"status": TaskStatus.IN_PROGRESS, "actual_start": day(-3)}
    ended = {"status": TaskStatus.DONE, "actual_start": day(-3), "actual_finish": day(-2)}
    for fact in (begun, ended):
        prog = program([task("x", 4, **fact), task("m", 0)], [dep("x", "m", "SS", 5)])
        assert solved(prog).task("m").start == day(2), fact["status"]


def test_a_source_plan_may_date_a_milestone_by_the_evening_before() -> None:
    """To a scheduling tool the two are one moment: no conflict, and the plan gives the later date."""
    dates = {"planned_start": day(2), "planned_finish": day(4)}
    for on, broken in ((0, True), (1, False), (2, False), (3, True)):
        shown = {"planned_start": day(on), "planned_finish": day(on)}
        tasks = [task("x", 3, **dates, earliest_start=day(2)), task("m", 0, **shown)]
        prog = program(tasks, [dep("x", "m", "SS", max_lag_wd=0)])
        assert bool(_broken(prog)) is broken, on
        assert solved(prog).task("m").start == day(2)


def test_it_is_ahead_on_its_own_day_and_past_on_the_next() -> None:
    """The status date is a morning too: what this morning brings is still to come."""
    hours = {"planned_start": day(0), "planned_finish": day(1), "ends_at": datetime(2026, 10, 6, 11)}
    tasks = [task("x", 2, **hours), morning("m"), task("y", 3), task("end", 0)]
    prog = program(tasks, [dep("x", "m"), dep("m", "y"), dep("y", "end")])
    result = solved(prog)
    for index, status, left in ((2, TaskStatus.PLANNED, None), (3, TaskStatus.DONE, 2)):
        later = roll_forward(prog, result, day(index))
        rows = {row.id: row for row in later.tasks}
        assert (rows["m"].status, rows["y"].remaining_wd) == (status, left)
        assert (rows["x"].status, rows["x"].ends_at) == (TaskStatus.DONE, None)
        assert _broken(later) == []
        again = solved(later)
        assert {row.task_id: row.finish for row in again.tasks} == {
            row.task_id: row.finish for row in result.tasks
        }
