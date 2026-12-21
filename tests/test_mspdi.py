from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from synaps_programplan.io.mspdi import ImportReport, read_mspdi, write_plan_mspdi
from synaps_programplan.merge import merge_projects
from synaps_programplan.model import DependencyType, TaskKind, TaskStatus
from synaps_programplan.planner import SolveConfig, plan

_XML = """<?xml version="1.0" encoding="UTF-8"?>
<Project xmlns="http://schemas.microsoft.com/project">
  <Name>Demo</Name><Title>ОКР «Изделие»</Title>
  <MinutesPerDay>480</MinutesPerDay>
  <StartDate>2026-10-05T08:00:00</StartDate>
  <FinishDate>2026-10-30T18:00:00</FinishDate>
  <Tasks>
    <Task><UID>0</UID><Name>root</Name><Summary>1</Summary><OutlineLevel>0</OutlineLevel></Task>
    <Task><UID>1</UID><Name>Этап</Name><Summary>1</Summary><OutlineLevel>1</OutlineLevel>
      <Start>2026-10-05T08:00:00</Start><Finish>2026-10-09T17:00:00</Finish></Task>
    <Task><UID>2</UID><Name>Работа</Name><Summary>0</Summary><OutlineLevel>2</OutlineLevel>
      <Start>2026-10-05T08:00:00</Start><Finish>2026-10-07T17:00:00</Finish>
      <Duration>PT24H0M0S</Duration><Milestone>0</Milestone></Task>
    <Task><UID>3</UID><Name>Веха</Name><Summary>0</Summary><OutlineLevel>2</OutlineLevel>
      <Milestone>1</Milestone><Duration>PT0H0M0S</Duration>
      <Start>2026-10-07T17:00:00</Start><Finish>2026-10-07T17:00:00</Finish>
      <Deadline>2026-10-15T17:00:00</Deadline>
      <PredecessorLink><PredecessorUID>2</PredecessorUID><Type>1</Type>
        <LinkLag>0</LinkLag><LagFormat>7</LagFormat></PredecessorLink></Task>
  </Tasks>
  <Resources>
    <Resource><UID>0</UID><Name>Unassigned</Name><Type>1</Type></Resource>
    <Resource><UID>1</UID><Name>Иванов</Name><Type>1</Type><MaxUnits>1</MaxUnits></Resource>
  </Resources>
  <Assignments>
    <Assignment><TaskUID>2</TaskUID><ResourceUID>1</ResourceUID><Units>1</Units></Assignment>
  </Assignments>
</Project>
"""


def test_mspdi_import_and_merge(tmp_path: Path) -> None:
    path = tmp_path / "okr.xml"
    path.write_text(_XML, encoding="utf-8")
    report = ImportReport()
    imported = read_mspdi(path, code="okr1", report=report)
    assert imported.name == "ОКР «Изделие»"
    work = next(t for t in imported.tasks if t.name == "Работа")
    milestone = next(t for t in imported.tasks if t.name == "Веха")
    assert work.duration_wd == 3
    assert work.demands[0].units == 10
    assert milestone.kind is TaskKind.MILESTONE
    assert milestone.deadline == date(2026, 10, 15)
    link = imported.dependencies[0]
    assert link.src_task_id == "okr1.2" and link.dst_task_id == "okr1.3"
    assert link.type is DependencyType.FS
    assert report.notes == []
    program, merge = merge_projects([imported], program_id="p", name="Программа")
    assert merge.capacity_conflicts == []
    assert {r.name for r in program.resources} == {"Иванов"}
    assert program.program.status_date == date(2026, 10, 5)


def test_export_roundtrip_keeps_dates_links_deadline_and_resource(tmp_path: Path) -> None:
    from tests.conftest import dep, program, stand, task, uses

    prog = program(
        [task("a", 3, deadline=date(2026, 11, 2), demands=uses("st")), task("b", 2)],
        [dep("a", "b", "FS", 2)],
        resources=[stand()],
    )
    result = plan(prog, SolveConfig(time_limit_s=10))
    assert result.outcome.ok
    out = tmp_path / "plan.xml"
    write_plan_mspdi(prog, result, out)
    imported = read_mspdi(out, code="p1", report=ImportReport())
    by_name = {item.name: item for item in imported.tasks}
    assert by_name["a"].duration_wd == 3 and by_name["b"].duration_wd == 2
    assert by_name["a"].planned_start == result.task("a").start
    assert by_name["b"].planned_finish == result.task("b").finish
    assert by_name["a"].deadline == date(2026, 11, 2)
    assert by_name["a"].demands[0].units == 1
    link = imported.dependencies[0]
    assert link.type is DependencyType.FS and link.lag_wd == 2
    assert str(result.evidence.get("plan_hash")) in out.read_text(encoding="utf-8")


def test_export_writes_baseline_zero(tmp_path: Path) -> None:
    from tests.conftest import program, task

    prog = program([task("a", 3, planned_start=date(2026, 10, 5), planned_finish=date(2026, 10, 7))])
    result = plan(prog, SolveConfig(time_limit_s=10))
    assert result.outcome.ok and result.task("a").reference_start is not None
    out = tmp_path / "plan.xml"
    write_plan_mspdi(prog, result, out)
    imported = read_mspdi(out, code="p1", report=ImportReport())
    row = imported.tasks[0]
    assert row.baseline_start == result.task("a").reference_start
    assert row.baseline_finish == result.task("a").reference_finish


def test_exported_plan_imports_back_as_a_program(tmp_path: Path) -> None:
    from synaps_programplan.merge import merge_projects
    from tests.conftest import program, task

    prog = program([task("a", 3, planned_start=date(2026, 10, 5), planned_finish=date(2026, 10, 7))])
    result = plan(prog, SolveConfig(time_limit_s=10))
    assert result.outcome.ok
    out = tmp_path / "plan.xml"
    write_plan_mspdi(prog, result, out)
    project = read_mspdi(out, code="p1", report=ImportReport())
    loaded, _merge = merge_projects([project], program_id="prog", name="test")
    assert loaded.program.horizon_start <= loaded.program.status_date <= loaded.program.horizon_end


def test_plan_roundtrip_mspdi(tmp_path: Path) -> None:
    from tests.conftest import dep, program, task

    prog = program([task("a", 2), task("m", 0)], [dep("a", "m")])
    result = plan(prog, SolveConfig(time_limit_s=10))
    assert result.outcome.ok
    out = tmp_path / "plan.xml"
    write_plan_mspdi(prog, result, out)
    text = out.read_text(encoding="utf-8")
    assert "PredecessorUID" in text
    assert result.task("a").status is not TaskStatus.DONE


_WITH_FACTS = """<?xml version="1.0" encoding="UTF-8"?>
<Project xmlns="http://schemas.microsoft.com/project">
<Name>OKR</Name><StartDate>2026-10-05T08:00:00</StartDate><FinishDate>2026-12-30T17:00:00</FinishDate>{status}
<Tasks>
<Task><UID>1</UID><Name>Design</Name><OutlineLevel>1</OutlineLevel>
<Start>2026-10-05T08:00:00</Start><Finish>2026-10-16T17:00:00</Finish><Duration>PT80H0M0S</Duration>
<PercentComplete>100</PercentComplete><ActualStart>2026-10-05T08:00:00</ActualStart>
<ActualFinish>2026-10-16T17:00:00</ActualFinish></Task>
<Task><UID>2</UID><Name>Build</Name><OutlineLevel>1</OutlineLevel>
<Start>2026-10-19T08:00:00</Start><Finish>2026-10-30T17:00:00</Finish><Duration>PT80H0M0S</Duration>
<PercentComplete>0</PercentComplete>
<PredecessorLink><PredecessorUID>1</PredecessorUID><Type>1</Type><LinkLag>0</LinkLag></PredecessorLink></Task>
</Tasks><Resources/><Assignments/></Project>"""


def _imported(tmp_path: Path, status: str = ""):
    path = tmp_path / "okr.xml"
    path.write_text(_WITH_FACTS.format(status=status), encoding="utf-8")
    return read_mspdi(path, code="okr1", report=ImportReport())


def test_a_plan_with_finished_work_and_no_status_date_is_planned_from_the_day_after(tmp_path: Path) -> None:
    """MS Project writes StatusDate only when the planner has set one."""
    merged, report = merge_projects([_imported(tmp_path)], program_id="p", name="P")
    assert merged.program.status_date == date(2026, 10, 17)
    assert [item.code for item in report.losses] == ["STATUS_DATE_ASSUMED"]
    assert "okr1.1 закончена 16.10.2026" in report.notes[0] and "--status-date" in report.notes[0]
    result = plan(merged, SolveConfig(time_limit_s=10))
    assert result.outcome.ok
    assert result.task("okr1.2").start == date(2026, 10, 19)


def test_a_fact_after_the_stated_status_date_names_the_task_and_the_option(tmp_path: Path) -> None:
    stale = _imported(tmp_path, "<StatusDate>2026-10-14T17:00:00</StatusDate>")
    with pytest.raises(ValueError, match=r"14\.10\.2026: okr1\.1 закончена 16\.10\.2026.*--status-date"):
        merge_projects([stale], program_id="p", name="P")
    merged, report = merge_projects([stale], program_id="p", name="P", status_date=date(2026, 10, 19))
    assert merged.program.status_date == date(2026, 10, 19)
    assert report.losses == []


def test_a_program_may_be_merged_before_its_first_plan_starts(tmp_path: Path) -> None:
    path = tmp_path / "okr.xml"
    path.write_text(_XML, encoding="utf-8")
    imported = read_mspdi(path, code="okr1", report=ImportReport())
    merged, _ = merge_projects([imported], program_id="p", name="P", status_date=date(2026, 9, 1))
    assert merged.program.horizon_start == merged.program.status_date == date(2026, 9, 1)
