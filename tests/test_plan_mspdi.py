"""The accepted plan in MS Project: what the file holds, and that it reads back as the same plan."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

import pytest
from scripts.random_programs import random_program

from synaps_programplan.compiler import program_calendar
from synaps_programplan.conflicts import ConflictKind, analyze
from synaps_programplan.io.imported import ImportReport
from synaps_programplan.io.mpp import read_mpp
from synaps_programplan.io.mspdi import NS, read_mspdi
from synaps_programplan.io.plan_mspdi import write_plan_mspdi
from synaps_programplan.merge import merge_projects
from synaps_programplan.model import (
    Calendar,
    CalendarBase,
    CapacityException,
    Changeover,
    DependencyType,
    ExceptionReason,
    ExecutionMode,
    OKRProgram,
    StandState,
    TaskStatus,
    WBSNode,
)
from synaps_programplan.planner import NothingToPlan, SolveConfig, plan
from synaps_programplan.result import PlanResult
from tests.conftest import dep, needs, person, program, stand, task, uses

FACT = {"status": TaskStatus.IN_PROGRESS, "actual_start": date(2026, 9, 30)}
DONE = {"status": TaskStatus.DONE, "actual_start": date(2026, 9, 28), "actual_finish": date(2026, 9, 29)}


@pytest.fixture
def out(tmp_path: Path) -> Path:
    return tmp_path / "plan.xml"


def exported(prog: OKRProgram, out: Path) -> PlanResult:
    result = plan(prog, SolveConfig(time_limit_s=10))
    assert result.outcome.ok, result.outcome.detail
    write_plan_mspdi(prog, result, out)
    return result


def rows(out: Path, tag: str) -> list[dict[str, Any]]:
    """Every element of the kind as a mapping: its fields, and the lists of the elements in it."""

    def fields(node: ET.Element) -> dict[str, Any]:
        found: dict[str, Any] = {}
        for child in node:
            name = child.tag.removeprefix(f"{{{NS}}}")
            if len(child):
                found.setdefault(name, []).append(fields(child))
            else:
                found[name] = child.text
        return found

    return [fields(node) for node in ET.parse(out).getroot().iter(f"{{{NS}}}{tag}")]


def tasks_by_name(out: Path) -> dict[str, dict[str, Any]]:
    return {row["Name"]: row for row in rows(out, "Task")}


def assigned(out: Path) -> set[tuple[str, str, str, str]]:
    """Task, resource, units and work of every assignment."""
    names = {row["UID"]: row["Name"] for row in rows(out, "Task")}
    who = {row["UID"]: row["Name"] for row in rows(out, "Resource")}
    return {
        (names[row["TaskUID"]], who.get(row["ResourceUID"], "никто"), row["Units"], row["Work"])
        for row in rows(out, "Assignment")
    }


def test_export_roundtrip_keeps_dates_links_deadline_and_resource(out: Path) -> None:
    prog = program(
        [task("a", 3, deadline=date(2026, 11, 2), demands=uses("st")), task("b", 2)],
        [dep("a", "b", "FS", 2)],
        resources=[stand()],
    )
    result = exported(prog, out)
    imported = read_mspdi(out, code="p1", report=ImportReport())
    by_name = {item.name: item for item in imported.tasks}
    assert by_name["a"].duration_wd == 3 and by_name["b"].duration_wd == 2
    assert by_name["a"].planned_start == result.task("a").start
    assert by_name["b"].planned_finish == result.task("b").finish
    assert by_name["a"].deadline == date(2026, 11, 2)
    # The stand is taken whole: 1.00 in the file, ten tenths after the import, which knows no stands.
    assert assigned(out) == {("a", "st", "1.00", "PT24H0M0S")}
    assert by_name["a"].demands[0].units == imported.resources[0].capacity_units == 10
    link = imported.dependencies[0]
    assert link.type is DependencyType.FS and link.lag_wd == 2
    assert str(result.evidence.get("plan_hash")) in out.read_text(encoding="utf-8")


def test_export_writes_baseline_zero(out: Path) -> None:
    prog = program([task("a", 3, planned_start=date(2026, 10, 5), planned_finish=date(2026, 10, 7))])
    result = exported(prog, out)
    assert result.task("a").reference_start is not None
    row = read_mspdi(out, code="p1", report=ImportReport()).tasks[0]
    assert row.baseline_start == result.task("a").reference_start
    assert row.baseline_finish == result.task("a").reference_finish


def test_exported_plan_imports_back_as_a_program(out: Path) -> None:
    exported(program([task("a", 3, planned_start=date(2026, 10, 5), planned_finish=date(2026, 10, 7))]), out)
    project = read_mspdi(out, code="p1", report=ImportReport())
    loaded, _merge = merge_projects([project], program_id="prog", name="test")
    assert loaded.program.horizon_start <= loaded.program.status_date <= loaded.program.horizon_end


def test_only_an_accepted_plan_is_exported(out: Path) -> None:
    refused = program([task("a", 5, deadline=date(2026, 10, 6))])
    result = plan(refused, SolveConfig(time_limit_s=5))
    assert not result.outcome.ok
    with pytest.raises(ValueError, match="only an accepted plan"):
        write_plan_mspdi(refused, result, out)
    assert not out.exists()


# ---------- the list of tasks ----------


def test_the_outline_follows_the_stages(out: Path) -> None:
    def stage(node_id: str, parent: str | None = None, okr: str = "p1") -> WBSNode:
        return WBSNode(
            id=node_id, project_id=okr, parent_id=parent, code=f"К-{node_id}", name=f"Этап {node_id}"
        )

    prog = program(
        [
            task("z", 1, "p2"),
            task("deep", 1, wbs_id="n12"),
            task("own", 1, wbs_id="n1"),
            task("none", 1),
            task("late", 1, wbs_id="n2"),
            task("loop", 1, wbs_id="l1"),
        ],
        wbs=[
            stage("n2"),
            stage("n1"),
            *(stage("n11", "n1"), stage("n12", "n11"), stage("empty", "n1")),
            *(stage("l1", "l2"), stage("l2", "l1")),
        ],
    )
    exported(prog, out)
    outline = [(row["OutlineNumber"], row["Name"]) for row in rows(out, "Task")]
    # The tasks of an OKR or a stage stand before the stages in it, a stage without tasks is left out.
    assert outline == [
        ("1", "P1 p1"),
        *(("1.1", "none"), ("1.2", "Этап n2"), ("1.2.1", "late")),
        *(("1.3", "Этап n1"), ("1.3.1", "own"), ("1.3.2", "Этап n11")),
        *(("1.3.2.1", "Этап n12"), ("1.3.2.1.1", "deep")),
        *(("1.4", "Этап l2"), ("1.4.1", "Этап l1"), ("1.4.1.1", "loop")),
        *(("2", "P2 p2"), ("2.1", "z")),
    ]
    row = tasks_by_name(out)["Этап n12"]
    assert (row["Summary"], row["Manual"], row["OutlineLevel"]) == ("1", "0", "4")
    assert row["ExtendedAttribute"] == [{"FieldID": "188743731", "Value": "К-n12"}]
    assert tasks_by_name(out)["deep"]["ExtendedAttribute"] == [{"FieldID": "188743731", "Value": "deep"}]


def test_an_okr_spans_its_tasks_and_says_its_dates(out: Path) -> None:
    prog = program([task("a", 3), task("b", 2), task("m", 0)], [dep("a", "b"), dep("b", "m")])
    okr = prog.projects[0].model_copy(
        update={"due_date": date(2026, 10, 7), "deadline": date(2026, 10, 30), "name": "Изделие"}
    )
    exported(prog.model_copy(update={"projects": [okr]}), out)
    row = tasks_by_name(out)["P1 Изделие"]
    assert (row["Start"], row["Finish"]) == ("2026-10-05T09:00:00", "2026-10-09T18:00:00")
    assert row["Duration"] == "PT40H0M0S"
    assert row["Deadline"] == "2026-10-30T18:00:00"
    assert row["Notes"] == "Опоздание к плановому сроку 07.10.2026 на 2 р.д."


def test_facts_and_progress(out: Path) -> None:
    prog = program(
        [
            task("done", 2, **DONE, demands=uses("Иванов", 10)),
            task("under way", 5, **FACT, percent_complete=30, demands=uses("Иванов", 5)),
            task("alone", 5, **FACT, remaining_wd=1),
            task("ahead", 2),
        ],
        resources=[person("Иванов")],
    )
    exported(prog, out)
    found = tasks_by_name(out)
    progress = ("PercentComplete", "PhysicalPercentComplete", "ActualDuration", "RemainingDuration")
    assert [found["done"][key] for key in progress] == ["100", "100", "PT16H0M0S", "PT0H0M0S"]
    # Three days of five are behind, whatever part of the work the planner says is done.
    assert [found["under way"][key] for key in progress] == ["60", "30", "PT24H0M0S", "PT16H0M0S"]
    assert [found["alone"][key] for key in progress] == ["75", "80", "PT24H0M0S", "PT8H0M0S"]
    assert found["ahead"]["PercentComplete"] == "0" and "ActualStart" not in found["ahead"]
    assert found["done"]["ActualFinish"] == "2026-09-29T18:00:00"
    assert found["under way"]["ActualStart"] == "2026-09-30T09:00:00"
    assert "ActualFinish" not in found["under way"]
    # MS Project takes the progress of a task from its assignments, so work of nobody has one too.
    assert assigned(out) == {
        ("done", "Иванов", "1.00", "PT16H0M0S"),
        ("under way", "Иванов", "0.50", "PT20H0M0S"),
        ("alone", "никто", "1.00", "PT32H0M0S"),
    }
    left = {row["ResourceUID"]: (row["ActualWork"], row["RemainingWork"]) for row in rows(out, "Assignment")}
    assert left["-65535"] == ("PT24H0M0S", "PT8H0M0S")


def test_a_milestone_closes_its_day(out: Path) -> None:
    exported(program([task("a", 1), task("m", 0)], [dep("a", "m")]), out)
    found = tasks_by_name(out)
    assert found["m"]["Start"] == found["m"]["Finish"] == found["a"]["Finish"] == "2026-10-05T18:00:00"
    assert (found["m"]["Milestone"], found["m"]["Duration"]) == ("1", "PT0H0M0S")


def test_bounds_of_a_task(out: Path) -> None:
    prog = program(
        [
            task("fixed", 1, planned_start=date(2026, 10, 7), planned_finish=date(2026, 10, 7), pinned=True),
            task("not before", 1, earliest_start=date(2026, 10, 12), latest_finish=date(2026, 10, 20)),
            task("begun", 2, **FACT),
            task("free", 1),
        ]
    )
    exported(prog, out)
    keys = ("ConstraintType", "ConstraintDate", "Deadline")
    found = {name: [row.get(key) for key in keys] for name, row in tasks_by_name(out).items()}
    assert found["fixed"] == ["2", "2026-10-07T09:00:00", None]
    assert found["not before"] == ["4", "2026-10-12T09:00:00", "2026-10-20T18:00:00"]
    assert found["begun"] == found["free"] == ["0", None, None]


# ---------- who does the work ----------


def test_people_named_for_a_skill_and_the_needs_of_the_chosen_way(out: Path) -> None:
    ways = [
        ExecutionMode(code="fast", duration_wd=2, demands=uses("st", 2)),
        ExecutionMode(code="slow", duration_wd=6, demands=uses("st")),
    ]
    prog = program(
        [
            task("by skill", 3, demands=[*needs("tester", 5), *uses("Иванов", 2)]),
            task("two ways", 2, modes=ways),
        ],
        resources=[person("Иванов", ["tester"]), stand(capacity=2)],
        skills=["tester"],
    )
    result = exported(prog, out)
    assert result.task("by skill").bound == {"tester": "Иванов"}
    # A person asked for by name and for a skill is one assignment; the way chosen takes the whole stand.
    assert assigned(out) == {
        ("by skill", "Иванов", "0.70", "PT16H48M0S"),
        ("two ways", "st", "2.00", "PT32H0M0S"),
    }
    whole = {row["Name"]: (row["MaxUnits"], row.get("Notes")) for row in rows(out, "Resource")}
    assert whole == {"Иванов": ("1.00", "Компетенции: tester"), "st": ("2.00", None)}
    assert "Способ исполнения: fast." in tasks_by_name(out)["two ways"]["Notes"]


def test_names_ms_project_refuses(out: Path) -> None:
    stands = [
        stand("s1").model_copy(update={"name": "Стенд [А]; вибро, 5 т"}),
        stand("s2").model_copy(update={"name": "Печь"}),
        stand("s3").model_copy(update={"name": "печь"}),
    ]
    exported(program([task("a", 1, demands=uses("s1"))], resources=stands), out)
    # No brackets and no list separators; two resources of one name would be one after an import.
    assert [row["Name"] for row in rows(out, "Resource")] == ["Стенд (А) вибро 5 т", "Печь (s2)", "печь (s3)"]


# ---------- calendars ----------


def test_holidays_leave_and_repairs_come_back(out: Path) -> None:
    def away(who: str, first: int, last: int, why: ExceptionReason, units: int = 0) -> CapacityException:
        days = date(2026, 11, first), date(2026, 11, last)
        return CapacityException(
            resource_id=who, start=days[0], end=days[1], units_available=units, reason=why
        )

    prog = program(
        [task("a", 3, demands=[*uses("Иванов", 10), *uses("st", 1)])],
        resources=[person("Иванов"), stand(capacity=4)],
        calendar=CalendarBase.RU_PRODUCTION,
        capacity_exceptions=[
            away("Иванов", 9, 13, ExceptionReason.VACATION),
            away("Иванов", 16, 17, ExceptionReason.VACATION),  # the weekend between does not part them
            away("Иванов", 24, 25, ExceptionReason.OTHER, 5),
            away("st", 5, 6, ExceptionReason.MAINTENANCE),
            away("st", 9, 9, ExceptionReason.BOOKED_EXTERNAL),
            away("st", 12, 20, ExceptionReason.BOOKED_EXTERNAL, 2),
        ],
    )
    exported(prog, out)
    calendars = {row["Name"]: row for row in rows(out, "Calendar")}
    leave = calendars["Иванов"]["Exceptions"][0]["Exception"]
    assert [(row["Name"], row["Occurrences"]) for row in leave] == [("отпуск", "9")]
    named = calendars["Производственный календарь РФ"]["Exceptions"][0]["Exception"]
    holiday = {"FromDate": "2026-11-04T00:00:00", "ToDate": "2026-11-04T23:59:00"}
    assert holiday in [row["TimePeriod"][0] for row in named if row["DayWorking"] == "0"]

    report = ImportReport()
    again, merged = merge_projects([read_mspdi(out, code="p1", report=report)], program_id="p", name="p")
    names = {row.id: row.name for row in again.resources}
    assert {
        (names[row.resource_id], row.start.day, row.end.day, row.units_available, row.reason)
        for row in again.capacity_exceptions
    } == {
        ("Иванов", 9, 17, 0, ExceptionReason.VACATION),
        ("Иванов", 24, 25, 5, ExceptionReason.OTHER),
        ("st", 5, 6, 0, ExceptionReason.MAINTENANCE),
        ("st", 9, 9, 0, ExceptionReason.BOOKED_EXTERNAL),
        ("st", 12, 20, 20, ExceptionReason.OTHER),
    }
    theirs, ours = program_calendar(again), program_calendar(prog)
    days = [date(2026, 10, 5) + timedelta(days=shift) for shift in range(450)]
    assert [day for day in days if theirs.is_workday(day) != ours.is_workday(day)] == []


def test_every_week_of_the_program_and_of_a_resource(out: Path) -> None:
    prog = program([task("a", 5, demands=uses("st"))], resources=[stand()], calendar=CalendarBase.SEVEN_DAY)
    own = Calendar(id="own", base=CalendarBase.FIVE_DAY, extra_workdays=[date(2026, 10, 10)])
    kept = prog.resources[0].model_copy(update={"calendar_id": "own"})
    exported(prog.model_copy(update={"calendars": [*prog.calendars, own], "resources": [kept]}), out)
    calendars = {row["UID"]: row for row in rows(out, "Calendar")}
    assert [(row["Name"], row["BaseCalendarUID"]) for row in calendars.values()] == [
        *(("Семидневная неделя", "-1"), ("Пятидневная неделя", "-1")),
        ("st", "2"),
    ]
    week = [row["DayWorking"] for row in calendars["2"]["WeekDays"][0]["WeekDay"] if row["DayType"] != "0"]
    assert week == ["0", "1", "1", "1", "1", "1", "0"]  # from Sunday on
    saturday = rows(out, "Exception")[0]
    assert (saturday["DayWorking"], saturday["TimePeriod"][0]["FromDate"]) == ("1", "2026-10-10T00:00:00")
    assert ET.parse(out).getroot().findtext(f"{{{NS}}}MinutesPerWeek") == "3360"


# ---------- what MS Project has no field for ----------


def test_links_ms_project_cannot_hold_are_said_in_words(out: Path) -> None:
    prog = program(
        [task("a", 2), task("b", 6), task("c", 1), task("d", 0)],
        [
            dep("a", "b", "FS", 1, max_lag_wd=5),
            dep("a", "b", "SS", 1),
            dep("b", "c", "FS", -2),
            dep("b", "c", "SF", 0, max_lag_wd=0, hard=False),
            dep("c", "d", "FF", 0, max_lag_wd=0),
        ],
    )
    exported(prog, out)
    found = tasks_by_name(out)
    links = {
        name: [(link["Type"], link["LinkLag"], link["LagFormat"]) for link in row.get("PredecessorLink", [])]
        for name, row in found.items()
    }
    # Of two links between the same tasks MS Project has one; the one that binds the plan is kept.
    assert links["b"] == [("1", "4800", "7")]
    assert found["b"]["Notes"].splitlines() == [
        "Начать не позже чем через 5 р.д. после окончания «a».",
        "Начать не раньше чем через 1 р.д. после начала «a».",
    ]
    assert links["c"] == [("1", "-9600", "7")]
    assert found["c"]["Notes"].splitlines() == [
        "Желательно закончить не раньше начала «b».",
        "Желательно закончить не позже начала «b».",
    ]
    assert links["d"] == [("0", "0", "7")]
    assert found["d"]["Notes"] == "Закончить не позже окончания «c»."


def test_a_changeover_is_said_before_the_task_it_precedes(out: Path) -> None:
    states = [
        StandState(id=key, resource_id="st", code=code) for key, code in (("x", "ИЗД-1"), ("y", "ИЗД-2"))
    ]
    prog = program(
        [
            task("a", 1, stand_state_id="x", demands=uses("st")),
            task("b", 1, stand_state_id="y", demands=uses("st")),
        ],
        [dep("a", "b")],
        resources=[stand()],
        stand_states=states,
        changeovers=[Changeover(resource_id="st", from_state_id="x", to_state_id="y", duration_wd=3)],
    )
    result = exported(prog, out)
    assert result.task("b").start == date(2026, 10, 9)
    found = tasks_by_name(out)
    assert "Notes" not in found["a"]
    assert "Перед работой переналадка стенда «st»: 3 р.д., ИЗД-1 → ИЗД-2." in found["b"]["Notes"]


# ---------- the whole file ----------


def random_plans(seeds: range, *bases: CalendarBase) -> Iterator[tuple[int, OKRProgram, PlanResult]]:
    for seed in seeds:
        try:
            prog = random_program(seed)
            if bases and prog.calendars[0].base not in bases:
                continue
            result = plan(prog, SolveConfig(solver="greedy"))
        except (ValueError, NothingToPlan):
            continue
        if result.outcome.ok:
            yield seed, prog, result


def test_elements_stand_in_the_order_of_the_schema(out: Path) -> None:
    """MS Project refuses a file or loses a field when the elements of a row change places."""
    exported(program([task("a", 1)]), out)
    read_mpp(out, code="p1")  # starts Java
    from java.lang import Class

    order_of = Class.forName("jakarta.xml.bind.annotation.XmlType")
    name_of = Class.forName("jakarta.xml.bind.annotation.XmlElement")
    order: dict[str, list[str]] = {}

    def learn(kind: Any, path: str) -> None:
        said = kind.getAnnotation(order_of)
        if said is None:
            return
        tags = {}
        for field in kind.getDeclaredFields():
            element = field.getAnnotation(name_of)
            tags[str(field.getName())] = str(element.name()) if element is not None else str(field.getName())
        order[path] = [tags.get(str(name), str(name)) for name in said.propOrder()]
        for inner in kind.getDeclaredClasses():
            learn(inner, f"{path}/{inner.getSimpleName()}")

    learn(Class.forName("org.mpxj.mspdi.schema.Project"), "Project")
    seen: set[str] = set()

    def check(node: ET.Element, path: str) -> None:
        tags = [child.tag.removeprefix(f"{{{NS}}}") for child in node]
        if tags:
            seen.add(path)
            places = [order[path].index(tag) for tag in tags]
            assert places == sorted(places), (path, tags)
        for child, tag in zip(node, tags, strict=True):
            check(child, f"{path}/{tag}")

    for _, prog, result in random_plans(range(1, 40)):
        write_plan_mspdi(prog, result, out)
        check(ET.parse(out).getroot(), "Project")
    assert {path.rsplit("/", 1)[-1] for path in seen} >= {
        *("Task", "Baseline", "PredecessorLink", "Resource", "AvailabilityPeriod", "Assignment"),
        *("Calendar", "WeekDay", "WorkingTime", "Exception", "TimePeriod", "ExtendedAttribute"),
    }


def test_random_plans_read_back_without_a_conflict(out: Path) -> None:
    """The import finds the plan where it was, and at its dates every link and every resource holds."""
    seen = 0
    for seed, prog, result in random_plans(range(100, 400), CalendarBase.RU_PRODUCTION):
        write_plan_mspdi(prog, result, out)
        project = read_mspdi(out, code="X", report=ImportReport())
        again, _ = merge_projects([project], program_id="p", name="p")
        found = {row.name: row for row in again.tasks}
        assert found.keys() == {row.name for row in result.tasks}
        for row in result.tasks:
            back = found[row.name]
            assert (back.status, back.planned_start, back.planned_finish) == (
                row.status,
                row.start,
                row.finish,
            )
            assert (back.baseline_start, back.baseline_finish) == (row.reference_start, row.reference_finish)
            assert row.status is not TaskStatus.PLANNED or back.duration_wd == row.end_index - row.start_index
        # The plan itself is what is judged, not the approved dates it is compared with.
        judged = {"baseline_start": None, "baseline_finish": None}
        bare = [row.model_copy(update=judged) for row in again.tasks]
        begun = {row.id for row in bare if row.status is not TaskStatus.PLANNED}
        broken = [
            item
            for item in analyze(again.model_copy(update={"tasks": bare})).conflicts
            # A link into work under way is history: no plan can keep it.
            if not (item.kind is ConflictKind.LINK_BROKEN and item.tasks[1] in begun)
        ]
        assert not broken, (seed, [item.message for item in broken])
        seen += 1
    assert seen >= 30
