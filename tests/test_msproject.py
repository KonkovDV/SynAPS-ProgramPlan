"""What becomes of a plan of MS Project, the same from the XML and through MPXJ."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path

import pytest

from synaps_programplan.conflicts import ConflictKind, analyze
from synaps_programplan.io.calendars import Units, dates
from synaps_programplan.io.imported import DateRule, ImportedProject, ImportReport
from synaps_programplan.io.mpp import read_mpp
from synaps_programplan.io.mspdi import read_mspdi
from synaps_programplan.merge import merge_projects
from synaps_programplan.model import (
    Baseline,
    BaselineDates,
    Dependency,
    OKRProgram,
    Task,
    TaskKind,
    TaskStatus,
)
from synaps_programplan.planner import SolveConfig, plan
from tests.msproject_file import (
    DAY,
    assignment,
    availability,
    calendar,
    exception,
    link,
    resource,
    task,
    week,
)
from tests.msproject_file import plan as project_file

A, B = "2026-11-16", "2026-11-20"  # Monday and Friday of one week
STARTED = {"ActualStart": "2026-10-12T09:00:00", "PercentComplete": 50, "RemainingDuration": "PT40H0M0S"}
DONE = {
    "ActualStart": "2026-10-05T09:00:00",
    "ActualFinish": "2026-10-09T18:00:00",
    "PercentComplete": 100,
}
MORNING = (("09:00", "13:00"),)


@pytest.fixture
def read(tmp_path: Path) -> Callable[..., tuple[ImportedProject, ImportReport]]:
    def _read(text: str, **options: object) -> tuple[ImportedProject, ImportReport]:
        path = tmp_path / "okr.xml"
        path.write_text(text, encoding="utf-8")
        report = ImportReport()
        return read_mspdi(path, code="okr", report=report, **options), report  # type: ignore[arg-type]

    return _read


def _links(imported: ImportedProject) -> set[tuple[str, str, str, int]]:
    def short(link: Dependency) -> tuple[str, str, str, int]:
        return link.src_task_id[4:], link.dst_task_id[4:], link.type.value, link.lag_wd

    return {short(link) for link in imported.dependencies}


def _tasks(imported: ImportedProject) -> dict[str, Task]:
    return {item.id[4:]: item for item in imported.tasks}


def _losses(report: ImportReport) -> list[tuple[str, str, str]]:
    return [(loss.code, loss.action, loss.object_id) for loss in report.losses]


def _rich() -> str:
    """A plan with everything the import has a rule for."""
    calendars = [
        calendar(
            1,
            "Стандартный",
            week(5),
            exception("2026-11-04", "2026-11-04", "День народного единства"),
            exception("2026-12-31", "2027-01-10", "Новый год"),
            exception("2026-11-01", "2027-03-31", "Профилактика", Type=5, MonthItem=8, MonthPosition=4),
            exception("2026-11-14", "2026-11-14", "Рабочая суббота", DAY),
        ),
        calendar(2, "Иванов", "", exception("2026-12-07", "2026-12-18", "Отпуск"), base=1),
        calendar(3, "Полигон", week(6), exception("2026-11-23", "2026-11-27", "Ремонт")),
        calendar(4, "Совместитель", week(5, MORNING), base=1),
    ]
    abroad = "C:\\Планы\\Двигатель.mpp\\3"
    tasks = [
        task(0, 0, "2026-10-05", "2027-03-31", 1000, Deadline="2027-04-30T18:00:00"),
        task(1, 1, "2026-10-05", "2026-11-05", 200, Name="Этап 1"),
        task(2, 2, "2026-10-05", "2026-10-16", 80, Baseline=("2026-10-05", "2026-10-15")),
        task(3, 2, "2026-10-19", "2026-10-23", 40, link(2, lag=50, unit=19)),
        task(4, 2, "2026-10-23", "2026-10-23", 0, link(3)),
        task(
            *(5, 1, "2026-11-06", "2027-03-31", 700),
            link(1),
            Name="Этап 2",
            Deadline="2027-03-31T18:00:00",
            ConstraintType=4,
            ConstraintDate="2026-11-05T09:00:00",
        ),
        task(6, 2, "2026-11-06", "2026-11-10", 24),
        task(7, 2, "2026-11-06", "2027-01-31", 400, Name="Подэтап", ConstraintType=3),
        task(8, 3, "2026-10-12", "2026-11-13", 80, Resume="2026-11-09T09:00:00", **STARTED),
        task(9, 3, "2026-10-05", "2026-10-09", 40, **DONE),
        *(
            task(uid, 3, A, B, 40, ConstraintType=kind, ConstraintDate=f"{B}T09:00:00")
            for uid, kind in enumerate((5, 6, 3, 2, 4, 7, 1), start=10)
        ),
        task(17, 2, A, B, 40, Active=0),
        task(18, 2, A, B, 40, ExternalTask=1, ExternalTaskProject=abroad),
        task(19, 2, A, B, 240, link(18), link(17), link(6, "SS", 144000, 8), DurationFormat=8),
        task(20, 2, A, B, 40, Milestone=1, Manual=1),
        task(21, 2, A, "2026-12-04", 40),
        task(22, 2, A, "2026-12-02", 96, CalendarUID=3),
        task(23, 2, A, "2026-12-01", 40),
        task(24, 1, "2027-03-31", "2027-03-31", 0, link(5, "FF"), link(7, "SS")),
        task(25, 2, *["2026-11-23T09:00"] * 2, 0, link(10), Baseline=("2026-11-20T18:00",) * 2),
        task(26, 2, "2026-11-23", "2026-11-25T13:00", 20, link(25), Baseline=(A, "2026-11-18T11:00")),
        task(27, 2, "2026-11-25T14:00", "2026-11-27", 20, link(26)),
        task(28, 2, *["2026-10-20T09:00"] * 2, 0, ActualStart="2026-10-20T09:00:00"),
        task(29, 2, "2026-11-23T00:00", "2026-11-27T00:00", 40, link(27, "SS")),
    ]
    resources = [
        resource(1, "Иванов", 1, 2),
        resource(2, "Бригада", 3, 1),
        resource(
            *(3, "Петров", 1, 1),
            availability("1984-01-01", "2026-11-30", 1),
            availability("2026-12-01", "2049-12-31", 0.5),
        ),
        resource(4, "Металл", kind=0),
        resource(5, "Сидоров", 1, 4),
    ]
    assignments = [
        *(assignment(2, 1, 1, 80), assignment(3, 1, 0.1, 4), assignment(6, 2, 4, 96)),
        *(assignment(7, 2, 1, 100), assignment(8, 3, 1, 80), assignment(10, 3, 0.25, 10)),
        *(assignment(11, 1, 1, 16), assignment(12, 4, 5, 5), assignment(21, 1, 1, 40)),
        *(assignment(22, 2, 2, 192), assignment(23, 5, 1, 40)),
    ]
    return project_file(tasks, resources, assignments, calendars, StatusDate="2026-10-23T18:00:00")


def test_both_readers_give_the_same_project(tmp_path: Path) -> None:
    path = tmp_path / "okr.xml"
    path.write_text(_rich(), encoding="utf-8")
    found = []
    for reader in (read_mspdi, read_mpp):
        report = ImportReport()
        imported = reader(path, code="okr", report=report)
        bare = [item.model_copy(update={"domain_attributes": {}}) for item in imported.tasks]
        found.append((dataclasses.replace(imported, tasks=bare), report.losses))
    assert found[0] == found[1]
    assert found[0][0].resumes == {"okr.8": date(2026, 11, 9)}
    assert {loss.code for loss in found[0][1]} == {
        *("MATERIAL_RESOURCE", "ASSIGNMENT_CLAMPED", "SUMMARY_ASSIGNMENT", "UNITS_ROUNDED"),
        *("ASSIGNMENT_SHORTER", "CONSTRAINT_UNSUPPORTED", "INACTIVE_TASK", "EXTERNAL_TASK"),
        *("ELAPSED_DURATION", "ELAPSED_LAG", "MILESTONE_WITH_DURATION", "CALENDAR_WEEK", "TASK_SPLIT"),
        *("MANUAL_DATES", "PREDECESSOR_MISSING", "SUMMARY_LINK_MOVED", "SUMMARY_LINK_SKIPPED"),
        *("SUMMARY_DATE_MOVED", "PART_DAY", "DURATION_ROUNDED"),
    }


def test_a_day_is_open_where_mpxj_says_so(tmp_path: Path) -> None:
    every = {"Period": 1, "Occurrences": 9}
    summer = (
        "<WorkWeeks><WorkWeek><TimePeriod><FromDate>2028-07-03T00:00:00</FromDate>"
        "<ToDate>2028-07-16T23:59:00</ToDate></TimePeriod><Name>Лето</Name><WeekDays>"
        "<WeekDay><DayType>6</DayType><DayWorking>0</DayWorking></WeekDay></WeekDays></WorkWeek></WorkWeeks>"
    )
    old = (
        "<WeekDay><DayType>0</DayType><DayWorking>0</DayWorking><TimePeriod>"
        "<FromDate>2027-07-05T00:00:00</FromDate><ToDate>2027-07-18T23:59:00</ToDate></TimePeriod></WeekDay>"
    )
    recurring = [
        exception("2026-12-28", "2027-01-01", Type=1, Period=3),
        exception("2027-01-01", "2030-01-01", Type=2, Month=1, MonthDay=23),
        exception("2027-03-01", "2029-03-31", Type=3, MonthItem=8, MonthPosition=4, Month=2),
        exception("2027-04-01", "2027-09-30", Type=4, Period=2, MonthDay=31),
        exception("2027-04-01", "2027-07-31", Type=5, Period=1, MonthItem=5, MonthPosition=1),
        exception("2027-10-01", "2027-11-15", Type=6, Period=2, DaysOfWeek=34),
        exception("2028-01-10", "2028-01-25", Type=7, Period=3),
        exception("2028-02-01", "2028-02-10", Type=8, **every),
        exception("2028-03-04", "2028-03-04", "Рабочая суббота", DAY, Type=9),
        exception("2028-04-03", "2028-04-04", "Без часов", DayWorking=1),
        # Closed every Monday of May, open on the 15th of each month and on 16 May, closed every other day:
        # of two exceptions for one day that of a single day stands, then that of days, months and weeks.
        exception("2028-05-01", "2028-05-31", Type=6, Period=1, DaysOfWeek=2),
        exception("2028-05-01", "2028-06-30", "", DAY, Type=4, Period=1, MonthDay=15),
        exception("2028-05-16", "2028-05-20", Type=1, Period=2),
        exception("2028-05-16", "2028-05-16", "", DAY),
    ]
    files = [
        calendar(1, "Стандартный", week(5), *recurring).replace("</Calendar>", summer + "</Calendar>"),
        calendar(2, "Старый формат", week(5) + old),
        calendar(3, "Отпуск поверх базового", old, base=1),
        calendar(4, "Выходные не нужны", week(7), base=1),
        calendar(5, "Старая запись при новой", old, exception("2027-08-02", "2027-08-06"), base=1),
    ]
    resources = [resource(uid, f"Р{uid}", 1, uid) for uid in range(1, 6)]
    path = tmp_path / "calendars.xml"
    path.write_text(project_file([task(1, 1, A, B, 40)], resources, [], files), encoding="utf-8")
    span = date(2026, 12, 1), date(2028, 8, 31)
    found = [reader(path, code="okr") for reader in (read_mspdi, read_mpp)]

    from java.time import LocalDate  # MPXJ has read a file, so Java runs
    from org.mpxj.reader import UniversalProjectReader

    theirs = {str(item.getName()): item for item in UniversalProjectReader().read(str(path)).getCalendars()}
    for imported in found:
        for own in imported.resource_calendars.values():
            special, usual = own.days(*span), own.usual
            wrong = [
                day
                for day in dates(*span)
                if ((special[day].minutes if day in special else usual[day.weekday()]) > 0)
                != bool(theirs[own.name].isWorkingDate(LocalDate.of(day.year, day.month, day.day)))
            ]
            assert not wrong, (own.name, wrong[:5])


# ---------- links ----------


def test_a_lag_in_percent_is_a_share_of_the_predecessor(read: Callable) -> None:
    imported, report = read(
        project_file([task(1, 1, A, B, 80), task(2, 1, A, B, 40, link(1, lag=50, unit=19))])
    )
    assert _links(imported) == {("1", "2", "FS", 5)} and not report.losses


def test_a_link_between_stages_joins_the_last_works_with_the_first(read: Callable) -> None:
    # 2 -> 3 and 4 end stage 1; 6 -> 7 and 8 begin stage 5, 8 is finished already.
    imported, report = read(
        project_file(
            [
                task(1, 1, A, B, 80),
                *(task(2, 2, A, B, 40), task(3, 2, A, B, 40, link(2)), task(4, 2, A, B, 40)),
                task(5, 1, A, B, 80, link(1, lag=9600)),
                *(task(6, 2, A, B, 40), task(7, 2, A, B, 40, link(6)), task(8, 2, A, B, 40, **DONE)),
            ]
        )
    )
    assert _links(imported) == {
        *(("2", "3", "FS", 0), ("6", "7", "FS", 0)),
        *(("3", "6", "FS", 2), ("4", "6", "FS", 2)),
    }
    assert _losses(report) == [("SUMMARY_LINK_MOVED", "info", "okr.1->okr.5")]


@pytest.mark.parametrize(("kind", "single"), [("SS", 1), ("SF", 1), ("FF", 5), ("SF", 5)])
def test_a_link_that_binds_one_work_of_a_stage_needs_to_know_which(
    read: Callable, kind: str, single: int
) -> None:
    """A stage starts with the first of its works: with two that can be first nothing says which."""
    tasks = [
        task(1, 1, A, B, 80),
        *(task(2, 2, A, B, 40), task(3, 2, A, B, 40, link(2))),
        task(5, 1, A, B, 80, link(1, kind)),
        *(task(6, 2, A, B, 40), task(7, 2, A, B, 40, link(6))),
    ]
    imported, report = read(project_file(tasks))
    src, dst = "2" if kind in ("SS", "SF") else "3", "7" if kind in ("FF", "SF") else "6"
    assert (src, dst, kind, 0) in _links(imported)
    assert _losses(report) == [("SUMMARY_LINK_MOVED", "info", "okr.1->okr.5")]
    # One work more beside the chain of that stage.
    tasks.insert(3 if single == 1 else 6, task(4 if single == 1 else 8, 2, A, B, 40))
    imported, report = read(project_file(tasks))
    assert _links(imported) == {("2", "3", "FS", 0), ("6", "7", "FS", 0)}
    assert _losses(report) == [("SUMMARY_LINK_SKIPPED", "skipped", "okr.1->okr.5")]


def test_work_of_another_file_and_an_inactive_one_are_named_and_left_out(read: Callable) -> None:
    abroad = "C:\\Планы\\Двигатель.mpp\\3"
    imported, report = read(
        project_file(
            [
                task(1, 1, A, B, 40, Active=0),
                task(2, 1, A, B, 40, ExternalTask=1, ExternalTaskProject=abroad),
                task(3, 1, A, B, 40, link(1), link(2), link(9, CrossProjectName="Привод.mpp\\7"), link(8)),
            ],
            [resource(1, "Иванов")],
            [assignment(1, 1), assignment(2, 1)],
        )
    )
    assert list(_tasks(imported)) == ["3"] and not imported.dependencies
    assert _losses(report) == [
        ("INACTIVE_TASK", "skipped", "okr.1"),
        ("EXTERNAL_TASK", "skipped", "okr.2"),
        *(("PREDECESSOR_MISSING", "skipped", "okr.3"),) * 3,
    ]
    said = " ".join(report.notes)
    assert abroad in said and "Привод.mpp\\7" in said and "предшественника 8 в плане нет" in said


# ---------- dates ----------


def test_dates_of_a_stage_go_to_the_works_that_begin_and_end_it(read: Callable) -> None:
    text = project_file(
        [
            task(0, 0, A, B, 80, Deadline="2027-03-01T18:00:00"),
            task(
                1,
                1,
                A,
                B,
                80,
                ConstraintType=4,
                ConstraintDate=f"{A}T09:00:00",
                Deadline="2026-12-25T18:00:00",
            ),
            *(task(2, 2, A, B, 40), task(3, 2, A, B, 40, link(2)), task(4, 2, A, B, 40, **DONE)),
            task(5, 1, A, B, 80, ConstraintType=7, ConstraintDate="2026-12-30T18:00:00"),
            task(6, 2, A, B, 40, ConstraintType=7, ConstraintDate="2026-12-11T18:00:00"),
            task(7, 2, A, B, 40, Deadline="2026-12-04T18:00:00"),
        ]
    )
    imported, report = read(text)
    tasks = _tasks(imported)
    assert tasks["2"].earliest_start == date(2026, 11, 16) and tasks["3"].earliest_start is None
    assert tasks["3"].deadline == date(2026, 12, 25)
    assert tasks["2"].deadline is None and tasks["4"].deadline is None
    # The tighter of two dates stays.
    assert tasks["6"].latest_finish == date(2026, 12, 11) and tasks["7"].latest_finish == date(2026, 12, 30)
    assert imported.deadline == date(2027, 3, 1) and imported.due_date is None
    assert {(code, action) for code, action, _ in _losses(report)} == {("SUMMARY_DATE_MOVED", "info")}

    soft, _ = read(text, deadline_hard=False)
    assert soft.deadline is None and soft.due_date == date(2027, 3, 1)
    assert _tasks(soft)["3"].due_date == date(2026, 12, 25) and _tasks(soft)["3"].deadline is None
    program, _ = merge_projects([soft], program_id="p", name="п")
    assert program.projects[0].due_date == date(2027, 3, 1)


def test_a_planned_date_of_a_stage_with_two_ends_counts_twice_and_says_so(read: Callable) -> None:
    stage = task(1, 1, A, B, 80, Deadline="2026-12-25T18:00:00")
    text = project_file([stage, task(2, 2, A, B, 40), task(3, 2, A, B, 40)])
    _, hard = read(text)
    _, soft = read(text, deadline_hard=False)
    assert _losses(hard) == [("SUMMARY_DATE_MOVED", "info", "okr.w1")]
    assert _losses(soft) == [("SUMMARY_DATE_MOVED", "approximated", "okr.w1")]


@pytest.mark.parametrize(
    ("kind", "day", "start", "finish"),
    [
        # Work of five days; 5 December 2026 is a Saturday.
        (2, "2026-12-07", "2026-12-07", "2026-12-11"),  # must start on
        (3, "2026-12-11", "2026-12-07", "2026-12-11"),  # must finish on
        (3, "2026-12-05", "2026-11-30", "2026-12-04"),
        (6, "2026-12-05", "2026-12-01", "2026-12-07"),  # finish no earlier than
        (6, "2026-12-11", "2026-12-07", "2026-12-11"),
    ],
)
def test_a_date_fixed_in_the_source_holds_in_the_plan(
    read: Callable, kind: int, day: str, start: str, finish: str
) -> None:
    held = task(1, 1, A, B, 40, ConstraintType=kind, ConstraintDate=f"{day}T09:00:00")
    imported, report = read(project_file([held]))
    program, _ = merge_projects([imported], program_id="p", name="п", status_date=date(2026, 10, 5))
    assert not report.losses
    result = plan(program, SolveConfig(time_limit_s=5))
    row = result.tasks[0]
    assert result.outcome.ok
    assert (row.start, row.finish) == (date.fromisoformat(start), date.fromisoformat(finish))


def test_a_start_no_later_than_bounds_the_finish(read: Callable) -> None:
    late = task(1, 1, A, B, 40, ConstraintType=5, ConstraintDate="2026-12-05T09:00:00")
    imported, report = read(project_file([late]))
    program, _ = merge_projects([imported], program_id="p", name="п")
    # The last working day by Saturday 5 December is Friday; four more days after it end on Thursday.
    assert program.tasks[0].latest_finish == date(2026, 12, 10)
    assert imported.rules == [DateRule("okr.1", "SNLT", date(2026, 12, 5))] and not report.losses


def test_a_constraint_does_not_move_work_under_way(read: Callable) -> None:
    rows = [
        task(uid, 1, A, B, 80, ConstraintType=kind, ConstraintDate="2026-12-11T18:00:00", **STARTED)
        for uid, kind in enumerate((2, 3, 4, 5, 6, 7), start=1)
    ]
    imported, report = read(project_file(rows))
    assert not imported.rules
    assert {key: item.latest_finish for key, item in _tasks(imported).items() if item.latest_finish} == {
        "2": date(2026, 12, 11),
        "6": date(2026, 12, 11),
    }
    # "Not before" cannot hold work that already runs.
    assert _losses(report) == [
        ("CONSTRAINT_UNSUPPORTED", "skipped", "okr.2"),
        ("CONSTRAINT_UNSUPPORTED", "skipped", "okr.5"),
    ]


# ---------- the time of the day ----------


def _joined(*imported: ImportedProject, links: list[Dependency] | None = None) -> OKRProgram:
    """The program of the files as of Monday, with a source plan that breaks nothing."""
    codes = [dataclasses.replace(item, status_date=date.fromisoformat(A)) for item in imported]
    program, _ = merge_projects(codes, program_id="p", name="п", links=links)
    assert analyze(program).conflicts == []
    return program


def _kept(program: OKRProgram) -> dict[str, tuple[TaskKind, date]]:
    """The plan leaves all where the source has it; of the milestones: which kind, and the date."""
    result = plan(program, SolveConfig(time_limit_s=5))
    assert result.outcome.ok and {row.shift_wd for row in result.tasks} == {0}
    return {
        item.id.split(".")[1]: (item.kind, result.task(item.id).start)
        for item in program.tasks
        if item.is_milestone
    }


def test_a_milestone_before_noon_opens_its_day_for_the_work_after_it(read: Callable, tmp_path: Path) -> None:
    monday = "2026-11-23T09:00"
    rows = [
        task(1, 1, A, B, 40),
        task(2, 1, B, B, 0, link(1)),
        task(3, 1, monday, monday, 0, link(1)),
        task(4, 1, "2026-11-23", "2026-11-27", 40, link(2), link(3)),
        task(5, 1, monday, monday, 0, link(4, "SS")),  # nothing after it: an event of that day
    ]
    evening, morning = TaskKind.MILESTONE, TaskKind.START_MILESTONE
    friday, after = date(2026, 11, 20), date(2026, 11, 23)
    alone, _ = read(project_file(rows))
    assert _kept(_joined(alone)) == {"2": (evening, friday), "3": (morning, after), "5": (evening, after)}

    # Work of another project after it, by the table of links, counts as well.
    path = tmp_path / "other.xml"
    path.write_text(project_file([task(1, 1, "2026-11-23", "2026-11-27", 40)]), encoding="utf-8")
    across = Dependency(src_task_id="okr.5", dst_task_id="two.1")
    program = _joined(alone, read_mspdi(path, code="two"), links=[across])
    assert _kept(program)["5"] == (morning, after)


def test_dates_without_a_time_are_whole_days(read: Callable) -> None:
    day, monday = "2026-11-20T00:00", "2026-11-23T00:00"
    rows = [
        task(1, 1, "2026-11-16T00:00", day, 40),
        task(2, 1, day, day, 0, link(1)),
        task(3, 1, monday, "2026-11-27T00:00", 40, link(2)),
    ]
    imported, report = read(project_file(rows))
    assert _losses(report) == []
    assert _kept(_joined(imported)) == {"2": (TaskKind.MILESTONE, date(2026, 11, 20))}


def test_a_day_with_work_until_midnight_ends_at_midnight(read: Callable) -> None:
    clock = calendar(1, "Круглосуточный", week(5, (("00:00", "00:00"),)))
    night = "2026-11-19T00:00"
    rows = [
        task(1, 1, "2026-11-16T00:00", night, 72),
        task(2, 1, night, night, 0, link(1)),
        task(3, 1, night, "2026-11-21T00:00", 48, link(2)),
    ]
    imported, report = read(project_file(rows, calendars=[clock], MinutesPerDay=1440, MinutesPerWeek=10080))
    assert _losses(report) == []
    dates = [(item.planned_start, item.planned_finish) for item in imported.tasks]
    third = date(2026, 11, 19)
    assert dates == [(date(2026, 11, 16), date(2026, 11, 18)), (third, third), (third, date(2026, 11, 20))]
    assert _kept(_joined(imported)) == {"2": (TaskKind.START_MILESTONE, third)}


def test_work_that_meets_inside_a_day_does_not_clash_in_the_source_plan(read: Callable) -> None:
    """One ends in the afternoon and the next begins then: here it begins on the next day."""
    rows = [
        task(1, 1, A, "2026-11-18T15:00", 21),
        task(2, 1, "2026-11-18T15:00", B, 19, link(1)),
        task(3, 1, "2026-11-23", "2026-11-25T11:00", 18, link(2)),
        task(4, 1, "2026-11-25T11:00", "2026-11-26", 14, link(3)),
    ]
    people = [resource(1, "Иванов")]
    imported, report = read(project_file(rows, people, [assignment(uid, 1) for uid in (1, 2, 3, 4)]))
    inside = {uid: (item.starts_at, item.ends_at) for uid, item in _tasks(imported).items()}
    assert inside == {
        "1": (None, None),
        "2": (datetime(2026, 11, 18, 15), None),
        "3": (None, datetime(2026, 11, 25, 11)),
        "4": (None, None),
    }
    assert ("PART_DAY", "approximated", "okr") in _losses(report)
    program = _joined(imported)
    result = plan(program, SolveConfig(time_limit_s=5))
    assert result.outcome.ok and [row.shift_wd for row in result.tasks] == [0, 1, 0, 0]

    # In an accepted plan the days are whole: the same dates in it are a clash.
    dates = {
        item.id: BaselineDates(start=item.planned_start, finish=item.planned_finish) for item in program.tasks
    }
    accepted = program.model_copy(update={"baseline": Baseline(id="принятый", task_dates=dates)})
    assert {found.kind for found in analyze(accepted).conflicts} == {
        *(ConflictKind.LINK_BROKEN, ConflictKind.OVERLOAD)
    }


@pytest.mark.parametrize("percent", [0, 50, 100])
def test_an_actual_date_is_all_a_milestone_has(read: Callable, percent: int) -> None:
    when = "2026-10-05T09:00"
    fact = {"ActualStart": f"{when}:00", "PercentComplete": percent}
    imported, report = read(project_file([task(1, 1, when, when, 0, **fact), task(2, 1, A, B, 40, link(1))]))
    first = imported.tasks[0]
    assert (first.status, first.actual_start, first.actual_finish) == (
        *(TaskStatus.DONE, date(2026, 10, 5), date(2026, 10, 5)),
    )
    assert _losses(report) == []


# ---------- tasks and resources ----------


def test_a_milestone_that_lasts_is_work(read: Callable) -> None:
    imported, report = read(project_file([task(1, 1, A, B, 40, Milestone=1)]))
    assert imported.tasks[0].kind is TaskKind.WORK and imported.tasks[0].duration_wd == 5
    assert _losses(report) == [("MILESTONE_WITH_DURATION", "info", "okr.1")]


def test_work_the_source_interrupts_is_named(read: Callable) -> None:
    rows = [
        task(1, 1, A, B, 40),
        task(2, 1, A, "2026-11-23", 40),  # begins at noon and ends at noon
        task(3, 1, A, "2026-12-04", 40),
        task(4, 1, "2026-10-12", "2026-12-04", 40, **STARTED),
    ]
    _, report = read(project_file(rows))
    assert _losses(report) == [("TASK_SPLIT", "approximated", "okr")] and "okr.3." in report.notes[0]


def test_a_resource_is_there_by_dates(read: Callable) -> None:
    crew = resource(
        *(1, "Бригада", 2, 1),
        availability("1984-01-01", "2026-12-31", 3),
        availability("2027-02-01", "2049-12-31", 1.5),
    )
    imported, _ = read(project_file([task(1, 1, A, B, 40)], [crew], [assignment(1, 1, 3)]))
    assert imported.resources[0].capacity_units == 30 and imported.tasks[0].demands[0].units == 30
    assert imported.fewer_units == {
        "okr.r1": [
            Units(date(2027, 1, 1), date(2027, 1, 31), 0),
            Units(date(2027, 2, 1), date.max, 15),
        ]
    }


def test_one_uid_of_two_tasks_is_an_input_error(read: Callable) -> None:
    with pytest.raises(ValueError, match="UID 1 belongs to 'Работа 1' and to 'Другая'"):
        read(project_file([task(1, 1, A, B, 40), task(1, 1, A, B, 40, Name="Другая")]))


def test_work_under_way_runs_on_after_the_leave_of_its_person(read: Callable) -> None:
    leave = calendar(2, "Иванов", "", exception("2026-10-19", "2026-10-30", "Отпуск"), base=1)
    imported, _ = read(
        project_file(
            [task(1, 1, "2026-10-12", "2026-11-06", 80, **STARTED), task(2, 1, A, B, 40)],
            [resource(1, "Иванов", 1, 2)],
            [assignment(1, 1), assignment(2, 1)],
            [calendar(1, "Стандартный", week(5)), leave],
            StatusDate="2026-10-16T18:00:00",
        )
    )
    program, report = merge_projects([imported], program_id="p", name="п")
    # Five days are left: Friday 16 October and, after two weeks of leave, 2, 3, 5 and 6 November.
    assert program.tasks[0].remaining_wd == 15 and not program.capacity_exceptions
    assert ("STARTED_THROUGH_CLOSURE", "approximated", "okr.1") in _losses(report)
    result = plan(program, SolveConfig(time_limit_s=5))
    assert result.outcome.ok
    assert result.tasks[0].finish == date(2026, 11, 6) and result.tasks[1].start == date(2026, 11, 9)
