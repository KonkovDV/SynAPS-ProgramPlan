"""The planned date and the priority of an OKR apply to the work it ends with (``model.okr_ends``)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from synaps_programplan.checker import check_plan
from synaps_programplan.kpi import lateness_targets
from synaps_programplan.model import (
    Dependency,
    DependencyType,
    ExecutionMode,
    OKRProgram,
    Project,
    Task,
    TaskStatus,
    okr_ends,
    planned_dates,
)
from synaps_programplan.planner import SolveConfig, plan
from synaps_programplan.report import report_data
from synaps_programplan.scenarios import run_scenarios
from tests.conftest import START, dep, program, stand, task, uses

QUICK = SolveConfig(time_limit_s=6)
DUE = date(2026, 10, 16)


def _okrs(prog: OKRProgram, **fields: dict[str, object]) -> OKRProgram:
    """``prog`` with fields of its OKRs set: ``p1={"due_date": ...}``."""
    projects = [Project.model_validate({**p.model_dump(), **fields.get(p.id, {})}) for p in prog.projects]
    return prog.model_copy(update={"projects": projects})


def _modes(*days: int) -> list[ExecutionMode]:
    return [ExecutionMode(code=f"m{index}", duration_wd=value) for index, value in enumerate(days)]


@pytest.mark.parametrize(
    ("src", "dst", "link", "inside"),
    [
        # The next work starts after this one ends, so it ends no earlier.
        (task("a", 3), task("b", 2), dep("a", "b"), True),
        (task("a", 3), task("b", 0), dep("a", "b"), True),
        # An overlap longer than the next work lets it end first.
        (task("a", 3), task("b", 2), dep("a", "b", lag=-2), True),
        (task("a", 3), task("b", 2), dep("a", "b", lag=-3), False),
        (task("a", 3), task("b", 2), dep("a", "b", "FF"), True),
        (task("a", 3), task("b", 2), dep("a", "b", "FF", lag=-1), False),
        # Start to start: only a next work at least as long ends no earlier.
        (task("a", 3), task("b", 3), dep("a", "b", "SS"), True),
        (task("a", 3), task("b", 2), dep("a", "b", "SS"), False),
        (task("a", 3), task("b", 2), dep("a", "b", "SS", lag=1), True),
        (task("a", 3), task("b", 2), dep("a", "b", "SF", lag=3), True),
        (task("a", 3), task("b", 2), dep("a", "b", "SF", lag=2), False),
        # With execution modes: the longest way to do this work against the shortest way to do the next.
        (task("a", 2, modes=_modes(2, 5)), task("b", 3), dep("a", "b", "SS"), False),
        (task("a", 2, modes=_modes(2, 5)), task("b", 5, modes=_modes(5, 9)), dep("a", "b", "SS"), True),
        # Another OKR's work and a soft link leave this OKR ending here.
        (task("a", 3), task("b", 2, project="p2"), dep("a", "b"), False),
        (task("a", 3), task("b", 2), dep("a", "b", hard=False), False),
    ],
)
def test_a_link_puts_work_inside_its_okr_only_when_it_guarantees_a_later_end(
    src: Task, dst: Task, link: Dependency, inside: bool
) -> None:
    ends = okr_ends(program([src, dst], [link]))
    assert ends == ({"b"} if inside else {"a", "b"})


def test_links_that_no_longer_bind_do_not_hide_the_end_of_an_okr() -> None:
    week = timedelta(days=7)
    started = {"status": TaskStatus.IN_PROGRESS, "actual_start": START - week}
    done = {"status": TaskStatus.DONE, "actual_start": START - 2 * week, "actual_finish": START - week}
    # Finished work and the start of started work are history.
    assert okr_ends(program([task("a", 20), task("b", 5, **done)], [dep("a", "b")])) == {"a"}
    assert okr_ends(program([task("a", 20), task("b", 5, **started)], [dep("a", "b")])) == {"a", "b"}
    # The end of started work is still ahead, so a link into it holds.
    assert okr_ends(program([task("a", 1), task("b", 5, **started)], [dep("a", "b", "FF")])) == {"b"}
    # From the start of started work a link counts from the actual start, not from the work left.
    assert okr_ends(program([task("a", 5, **started), task("b", 9)], [dep("a", "b", "SS")])) == {"a", "b"}
    # A finished OKR ends with the work it finished last.
    later = {**done, "actual_finish": START - timedelta(days=3)}
    assert okr_ends(program([task("a", 5, **later), task("b", 5, **done)], [dep("a", "b")])) == {"a"}


@pytest.mark.parametrize("kind", list(DependencyType))
@pytest.mark.parametrize("lag", [-4, -1, 0, 2, 5])
def test_the_finish_of_an_okr_is_the_finish_of_one_of_its_ends(kind: DependencyType, lag: int) -> None:
    tasks = [task("a", 5), task("b", 2), task("c", 3), task("d", 0), task("e", 1, project="p2")]
    links = [dep("a", "b", kind.value, lag), dep("b", "c", kind.value, lag), dep("c", "d"), dep("a", "e")]
    prog = program(tasks, links)
    result = plan(prog, QUICK)
    assert result.outcome.ok, result.outcome.detail
    ends = okr_ends(prog)
    for okr in ("p1", "p2"):
        rows = [row for row in result.tasks if row.project_id == okr]
        assert max(row.finish for row in rows) == max(row.finish for row in rows if row.task_id in ends)


def test_the_planned_date_of_an_okr_whose_last_work_feeds_another_one_is_not_lost() -> None:
    prog = _okrs(program([task("a", 20), task("c", 5, project="p2")], [dep("a", "c")]), p1={"due_date": DUE})
    result = plan(prog, QUICK)
    assert result.kpi is not None
    assert result.kpi.project_finish["p1"] == date(2026, 10, 30)
    assert result.kpi.late_count == 1 and result.kpi.tardiness_wd == 10
    late = [item for item in result.violations if item.code == "DUE_MISSED"]
    assert [item.details["late_wd"] for item in late] == [10]
    assert lateness_targets(prog)["a"] == (DUE, False)


def test_a_finished_okr_keeps_its_lateness_in_the_figures() -> None:
    done = {
        "status": TaskStatus.DONE,
        "actual_start": START - timedelta(days=14),
        "actual_finish": START - timedelta(days=3),
    }
    prog = _okrs(
        program([task("a", 5, **done), task("b", 5, project="p2")]),
        p1={"due_date": START - timedelta(days=10)},
    )
    result = plan(prog, QUICK)
    assert result.kpi is not None and result.kpi.late_count == 1
    assert result.kpi.tardiness_wd == 5


@pytest.mark.parametrize("feeds", [False, True])
def test_the_solver_weighs_the_date_of_an_okr_that_feeds_another(feeds: bool) -> None:
    prog = program(
        [
            task("a", 5, demands=uses("st")),
            task("x", 5, project="p3", demands=uses("st"), due_date=date(2026, 10, 15)),
            task("c", 1, project="p2"),
            task("z", 40, project="p4"),
        ],
        [dep("a", "c")] if feeds else [],
        [stand()],
    )
    prog = _okrs(prog, p1={"due_date": date(2026, 10, 9)})
    result = plan(prog, SolveConfig(time_limit_s=6, objective="due"))
    assert result.kpi is not None
    assert result.kpi.project_finish["p1"] == date(2026, 10, 9)
    assert result.kpi.tardiness_wd == 1


@pytest.mark.parametrize("feeds", [False, True])
def test_the_priority_variant_puts_an_okr_first_also_when_it_feeds_another(feeds: bool) -> None:
    prog = program(
        [
            task("a", 5, demands=uses("st")),
            task("x", 5, project="p3", demands=uses("st")),
            task("y", 30, project="p3"),
            task("c", 1, project="p2"),
        ],
        [dep("x", "y"), *([dep("a", "c")] if feeds else [])],
        [stand()],
    )
    prog = _okrs(prog, p1={"priority": 900}, p2={"priority": 100}, p3={"priority": 100})
    first = run_scenarios(prog, SolveConfig(time_limit_s=5)).by_id("P")
    assert first.kpi is not None
    assert first.kpi.project_finish["p1"] == date(2026, 10, 9)


@pytest.mark.parametrize(("own", "held"), [(date(2026, 10, 22), DUE), (date(2026, 10, 9), date(2026, 10, 9))])
def test_the_last_work_is_held_to_the_earlier_of_its_own_date_and_that_of_the_okr(
    own: date, held: date
) -> None:
    """A later date on the last work does not move the date the OKR is promised for."""
    prog = _okrs(program([task("a", 15, due_date=own), task("b", 3)]), p1={"due_date": DUE})
    assert planned_dates(prog) == {"a": held, "b": DUE}
    result = plan(prog, QUICK)
    late = {item.task_ids[0]: item.details["late_wd"] for item in result.violations}
    wd = {DUE: 5, date(2026, 10, 9): 10}[held]
    assert late == {"a": wd} and result.kpi is not None and result.kpi.tardiness_wd == wd
    assert result.outcome.gap == 0.0
    # The page keeps the two kinds of date apart: the work's own, and that of the OKR for its last work.
    data = report_data(prog, [result])
    (okr,) = data["projects"]
    kept = {row["id"]: row["due"] for row in data["scenarios"][0]["tasks"]}
    assert okr["due"] == DUE.isoformat()
    if held == own:
        assert (kept, okr["ends"]) == ({"a": own.isoformat(), "b": None}, ["b"])
    else:
        assert (kept, okr["ends"]) == ({"a": None, "b": None}, ["a", "b"])


def test_an_okr_is_late_once_with_the_work_it_ends_with() -> None:
    """The check, the figures and the objective count one delay, however many works can be the last."""
    prog = _okrs(
        program(
            [task("a", 9), task("b", 2), task("c", 1, project="p2")],
            [dep("a", "b", "SS"), dep("b", "c")],
        ),
        p1={"due_date": START},
    )
    assert okr_ends(prog) == {"a", "b", "c"}
    result = plan(prog, SolveConfig(time_limit_s=6, objective="due"))
    late = [item for item in check_plan(prog, result.tasks) if item.code == "DUE_MISSED"]
    assert [(item.task_ids, item.details["late_wd"]) for item in late] == [(["a"], 8)]
    assert result.kpi is not None
    assert (result.kpi.late_count, result.kpi.tardiness_wd) == (1, 8)
    assert result.outcome.gap == 0.0


def test_more_ends_do_not_make_an_okr_weigh_more() -> None:
    """Two OKRs without a date share a stand: the one that would hold the other up longer goes second.

    ``p1`` ends with either of four works beside the stand job, ``p2`` with one. Counting the
    finish of an OKR once per work it can end with put the four short works of ``p1`` in front.
    """
    prog = program(
        [
            task("a", 6, demands=uses("st")),
            *(task(f"a{index}", 1) for index in range(4)),
            task("b", 2, project="p2", demands=uses("st")),
        ],
        [dep("a", f"a{index}") for index in range(4)],
        [stand()],
    )
    result = plan(prog, QUICK)
    # The finishes of the two OKRs: 2 + 9 with "b" first, 7 + 8 with "a" first.
    assert result.outcome.claim.value == "OPTIMAL"
    assert result.task("b").start_index == 0 and result.task("a").start_index == 2
