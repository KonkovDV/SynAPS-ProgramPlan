"""Excel copy of an accepted plan: same gate as MS Project, dates as in the plan, text stays text."""

from __future__ import annotations

import zipfile
from datetime import date, datetime
from pathlib import Path

from openpyxl import load_workbook

from synaps_programplan.cli import main
from synaps_programplan.io import load_plan, load_program, save_plan, save_program
from synaps_programplan.io.excel import read_excel, write_excel
from synaps_programplan.io.plan_excel import write_plan_excel
from synaps_programplan.planner import SolveConfig, plan
from tests.conftest import dep, needs, person, program, stand, task, uses
from tests.test_cli import _solve

FORMULA_NAME = '=HYPERLINK("http://example.invalid","открыть")'


def _day(value: object) -> date:
    assert isinstance(value, datetime | date)
    return value.date() if isinstance(value, datetime) else value


def _records(sheet) -> list[dict[str, object]]:
    rows = list(sheet.iter_rows(values_only=True))
    header = rows[0]
    return [dict(zip(header, values, strict=True)) for values in rows[1:]]


def test_xlsx_export_carries_the_accepted_dates_and_the_verdict(tmp_path: Path) -> None:
    program_path, plan_path, code = _solve(tmp_path, None)
    assert code == 0
    out = tmp_path / "plan.xlsx"
    assert main(["export", str(program_path), str(plan_path), "--out", str(out)]) == 0
    accepted = load_plan(plan_path)
    book = load_workbook(out)
    assert book.sheetnames[0] == "План" and "Сведения" in book.sheetnames
    rows = {row["Код работы"]: row for row in _records(book["План"])}
    assert set(rows) == {row.task_id for row in accepted.tasks}
    for planned in accepted.tasks:
        row = rows[planned.task_id]
        assert _day(row["Начало"]) == planned.start
        assert _day(row["Окончание"]) == planned.finish
        assert row["Длительность, р.д."] == planned.duration_wd
        assert row["Ресурсы"] == "st"
    assert book["План"]["H2"].number_format == "DD.MM.YYYY"
    assert "Plan" in book["План"].tables
    about = {row["Показатель"]: row["Значение"] for row in _records(book["Сведения"])}
    assert about["plan_hash"] == accepted.evidence["plan_hash"]
    assert str(about["Вердикт"]).startswith(accepted.outcome.claim.value)
    assert about["Жёстких нарушений по независимой проверке"] == 0


def test_xlsx_export_refuses_a_rejected_or_rewritten_plan(tmp_path: Path) -> None:
    program_path, plan_path, code = _solve(tmp_path, date(2026, 10, 7))
    assert code == 1
    out = tmp_path / "plan.xlsx"
    assert main(["export", str(program_path), str(plan_path), "--out", str(out)]) == 1
    assert not out.exists()
    program_path, plan_path, code = _solve(tmp_path, None)
    assert code == 0
    rewritten = load_plan(plan_path)
    rewritten.evidence["plan_hash"] = "0" * 64
    save_plan(rewritten, plan_path)
    assert main(["export", str(program_path), str(plan_path), "--out", str(out)]) == 1
    assert not out.exists()


def test_export_names_the_formats_it_writes(tmp_path: Path) -> None:
    program_path, plan_path, code = _solve(tmp_path, None)
    assert code == 0
    out = tmp_path / "plan.csv"
    assert main(["export", str(program_path), str(plan_path), "--out", str(out)]) == 2
    assert not out.exists()


def test_imported_text_never_becomes_a_formula(tmp_path: Path) -> None:
    prog = program(
        [
            task("a", 3, demands=uses("st") + needs("design")).model_copy(update={"name": FORMULA_NAME}),
            task("m", 0).model_copy(update={"name": "@SUM(1)"}),
        ],
        [dep("a", "m")],
        resources=[stand(), person("ivanov", ["design"]).model_copy(update={"name": "-1+2"})],
        skills=["design"],
    )
    result = plan(prog, SolveConfig(time_limit_s=10))
    assert result.outcome.ok
    out = tmp_path / "plan.xlsx"
    write_plan_excel(prog, result, out)
    source = tmp_path / "program.xlsx"
    write_excel(prog, source)
    for path in (out, source):
        with zipfile.ZipFile(path) as archive:
            sheets = [name for name in archive.namelist() if name.startswith("xl/worksheets/sheet")]
            assert sheets and not any(b"<f>" in archive.read(name) for name in sheets)
    names = {row["Код работы"]: row for row in _records(load_workbook(out)["План"])}
    assert names["a"]["Работа"] == FORMULA_NAME and names["m"]["Работа"] == "@SUM(1)"
    assert names["a"]["Ресурсы"] == "st; -1+2"
    cell = next(c for c in load_workbook(out)["План"]["F"] if c.value == FORMULA_NAME)
    assert cell.data_type == "s" and cell.quotePrefix
    assert read_excel(source).task("a").name == FORMULA_NAME


def test_xlsx_lists_milestones_load_and_notes(tmp_path: Path) -> None:
    prog = program(
        [
            task("a", 5, demands=uses("st")),
            task("b", 5, demands=uses("st"), due_date=date(2026, 10, 9)),
            task("m", 0, due_date=date(2026, 10, 30)),
        ],
        [dep("a", "m"), dep("b", "m")],
        resources=[stand()],
    )
    result = plan(prog, SolveConfig(time_limit_s=10))
    assert result.outcome.ok
    save_program(prog, tmp_path / "program.json")
    out = tmp_path / "plan.xlsx"
    write_plan_excel(load_program(tmp_path / "program.json"), result, out)
    book = load_workbook(out)
    milestones = {row["Код"]: row for row in _records(book["Вехи"])}
    assert set(milestones) == {"b", "m"}
    assert milestones["m"]["Вид срока"] == "плановый"
    late = [row for row in milestones.values() if row["Опоздание, р.д."]]
    assert len(late) == (result.kpi.late_count if result.kpi else 0)
    load = _records(book["Загрузка"])
    assert [row["Ресурс"] for row in load] == ["ST"] and load[0]["Вид"] == "стенд"
    if result.kpi and result.kpi.late_count:
        assert any(row["Код"] == "DUE_MISSED" for row in _records(book["Замечания"]))
