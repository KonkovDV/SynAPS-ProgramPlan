"""Values an importer had to round are recorded as losses; whole values are not."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from pathlib import Path

import pytest

from synaps_programplan.io.imported import ImportedProject, ImportReport
from synaps_programplan.io.mspdi import read_mspdi
from synaps_programplan.io.xer import read_xer
from synaps_programplan.merge import merge_projects
from tests import msproject_file, xer_file

Read = Callable[..., tuple[ImportedProject, list[tuple[str, str]]]]


def _codes(report: ImportReport) -> list[tuple[str, str]]:
    # What the reader says of every Primavera file is not about a task.
    return [(item.code, item.action) for item in report.losses if item.code != "BASELINE_NOT_IN_FILE"]


@pytest.fixture
def xer(tmp_path: Path) -> Read:
    """The project of a Primavera file with one task and what its import lost."""

    def _read(hours: float = 40, **more: object) -> tuple[ImportedProject, list[tuple[str, str]]]:
        path, report = tmp_path / "okr.xer", ImportReport()
        path.write_text(xer_file.plan([xer_file.task(1, hours, **more)]), encoding="cp1251")
        (project,), _ = read_xer(path, report=report)
        return project, _codes(report)

    return _read


def test_a_whole_rounding_is_not_a_loss() -> None:
    report = ImportReport()
    report.rounded(2.0, 2, label="длительность", object_id="t")
    assert report.losses == []


def test_a_fractional_rounding_is_an_approximated_loss() -> None:
    report = ImportReport()
    report.rounded(2.5, 2, label="длительность", object_id="t")
    assert _codes(report) == [("DURATION_ROUNDED", "approximated")]


def test_xer_duration_of_two_and_a_half_days_is_reported(xer: Read) -> None:
    project, codes = xer(20)
    assert project.tasks[0].duration_wd == 2
    assert codes == [("DURATION_ROUNDED", "approximated")]


def test_xer_remaining_is_unknown_when_the_field_is_empty(xer: Read) -> None:
    project, _ = xer(status_code="TK_Active", act_start_date="2026-10-05 08:00", remain_drtn_hr_cnt="")
    assert project.tasks[0].actual_start == date(2026, 10, 5)
    assert project.tasks[0].remaining_wd is None


def test_xer_finish_on_is_held_to_the_day_and_silent(xer: Read) -> None:
    """It used to become "no later" with a loss; now the start is bound as well."""
    project, codes = xer(cstr_type="CS_MEO", cstr_date="2026-12-01 00:00")
    assert codes == []
    program, _ = merge_projects([project], program_id="p", name="п")
    # Five days that end on Tuesday 1 December begin on Wednesday 25 November.
    assert program.tasks[0].earliest_start == date(2026, 11, 25)
    assert program.tasks[0].latest_finish == date(2026, 12, 1)


def test_xer_finish_on_or_before_is_exact_and_silent(xer: Read) -> None:
    project, codes = xer(cstr_type="CS_MEOB", cstr_date="2026-12-01 00:00")
    assert project.tasks[0].latest_finish == date(2026, 12, 1)
    assert codes == []


def test_mspdi_duration_of_two_and_a_half_days_is_reported(tmp_path: Path) -> None:
    path, report = tmp_path / "okr.xml", ImportReport()
    row = msproject_file.task(7, 1, "2026-10-05", "2026-10-07", 20)
    path.write_text(msproject_file.plan([row]), encoding="utf-8")
    project = read_mspdi(path, code="p", report=report)
    assert project.tasks[0].duration_wd == 2
    assert _codes(report) == [("DURATION_ROUNDED", "approximated")]
