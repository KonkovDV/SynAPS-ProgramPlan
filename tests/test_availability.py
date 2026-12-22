"""Calendars, leave and crews of merged plans: what the program takes over and what it names instead."""

from __future__ import annotations

import json
import random
from collections.abc import Callable, Iterator
from datetime import date, timedelta
from pathlib import Path

import pytest

from synaps_programplan.availability import closure_reason
from synaps_programplan.calendar import WorkCalendar
from synaps_programplan.cli import main
from synaps_programplan.conflicts import ConflictKind, analyze, started_overloads
from synaps_programplan.explanations import infeasibility_witness
from synaps_programplan.io.imported import ImportedProject
from synaps_programplan.io.mspdi import read_mspdi
from synaps_programplan.merge import MergeReport, merge_projects
from synaps_programplan.model import ExceptionReason, OKRProgram, TaskStatus
from synaps_programplan.planner import SolveConfig, plan
from synaps_programplan.report import build_report
from synaps_programplan.result import Claim, PlanResult
from synaps_programplan.wording import verdict
from tests.msproject_file import DAY, assignment, availability, calendar, exception, resource, task, week
from tests.msproject_file import plan as project_file

A, B = "2026-11-16", "2026-11-20"  # Monday and Friday of one week
STATUS = "2026-10-16T18:00:00"  # a Friday
STARTED = {"ActualStart": "2026-10-12T09:00:00", "PercentComplete": 50, "RemainingDuration": "PT40H0M0S"}
Okr = Callable[..., ImportedProject]
Row = tuple[str, date, date, int, str]


@pytest.fixture
def okr(tmp_path: Path) -> Okr:
    """One plan of MS Project; ``exceptions`` are those of its own calendar, ``own`` are more calendars."""

    def read(
        code: str,
        *exceptions: str,
        tasks: list[str] | None = None,
        resources: list[str] | None = None,
        assignments: list[str] | None = None,
        own: tuple[str, ...] = (),
        **more: object,
    ) -> ImportedProject:
        path = tmp_path / f"{code}.xml"
        calendars = [calendar(1, "Стандартный", week(5), *exceptions), *own]
        rows = tasks or [task(1, 1, A, B, 40)]
        path.write_text(project_file(rows, resources, assignments, calendars, **more), encoding="utf-8")
        return read_mspdi(path, code=code)

    return read


def _merged(*projects: ImportedProject, **more: object) -> tuple[OKRProgram, MergeReport]:
    return merge_projects(list(projects), program_id="p", name="п", **more)  # type: ignore[arg-type]


def _rows(program: OKRProgram) -> list[Row]:
    names = {item.id: item.name for item in program.resources}
    return [
        (names[row.resource_id], row.start, row.end, row.units_available, row.reason.value)
        for row in program.capacity_exceptions
    ]


def _said(report: MergeReport, code: str) -> str:
    """The one note with the code."""
    (loss,) = [loss for loss in report.losses if loss.code == code]
    return loss.message


def _solved(program: OKRProgram) -> PlanResult:
    return plan(program, SolveConfig(time_limit_s=5))


def _day(month: int, day: int, year: int = 2026) -> date:
    return date(year, month, day)


# ---------- the calendar of the program ----------


def test_a_day_that_every_plan_closes_or_opens_is_one_of_the_program(okr: Okr) -> None:
    days = (
        exception("2026-11-23", "2026-11-23", "Выходной завода"),
        exception("2026-12-05", "2026-12-05", "Рабочая суббота", DAY),
    )
    program, report = _merged(okr("a", *days), okr("b", *days))
    assert program.calendars[0].extra_holidays == [_day(11, 23)]
    assert program.calendars[0].extra_workdays == [_day(12, 5)]
    assert not program.capacity_exceptions
    assert [loss.action for loss in report.losses if loss.code == "CALENDAR_DAYS_ADDED"] == ["info"] * 2


def test_a_day_off_of_one_plan_closes_its_resources_only(okr: Okr) -> None:
    alone = okr(
        "a",
        exception("2026-11-23", "2026-11-23", "День предприятия"),
        exception("2026-12-05", "2026-12-05", "Рабочая суббота", DAY),
        resources=[resource(1, "Иванов")],
        assignments=[assignment(1, 1)],
    )
    other = okr("b", resources=[resource(1, "Петров")], assignments=[assignment(1, 1)])
    program, report = _merged(alone, other)
    assert not program.calendars[0].extra_holidays and not program.calendars[0].extra_workdays
    assert _rows(program) == [("Иванов", _day(11, 23), _day(11, 23), 0, "OTHER")]
    assert [loss.message for loss in report.losses if loss.code == "CALENDAR_DIFFERS"] == [
        "a: 23.11.2026 — нерабочие дни этого плана, в других планах рабочие; закрыты только его ресурсы",
        "a: 05.12.2026 — рабочие дни этого плана, в программе нерабочие",
    ]


def test_public_holidays_that_a_file_works_through_are_days_off(okr: Okr) -> None:
    program, report = _merged(okr("a", exception("2026-11-04", "2026-11-04", "Праздник")))
    assert not WorkCalendar.from_model(program.calendars[0]).is_workday(_day(1, 1, 2027))
    said = _said(report, "CALENDAR_HOLIDAYS")
    # 4 November is a day off in the file as well; the New Year holidays and three days more are not.
    assert "(первый — 31.12.2026)" in said


# ---------- closures of resources ----------


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("Отпуск по уходу за ребёнком", ExceptionReason.VACATION),
        ("Vacation", ExceptionReason.VACATION),
        ("Плановый ремонт", ExceptionReason.MAINTENANCE),
        ("ТО-2", ExceptionReason.MAINTENANCE),
        ("Поверка датчиков", ExceptionReason.MAINTENANCE),
        ("Занят по договору", ExceptionReason.BOOKED_EXTERNAL),
        ("Фото на пропуск", ExceptionReason.OTHER),
        ("", ExceptionReason.OTHER),
    ],
)
def test_the_kind_of_a_closure_comes_from_its_name(name: str, reason: ExceptionReason) -> None:
    assert closure_reason(name) is reason


def _shared_person(okr: Okr) -> tuple[ImportedProject, ImportedProject]:
    """Ivanov works in both plans, and only the first one knows of the leave."""
    leave = calendar(2, "Иванов", "", exception("2026-11-16", "2026-11-27", "Отпуск по уходу"), base=1)
    first = okr("a", resources=[resource(1, "Иванов", 1, 2)], assignments=[assignment(1, 1)], own=(leave,))
    second = okr("b", resources=[resource(7, "Иванов")], assignments=[assignment(1, 7)])
    return first, second


def test_leave_that_one_file_knows_holds_in_every_plan(okr: Okr) -> None:
    program, report = _merged(*_shared_person(okr))
    assert _rows(program) == [("Иванов", _day(11, 16), _day(11, 27), 0, "VACATION")]
    assert "(отпуск); в b эти дни указаны не все" in _said(report, "RESOURCE_CLOSED")
    # Both source plans put the work into the leave.
    assert _said(report, "WORK_THROUGH_CLOSURE").count(".1") == 2
    # What the exception is called can say more about a person than a plan may hold.
    assert "по уходу" not in program.model_dump_json() + str(report.losses) + str(report.notes)
    result = _solved(program)
    assert result.outcome.ok
    assert all(row.finish < _day(11, 16) or row.start > _day(11, 27) for row in result.tasks)


def test_without_resource_calendars_the_report_says_what_was_left_out(okr: Okr) -> None:
    program, report = _merged(*_shared_person(okr), resource_calendars=False)
    assert not program.capacity_exceptions
    assert "ресурсов 1, периодов 1" in _said(report, "RESOURCE_CALENDARS_SKIPPED")
    assert not {"RESOURCE_CLOSED", "WORK_THROUGH_CLOSURE"} & {loss.code for loss in report.losses}


def test_the_command_line_can_leave_resource_calendars_out(okr: Okr, tmp_path: Path) -> None:
    _shared_person(okr)
    files, out = [str(tmp_path / f"{code}.xml") for code in "ab"], tmp_path / "program.json"
    for flags, rows in (([], 1), (["--no-resource-calendars"], 0)):
        main(["import", *files, "--out", str(out), *flags])
        kept = json.loads(out.read_text(encoding="utf-8")).get("capacity_exceptions", [])
        assert len(kept) == rows


def test_a_crew_that_is_smaller_for_a_time_has_fewer_units_then(okr: Okr) -> None:
    crew = resource(
        *(1, "Бригада", 3, 1),
        availability("1984-01-01", "2026-11-15", 3),
        availability("2026-11-16", "2026-11-30", 2),
        availability("2026-12-01", "2049-12-31", 3),
    )
    rows = [task(uid, 1, A, B, 40) for uid in (1, 2)]
    both = [assignment(1, 1, 2), assignment(2, 1, 1)]
    program, report = _merged(okr("a", tasks=rows, resources=[crew], assignments=both))
    assert _rows(program) == [("Бригада", _day(11, 16), _day(11, 30), 20, "OTHER")]
    assert "Взята наибольшая, 3; меньше её: 16.11.2026–30.11.2026 — 2" in _said(report, "CAPACITY_BY_DATE")


def test_the_week_and_the_extra_days_of_a_resource_are_named(okr: Okr) -> None:
    own = (
        calendar(2, "Полигон", week(6)),
        calendar(3, "Петров", "", exception("2026-12-05", "2026-12-05", "Выход в субботу", DAY), base=1),
    )
    people = [resource(1, "Полигон", 1, 2), resource(2, "Петров", 1, 3)]
    who = [assignment(1, 1), assignment(1, 2)]
    program, report = _merged(okr("a", resources=people, assignments=who, own=own))
    assert not program.capacity_exceptions
    assert _said(report, "RESOURCE_WEEK").startswith("Полигон: рабочая неделя ресурса — ")
    assert "рабочие дни ресурса 05.12.2026 в программе нерабочие" in _said(report, "RESOURCE_EXTRA_DAYS")


def _absent(okr: Okr, days: int, first: str, last: str, *away: str, **more: object) -> ImportedProject:
    """A work of so many days of one person who is away at times, and where the source plan has it."""
    return okr(
        "a",
        tasks=[task(1, 1, first, last, days * 8, **more)],
        resources=[resource(1, "Иванов", 1, 2)],
        assignments=[assignment(1, 1)],
        own=(calendar(2, "Иванов", "", *away, base=1),),
    )


ONE_DAY = exception("2026-11-10", "2026-11-10", "Обучение")
FRIDAYS = exception("2026-10-09", "2027-12-31", "Учёба", Type=6, Period=2, DaysOfWeek=32)
LEAVE = exception("2026-12-14", "2026-12-25", "Отпуск")
CLOSED = {ONE_DAY: (_day(11, 10), _day(11, 10)), LEAVE: (_day(12, 14), _day(12, 25))}


@pytest.mark.parametrize(
    ("days", "first", "last", "away", "kept"),
    [
        # One day off in the middle of three months would put the work off by five weeks.
        (60, "2026-10-05", "2026-12-28", [ONE_DAY], []),
        # The same day hardly moves a short work.
        (10, "2026-11-03", "2026-11-17", [ONE_DAY], [ONE_DAY]),
        # Every other Friday off leaves no room for four weeks before 2028. The leave is far away.
        (20, "2026-10-05", "2026-11-03", [FRIDAYS, LEAVE], [LEAVE]),
        # A leave of two weeks is worth waiting for.
        (20, "2026-12-01", "2027-01-20", [LEAVE], [LEAVE]),
    ],
)
def test_closures_give_way_when_work_would_wait_for_long(
    okr: Okr, days: int, first: str, last: str, away: list[str], kept: list[str]
) -> None:
    program, report = _merged(_absent(okr, days, first, last, *away))
    assert [row[1:3] for row in _rows(program)] == [CLOSED[item] for item in kept]
    if kept == away:
        assert "CLOSURE_SKIPPED" not in {loss.code for loss in report.losses}
    else:
        assert "не перенесены перерывы до 1 раб. дн.: " in _said(report, "CLOSURE_SKIPPED")
    assert _solved(program).outcome.ok


def test_a_closure_gives_way_to_a_hard_date_that_the_source_plan_keeps(okr: Okr) -> None:
    """The source plan does a week of the work before the leave and ends the rest in time after it."""
    due = {"Deadline": "2027-01-15T18:00:00"}
    program, report = _merged(_absent(okr, 10, "2026-12-07", "2026-12-31", LEAVE, **due))
    assert not program.capacity_exceptions and "a.1" in _said(report, "CLOSURE_SKIPPED")
    # With a week more there is a place after the leave.
    due = {"Deadline": "2027-01-22T18:00:00"}
    program, _ = _merged(_absent(okr, 10, "2026-12-07", "2026-12-31", LEAVE, **due))
    assert len(program.capacity_exceptions) == 1


def test_a_hard_date_that_the_source_plan_misses_is_left_to_the_solver(okr: Okr) -> None:
    """The leave takes the whole time up to the deadline: that is a finding, not a reason to skip it."""
    leave = exception("2026-10-05", "2026-10-16", "Отпуск")
    due = {"Deadline": "2026-10-16T18:00:00"}
    program, _ = _merged(_absent(okr, 5, "2026-10-19", "2026-10-23", leave, **due))
    assert len(program.capacity_exceptions) == 1
    assert _solved(program).outcome.claim is Claim.INFEASIBLE
    said = infeasibility_witness(program)["text"]
    assert "директивный срок «Работа 1» 16.10.2026" in said and "(отпуск)" in said


def test_a_closure_gives_way_to_a_start_that_the_source_plan_fixes(okr: Okr) -> None:
    held = {"ConstraintType": 2, "ConstraintDate": "2026-11-09T09:00:00"}
    program, _ = _merged(_absent(okr, 5, "2026-11-09", "2026-11-16", ONE_DAY, **held))
    assert not program.capacity_exceptions
    result = _solved(program)
    assert result.outcome.ok and result.tasks[0].start == _day(11, 9)


def test_a_crew_that_leaves_for_good_leaves_no_plan_and_the_reason_is_given(okr: Okr) -> None:
    crew = resource(1, "Бригада", 1, 1, availability("1984-01-01", "2026-10-30", 1))
    rows = [task(uid, 1, "2026-10-05", "2026-10-30", 80) for uid in (1, 2, 3)]
    who = [assignment(uid, 1) for uid in (1, 2, 3)]
    program, _ = _merged(okr("a", tasks=rows, resources=[crew], assignments=who))
    assert [row[1:4] for row in _rows(program)] == [(_day(10, 31), _day(12, 28, 2030), 0)]
    assert _solved(program).outcome.claim is Claim.INFEASIBLE
    assert "недоступность «Бригада» 31.10.2026–28.12.2030" in infeasibility_witness(program)["text"]


# ---------- work under way ----------


def test_work_that_the_source_plan_pauses_is_named(okr: Okr) -> None:
    paused = task(1, 1, "2026-10-12", "2026-12-04", 80, Resume="2026-11-30T09:00:00", **STARTED)
    going = task(2, 1, "2026-10-12", "2026-10-23", 80, Resume="2026-10-19T09:00:00", **STARTED)
    _, report = _merged(okr("a", tasks=[paused, going], StatusDate=STATUS))
    said = _said(report, "WORK_PAUSED")
    assert "a.1 — до 30.11.2026" in said and "a.2" not in said


def test_work_whose_resource_does_not_come_back_is_named(okr: Okr) -> None:
    gone = calendar(2, "Иванов", "", exception("2026-10-19", "2035-12-31", "Уволен"), base=1)
    imported = okr(
        "a",
        tasks=[task(1, 1, "2026-10-12", "2026-10-23", 80, **STARTED)],
        resources=[resource(1, "Иванов", 1, 2)],
        assignments=[assignment(1, 1)],
        own=(gone,),
        StatusDate=STATUS,
    )
    program, report = _merged(imported)
    assert "не хватает ресурса Иванов" in _said(report, "STARTED_WITHOUT_RESOURCE")
    result = _solved(program)
    assert result.outcome.claim is Claim.INFEASIBLE
    assert "начатая работа «Работа 1» (a) идёт с даты статуса" in verdict(result.outcome, program)


def _overbooked(okr: Okr, units: float) -> OKRProgram:
    """Two works under way on one person, ``units`` of him each."""
    rows = [task(uid, 1, "2026-10-12", "2026-10-23", 80, **STARTED) for uid in (1, 2)]
    who = [assignment(uid, 1, units) for uid in (1, 2)]
    return _merged(
        okr("a", tasks=rows, resources=[resource(1, "Иванов")], assignments=who, StatusDate=STATUS)
    )[0]


def test_work_under_way_that_together_takes_too_much_is_the_reason_given(okr: Okr) -> None:
    program = _overbooked(okr, 1)
    text = (
        "«Иванов»: загрузка 200 % при доступных 100 % (16.10.2026–22.10.2026, 5\u00a0р.д.): "
        "начатые работы «Работа 1» (a), «Работа 2» (a) идут с даты статуса без перерыва"
    )
    message = f"{text}, поэтому план не строится"
    first = analyze(program).conflicts[0]
    assert (first.kind, first.message, first.tasks) == (
        ConflictKind.STARTED_OVERLOAD,
        message,
        ["a.1", "a.2"],
    )
    result = _solved(program)
    assert result.outcome.claim is Claim.INFEASIBLE and verdict(result.outcome, program).endswith(f". {text}")
    witness = infeasibility_witness(program)
    assert witness["infeasible"] and [row["text"] for row in witness["witness"]] == [message]
    assert "Сроки и закрепления тут ни при чём" in witness["text"]
    page = build_report(program, [result], analyze(program), witness)
    assert "перегрузка начатыми работами" in page and "«Иванов»: загрузка 200 %" in page


def test_work_under_way_that_shares_a_person_is_no_conflict(okr: Okr) -> None:
    program = _overbooked(okr, 0.5)
    assert not started_overloads(program) and _solved(program).outcome.ok


# ---------- any plans ----------

_MONDAY = date(2026, 10, 5)


def _iso(days: int) -> str:
    return (_MONDAY + timedelta(days=days)).isoformat()


def _closed_at_times(rnd: random.Random) -> Iterator[str]:
    at = rnd.randint(-20, 30)
    for _ in range(rnd.randint(0, 5)):
        length = rnd.choice([0, 0, 1, 4, 9, 13])
        yield exception(_iso(at), _iso(at + length), rnd.choice(["Отпуск", "Ремонт", ""]))
        at += length + rnd.randint(1, 25)


def _any_plan(okr: Okr, code: str, rnd: random.Random) -> ImportedProject:
    """A few works on two people and a crew, some under way, everybody away at times."""
    people = {1: ("Иванов", 1), 2: ("Петров", 1), 3: ("Бригада", 3)}
    own = [calendar(uid + 1, name, "", *_closed_at_times(rnd), base=1) for uid, (name, _) in people.items()]
    smaller = [
        availability(_iso(-30), _iso(rnd.randint(0, 20)), 3),
        availability(_iso(21), _iso(60), 1.5),
        availability(_iso(61), "2049-12-31", 3),
    ]
    resources = [
        resource(uid, name, units, uid + 1, *(smaller if uid == 3 and rnd.random() < 0.5 else []))
        for uid, (name, units) in people.items()
    ]
    tasks, assignments = [], []
    for uid in range(1, rnd.randint(3, 7)):
        days, at = rnd.choice([1, 2, 5, 10, 20, 40]), rnd.randint(0, 60)
        begun = {
            "ActualStart": "2026-09-28T09:00:00",
            "PercentComplete": 10,
            "RemainingDuration": f"PT{rnd.randint(1, days) * 8}H0M0S",
        }
        under_way = rnd.random() < 0.3
        first = "2026-09-28" if under_way else _iso(at)
        tasks.append(task(uid, 1, first, _iso(at + days * 7 // 5), days * 8, **(begun if under_way else {})))
        for who in rnd.sample(sorted(people), rnd.randint(0, 2)):
            assignments.append(assignment(uid, who, rnd.choice([1, 2] if who == 3 else [0.5, 1])))
    more = {"own": tuple(own), "StatusDate": "2026-10-05T18:00:00"}
    return okr(code, tasks=tasks, resources=resources, assignments=assignments, **more)


@pytest.mark.parametrize("seed", range(40))
def test_only_work_under_way_can_leave_a_merged_program_without_a_plan(okr: Okr, seed: int) -> None:
    rnd = random.Random(seed)
    program, _ = _merged(*(_any_plan(okr, code, rnd) for code in "ab"[: rnd.randint(1, 2)]))
    days = WorkCalendar.from_model(program.calendars[0])
    capacity = {item.id: item.capacity_units for item in program.resources}
    for row in program.capacity_exceptions:
        assert row.units_available < capacity[row.resource_id] and days.count_workdays(row.start, row.end)
    result = plan(program, SolveConfig(time_limit_s=5, objective="due"))
    begun = [item for item in program.tasks if item.status is TaskStatus.IN_PROGRESS]
    reasons = started_overloads(program)
    assert result.outcome.ok is not bool(reasons), result.outcome
    assert begun or not reasons
    if reasons:
        assert result.outcome.claim is Claim.INFEASIBLE and "work under way" in result.outcome.detail
