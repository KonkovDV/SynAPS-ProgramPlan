"""What becomes of the dates, the calendars and the assignments of a Primavera plan."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path

import pytest

from synaps_programplan.conflicts import analyze
from synaps_programplan.io.calendars import Units, dates
from synaps_programplan.io.imported import DateRule, ImportedProject, ImportReport
from synaps_programplan.io.mpp import read_mpp
from synaps_programplan.io.xer import read_xer
from synaps_programplan.merge import merge_projects
from synaps_programplan.model import TaskKind, TaskStatus
from synaps_programplan.planner import SolveConfig
from synaps_programplan.planner import plan as solve
from tests.xer_file import (
    DAY,
    A,
    B,
    assignment,
    calendar,
    days,
    link,
    plan,
    rate,
    resource,
    task,
)

Read = Callable[..., tuple[ImportedProject, ImportReport]]
STARTED = {"status_code": "TK_Active", "act_start_date": "2026-10-01 09:00", "remain_drtn_hr_cnt": 40}
SIX = calendar(2, "Полигон", days(6), day_hr_cnt=8)


@pytest.fixture
def read(tmp_path: Path) -> Read:
    def _read(text: str, **options: object) -> tuple[ImportedProject, ImportReport]:
        path, report = tmp_path / "okr.xer", ImportReport()
        path.write_text(text, encoding="cp1251", newline="")
        (project,), _ = read_xer(path, report=report, **options)  # type: ignore[arg-type]
        return project, report

    return _read


def _losses(report: ImportReport) -> list[tuple[str, str, str]]:
    # What the reader says of every Primavera file is left out.
    rows = [(loss.code, loss.action, loss.object_id) for loss in report.losses]
    return [row for row in rows if row[0] != "BASELINE_NOT_IN_FILE"]


# ---------- calendars ----------


def test_a_day_is_open_where_mpxj_says_so(tmp_path: Path) -> None:
    night = (("20:00", "00:00"), ("00:00", "04:00"))
    apart = {"2026-11-04": (), "2026-11-14": DAY, "2026-12-31": (), "2027-01-02": (("08:00", "12:00"),)}
    view = "\x7f\x7f  (0||VIEW(ShowTotal|N)())\x7f\x7f  (0||Exceptions"  # as Primavera lays the field out
    # Names in Latin letters: MPXJ takes the text of an XER file for Western European.
    files = [
        calendar(1, "standard", days(5, apart)),
        calendar(2, "site", days(6, {"2026-11-23": (), "2026-11-28": night}), base_clndr_id=1),
        calendar(3, "leave", days(5, {"2026-11-14": (), "2026-12-07": ()}), base_clndr_id=1),
        calendar(4, "with spaces", days(5, apart).replace("(0||Exceptions", view)),
        calendar(5, "without days"),
        calendar(6, "without days, 48 hours", week_hr_cnt=48),
        calendar(7, "round the clock", days(7).replace("s|09:00|f|13:00", "f|00:00|s|00:00")),
    ]
    people = [resource(uid, f"Р{uid}", clndr_id=uid) for uid in range(1, 8)]
    path = tmp_path / "calendars.xer"
    text = plan([task(1)], [], people, [assignment(1, uid) for uid in range(1, 8)], files)
    path.write_text(text, encoding="cp1251", newline="")
    read_mpp(path, code="okr")  # starts the Java machine

    from java.time import LocalDate
    from org.mpxj.reader import UniversalProjectReader

    theirs = {str(item.getName()): item for item in UniversalProjectReader().read(str(path)).getCalendars()}
    (project,), _ = read_xer(path)
    span = date(2026, 10, 1), date(2027, 2, 28)
    assert len(project.resource_calendars) == 7
    for own in project.resource_calendars.values():
        special, usual = own.days(*span), own.usual
        wrong = [
            day
            for day in dates(*span)
            if ((special[day].minutes if day in special else usual[day.weekday()]) > 0)
            != bool(theirs[own.name].isWorkingDate(LocalDate.of(day.year, day.month, day.day)))
        ]
        assert not wrong, (own.name, wrong[:5])


@pytest.mark.parametrize(
    "data", ["(0||CalendarData()(", "(0||CalendarData()((0||DaysOfWeek()((0||x()())))))", ")"]
)
def test_a_calendar_that_cannot_be_read_is_named(read: Read, data: str) -> None:
    project, report = read(plan([task(1)], calendars=[calendar(1, "Порченый", data)]))
    assert _losses(report) == [("CALENDAR_UNREAD", "skipped", "Порченый")]
    assert project.tasks[0].duration_wd == 5
    assert project.calendar is not None and project.calendar.said == "пн–пт, 40 ч"


def test_work_of_a_six_day_week_is_counted_in_days_of_five(read: Read) -> None:
    calendars = [calendar(1, "Стандартный", days(5)), SIX]
    project, report = read(plan([task(1, 96, clndr_id=2), task(2, 80)], calendars=calendars))
    # Twelve days of six a week are two weeks, as ten days of five.
    assert [item.duration_wd for item in project.tasks] == [10, 10]
    assert _losses(report) == [("CALENDAR_WEEK", "approximated", "okr")]


def test_dates_of_resource_dependent_work_follow_its_resource(read: Read) -> None:
    calendars = [calendar(1, "Стандартный", days(5)), SIX]
    text = plan(
        [task(1, 48, task_type="TT_Rsrc"), task(2, 48)],
        resources=[resource(1, "Бригада", clndr_id=2)],
        assignments=[assignment(1, 1), assignment(2, 1)],
        calendars=calendars,
    )
    project, _ = read(text)
    assert [item.duration_wd for item in project.tasks] == [5, 6]


@pytest.mark.parametrize(
    ("lags_by", "days_of_lag"),
    [("", 5), ("rcal_Predecessor", 5), ("rcal_Successor", 6), ("rcal_ProjDefault", 6), ("rcal_24Hour", 1)],
)
def test_a_lag_is_counted_by_the_calendar_the_project_names(
    read: Read, lags_by: str, days_of_lag: int
) -> None:
    calendars = [calendar(1, "Стандартный", days(5)), SIX]
    tasks = [task(1, 48, clndr_id=2), task(2)]
    project, report = read(plan(tasks, [link(1, 2, lag=48)], calendars=calendars, lags_by=lags_by))
    assert project.dependencies[0].lag_wd == days_of_lag
    assert ("ELAPSED_LAG" in {code for code, _, _ in _losses(report)}) is (lags_by == "rcal_24Hour")


# ---------- dates ----------


@pytest.mark.parametrize(
    ("named", "kind"),
    [
        *(("CS_MSO", "MSO"), ("CS_MANDSTART", "MSO"), ("CS_MSOB", "SNLT")),
        *(("CS_MEO", "MFO"), ("CS_MANDFIN", "MFO"), ("CS_MEOA", "FNET")),
    ],
)
def test_a_constraint_becomes_a_rule_of_the_same_kind(read: Read, named: str, kind: str) -> None:
    project, report = read(plan([task(1, cstr_type=named, cstr_date="2026-12-11 18:00")]))
    assert project.rules == [DateRule("okr.T1", kind, date(2026, 12, 11))]
    assert not _losses(report)


def test_two_constraints_of_one_task_hold_together(read: Read) -> None:
    both = {
        **{"cstr_type": "CS_MSOA", "cstr_date": "2026-11-16 09:00"},
        **{"cstr_type2": "CS_MEOB", "cstr_date2": "2026-12-30 18:00"},
    }
    project, report = read(plan([task(1, **both)]))
    assert project.tasks[0].earliest_start == date(2026, 11, 16)
    assert project.tasks[0].latest_finish == date(2026, 12, 30)
    assert not _losses(report)


def test_a_constraint_nobody_knows_is_named(read: Read) -> None:
    _, report = read(plan([task(1, cstr_type="CS_NEW", cstr_date="2026-12-11 18:00")]))
    assert _losses(report) == [("CONSTRAINT_UNKNOWN", "skipped", "okr.T1")]


def test_the_date_a_project_must_finish_by_is_its_deadline(read: Read) -> None:
    text = plan([task(1)], plan_end_date="2027-03-01 18:00")
    hard, _ = read(text)
    soft, _ = read(text, deadline_hard=False)
    assert (hard.deadline, hard.due_date) == (date(2027, 3, 1), None)
    assert (soft.deadline, soft.due_date) == (None, date(2027, 3, 1))
    program, _ = merge_projects([hard], program_id="p", name="п")
    assert program.projects[0].deadline == date(2027, 3, 1)


@pytest.mark.parametrize(("resume", "named"), [("2026-10-06 09:00", False), ("2026-12-01 09:00", True)])
def test_work_paused_after_the_status_date_is_named(read: Read, resume: str, named: bool) -> None:
    text = plan([task(1, 80, suspend_date="2026-10-02 18:00", resume_date=resume, **STARTED)])
    project, _ = read(text)
    program, report = merge_projects([project], program_id="p", name="п")
    assert program.tasks[0].remaining_wd == 5
    assert (("WORK_PAUSED", "approximated", "okr") in _losses(report)) is named


# ---------- resources ----------


def test_shifts_of_a_resource_are_not_added_up(read: Read) -> None:
    text = plan(
        [task(1)],
        resources=[resource(1, "Стенд", rsrc_type="RT_Equip")],
        assignments=[assignment(1, 1)],
        rates=[
            *(rate(1, "2026-01-01", 1, shift_period_id=1), rate(1, "2026-12-01", 0.5, shift_period_id=1)),
            *(rate(1, "2026-01-01", 1, shift_period_id=2), rate(1, "2027-01-01", 0, shift_period_id=2)),
        ],
    )
    project, _ = read(text)
    assert project.resources[0].capacity_units == 10
    # In December the second shift is still full; from January on only half of the first is left.
    assert project.fewer_units == {"xer.r1": [Units(date(2027, 1, 1), date.max, 5)]}


def test_equipment_taken_whole_is_counted_in_pieces(read: Read) -> None:
    def merged(share: float) -> tuple[int, int | None, list[int], list[int]]:
        text = plan(
            [task(1), task(2)],
            resources=[resource(1, "Стенд", rsrc_type="RT_Equip"), resource(2, "Иванов")],
            assignments=[assignment(1, 1, 2), assignment(2, 1, share), assignment(1, 2)],
            rates=[rate(1, "2026-01-01", 2), rate(1, "2027-01-01", 1)],
        )
        prog, _ = merge_projects([read(text)[0]], program_id="p", name="п")
        rows = {row.name: row for row in prog.resources}
        bench, needs = rows["Стенд"], [row for item in prog.tasks for row in item.demands]
        assert [row.units for row in needs if row.resource_id == rows["Иванов"].id] == [10]
        return (
            *(bench.capacity_units, bench.units_per_piece),
            [row.units for row in needs if row.resource_id == bench.id],
            [row.units_available for row in prog.capacity_exceptions if row.resource_id == bench.id],
        )

    assert merged(1) == (2, None, [2, 1], [1])
    assert merged(0.5) == (20, 10, [20, 5], [10])  # half of a stand is taken, so all stays in tenths


def test_a_resource_that_does_part_of_the_work_is_named(read: Read) -> None:
    text = plan(
        [task(1, 80), task(2, 80)],
        resources=[resource(1, "Иванов")],
        assignments=[assignment(1, 1, target_qty=16), assignment(2, 1, 0.5, target_qty=40)],
    )
    _, report = read(text)
    assert _losses(report) == [("ASSIGNMENT_SHORTER", "approximated", "Иванов")]
    assert "okr.T1 — 16 из 80 ч" in report.notes[0] and "okr.T2" not in report.notes[0]


def test_days_off_of_the_calendar_of_a_task_are_named(read: Read) -> None:
    closed = {f"2026-11-{day}": () for day in range(23, 28)}
    calendars = [calendar(1, "Стандартный", days(5)), calendar(2, "Аэродром", days(5, closed))]
    project, _ = read(plan([task(1), task(2, clndr_id=2)], calendars=calendars))
    _, report = merge_projects([project], program_id="p", name="п")
    assert ("TASK_CALENDAR", "approximated", "okr") in _losses(report)
    said = next(loss.message for loss in report.losses if loss.code == "TASK_CALENDAR")
    assert "«Аэродром»" in said and "okr.T2" in said and "23.11.2026–27.11.2026" in said


def test_a_milestone_stands_on_the_morning_or_on_the_evening_of_its_day(read: Read) -> None:
    """By its type; a task of no hours, by its time and by the work after it."""
    monday, morning = "2026-11-23", "2026-11-23 09:00"
    begins = {"task_type": "TT_Mile", "early_end_date": ""}
    ends = {"task_type": "TT_FinMile", "early_start_date": ""}
    rows = [
        task(1),
        task(2, 0, **ends),
        task(3, 0, monday, **begins),
        task(4, 40, monday, "2026-11-27"),
        task(5, 0, last="2026-11-27", **ends),
        task(6, 0, last="2026-11-20", **ends),  # Primavera may give the evening before for that morning
        task(7, 0, morning, morning),
        task(8, 0, morning, morning, task_type="TT_Rsrc"),
        task(9, 0, first="2026-11-20 18:00"),
    ]
    links = [link(1, 2), link(1, 3), link(3, 4), link(4, 5), link(4, 6, "SS"), link(1, 7), link(1, 8)]
    project, _ = read(plan(rows, [*links, link(8, 4), link(1, 9), link(9, 4)], last_recalc_date=f"{A} 09:00"))
    program, _ = merge_projects([project], program_id="p", name="п")
    assert analyze(program).conflicts == []
    result = solve(program, SolveConfig(time_limit_s=5))
    assert result.outcome.ok
    evening, opening = TaskKind.MILESTONE, TaskKind.START_MILESTONE
    friday, after, last = date(2026, 11, 20), date(2026, 11, 23), date(2026, 11, 27)
    found = {item.id: (item.kind, result.task(item.id).start) for item in program.tasks if item.is_milestone}
    assert found == {
        "okr.T2": (evening, friday),
        "okr.T3": (opening, after),
        "okr.T5": (evening, last),
        "okr.T6": (evening, after),
        "okr.T7": (evening, friday),  # nothing follows it: it may stand as soon as the work ends
        "okr.T8": (opening, after),
        "okr.T9": (evening, friday),
    }
    assert {row.task_id for row in result.tasks if row.shift_wd} == {"okr.T6", "okr.T7"}


def test_the_actual_date_of_a_milestone_is_its_fact(read: Read) -> None:
    """Primavera files have the milestone of a start under way, and the one of a finish not started."""
    rows = [
        task(1, 0, task_type="TT_Mile", status_code="TK_Active", act_start_date="2026-10-01 09:00"),
        task(2, 0, task_type="TT_FinMile", act_end_date="2026-10-02 18:00"),
        task(3, 0, task_type="TT_FinMile"),
    ]
    project, _ = read(plan(rows))
    facts = [(item.status, item.actual_start, item.actual_finish) for item in project.tasks]
    first, second = date(2026, 10, 1), date(2026, 10, 2)
    assert facts == [
        (TaskStatus.DONE, first, first),
        (TaskStatus.DONE, second, second),
        (TaskStatus.PLANNED, None, None),
    ]


def test_work_that_begins_or_ends_inside_a_day_is_named(read: Read) -> None:
    rows = [
        task(1, 20, A, "2026-11-18 13:00"),
        task(2, 20, "2026-11-18 14:00", B),
        task(3, 18, "2026-10-01", "2026-10-07 11:00", **STARTED | {"act_start_date": "2026-10-01 15:00"}),
    ]
    project, report = read(plan(rows, [link(1, 2)]))
    assert [(item.starts_at, item.ends_at) for item in project.tasks] == [
        (None, None),
        (datetime(2026, 11, 18, 14), None),
        (datetime(2026, 10, 1, 15), datetime(2026, 10, 7, 11)),
    ]
    said = [loss for loss in report.losses if loss.code == "PART_DAY"]
    assert [(loss.action, loss.object_id) for loss in said] == [("approximated", "okr")]
    assert "okr.T2, okr.T3" in said[0].message


def test_one_code_of_two_tasks_does_not_join_them(read: Read) -> None:
    project, _ = read(plan([task(1), task(2, task_code="T1"), task(3)], [link(2, 3)]))
    assert [item.id for item in project.tasks] == ["okr.T1", "okr.T1#2", "okr.T3"]
    assert project.dependencies[0].src_task_id == "okr.T1#2"


def test_a_file_of_the_builder_is_read_by_mpxj_too(tmp_path: Path) -> None:
    path = tmp_path / "okr.xer"
    path.write_text(plan([task(1), task(2)], [link(1, 2)]), encoding="cp1251", newline="")
    theirs = read_mpp(path, code="okr")
    assert [item.duration_wd for item in theirs.tasks] == [5, 5]
    assert [(item.planned_start, item.planned_finish) for item in theirs.tasks] == [
        (date.fromisoformat(A), date.fromisoformat(B))
    ] * 2
