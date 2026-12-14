"""Readiness levels of critical elements: marks, dates, reserve and the order of levels."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from openpyxl import load_workbook
from pydantic import ValidationError

from synaps_programplan.conflicts import analyze
from synaps_programplan.evidence import fingerprint
from synaps_programplan.io.excel import read_excel, write_excel
from synaps_programplan.io.plan_excel import write_plan_excel
from synaps_programplan.model import OKRProgram
from synaps_programplan.planner import SolveConfig, plan
from synaps_programplan.readiness import readiness_map, unlinked_levels
from synaps_programplan.report import report_data
from synaps_programplan.result import Severity
from tests.conftest import dep, program, stand, task, uses

BLADE = "Рабочая лопатка ТВД"


def _marked(task_id: str, duration: int, level: int, **extra: object):
    return task(task_id, duration, critical_element=BLADE, trl_level=level, **extra)


def test_map_gives_the_date_target_and_reserve_of_each_level() -> None:
    prog = program(
        [
            task("design", 5, demands=uses("st")),
            _marked("bench", 10, 4, demands=uses("st")),
            _marked("m4", 0, 4, due_date=date(2026, 11, 6)),
            _marked("engine", 5, 5, demands=uses("st"), deadline=date(2026, 12, 31)),
        ],
        [dep("design", "bench"), dep("bench", "m4"), dep("m4", "engine")],
        resources=[stand()],
    )
    assert unlinked_levels(prog) == []
    result = plan(prog, SolveConfig(time_limit_s=10))
    assert result.outcome.ok
    steps = readiness_map(prog, result)
    assert [(s.element, s.level) for s in steps] == [(BLADE, 4), (BLADE, 5)]
    four, five = steps
    assert four.reached == max(result.task("bench").finish, result.task("m4").finish)
    assert four.task_ids == ("bench", "m4") and four.target == date(2026, 11, 6) and not four.hard
    assert four.margin_wd == 10 and not four.out_of_order
    assert five.reached == result.task("engine").finish and five.hard and five.margin_wd > 0
    assert not [v for v in result.violations if v.code == "READINESS_ORDER"]


def test_the_planned_date_shows_a_level_late_while_the_deadline_holds() -> None:
    prog = program(
        [
            _marked(
                "bench",
                10,
                4,
                demands=uses("st"),
                due_date=date(2026, 10, 9),
                deadline=date(2026, 10, 30),
            )
        ],
        resources=[stand()],
    )
    result = plan(prog, SolveConfig(time_limit_s=10))
    assert result.outcome.ok
    (step,) = readiness_map(prog, result)
    assert result.task("bench").finish == date(2026, 10, 16)
    assert (step.target, step.hard, step.margin_wd) == (date(2026, 10, 9), False, -5)


def test_a_level_ahead_of_a_lower_one_is_a_warning_and_a_data_issue(tmp_path: Path) -> None:
    prog = program(
        [
            _marked("long_test", 20, 4, demands=uses("st1")),
            _marked("short_test", 3, 5, demands=uses("st2")),
        ],
        resources=[stand("st1"), stand("st2")],
    )
    assert unlinked_levels(prog) == [(BLADE, 4, 5, ["short_test"])]
    issues = {item.code for item in analyze(prog).quality}
    assert "READINESS_UNLINKED" in issues
    result = plan(prog, SolveConfig(time_limit_s=10))
    assert result.outcome.ok, "the order of levels is the planner's to set; it does not reject a plan"
    warnings = [v for v in result.violations if v.code == "READINESS_ORDER"]
    assert len(warnings) == 1 and warnings[0].severity is Severity.WARNING
    assert set(warnings[0].task_ids) == {"long_test", "short_test"}
    assert [s.out_of_order for s in readiness_map(prog, result)] == [False, True]
    payload = report_data(prog, [result], analysis=None)
    assert [row["level"] for row in payload["scenarios"][0]["readiness"]] == [4, 5]
    out = tmp_path / "plan.xlsx"
    write_plan_excel(prog, result, out)
    sheet = load_workbook(out)["Готовность КЭ"]
    rows = list(sheet.iter_rows(min_row=2, values_only=True))
    assert [(row[0], row[1], row[6]) for row in rows] == [
        (BLADE, 4, "по порядку"),
        (BLADE, 5, "раньше нижнего уровня"),
    ]


def test_a_level_needs_an_element() -> None:
    with pytest.raises(ValidationError, match="without a critical element"):
        task("a", 3, trl_level=4)
    with pytest.raises(ValidationError):
        task("a", 3, critical_element=BLADE, trl_level=10)


def test_marks_leave_old_programs_and_their_hash_as_they_were(tmp_path: Path) -> None:
    plain = program([task("a", 3), task("m", 0)], [dep("a", "m")])
    dumped = plain.model_dump(mode="json")["tasks"][0]
    assert "critical_element" not in dumped and "trl_level" not in dumped
    marked = program([_marked("a", 3, 4), task("m", 0)], [dep("a", "m")])
    assert fingerprint(marked) != fingerprint(plain)
    path = tmp_path / "program.xlsx"
    write_excel(marked, path)
    loaded = read_excel(path)
    assert (loaded.task("a").critical_element, loaded.task("a").trl_level) == (BLADE, 4)
    assert loaded.task("m").critical_element is None
    write_excel(plain, path)
    assert fingerprint(read_excel(path).tasks) == fingerprint(plain.tasks)


def test_the_example_in_the_docs_shows_the_levels_a_shared_stand_makes_late() -> None:
    path = Path(__file__).resolve().parents[1] / "docs" / "examples" / "readiness.json"
    prog = OKRProgram.model_validate_json(path.read_text(encoding="utf-8"))
    assert unlinked_levels(prog) == []
    result = plan(prog, SolveConfig(time_limit_s=10))
    assert result.outcome.ok
    steps = readiness_map(prog, result)
    assert [(s.element, s.level) for s in steps] == [
        ("Камера сгорания", 3),
        ("Камера сгорания", 4),
        ("Камера сгорания", 5),
        ("Рабочая лопатка ТВД", 3),
        ("Рабочая лопатка ТВД", 4),
        ("Рабочая лопатка ТВД", 5),
    ]
    late = {(s.element, s.level) for s in steps if s.margin_wd is not None and s.margin_wd < 0}
    assert late == {("Камера сгорания", 5), ("Рабочая лопатка ТВД", 4)}
    assert not any(s.out_of_order for s in steps)
