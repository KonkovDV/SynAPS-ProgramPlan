from __future__ import annotations

import csv
import json
import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from scripts import anonymize_program
from scripts.anonymize_program import anonymize, main

from synaps_programplan.model import (
    Baseline,
    BaselineDates,
    Calendar,
    CalendarBase,
    CapacityException,
    Changeover,
    DependencySource,
    ExceptionReason,
    ExecutionMode,
    FreezePolicy,
    OKRProgram,
    Product,
    ProductConfiguration,
    Program,
    Project,
    Provenance,
    ProvenanceKind,
    Resource,
    ResourceKind,
    RiskDriver,
    Skill,
    StandState,
    Task,
    TaskKind,
    TaskStatus,
    WBSNode,
)
from synaps_programplan.model import TestArticle as Prototype
from synaps_programplan.planner import SolveConfig, plan
from tests.conftest import START, dep, needs, program, task, uses


def test_names_disappear_and_every_date_moves_by_the_same_number(tmp_path: Path) -> None:
    secret = "Секретное изделие"
    row = task("a", 5, planned_start=date(2026, 10, 5), planned_finish=date(2026, 10, 9))
    prog = program([row.model_copy(update={"name": secret})])
    source = tmp_path / "program.json"
    target = tmp_path / "out.json"
    source.write_text(prog.model_dump_json(), encoding="utf-8")
    assert main([str(source), "--shift-days", "100", "--out", str(target)]) == 0
    text = target.read_text(encoding="utf-8")
    assert secret not in text
    payload = json.loads(text)
    assert payload["tasks"][0]["duration_wd"] == 5
    assert payload["tasks"][0]["planned_start"] == "2027-01-13"
    again = anonymize(json.loads(source.read_text(encoding="utf-8")), 100)
    assert again["tasks"][0]["name"] == payload["tasks"][0]["name"]
    shifted = date.fromisoformat(payload["program"]["horizon_start"])
    original = date.fromisoformat(json.loads(source.read_text(encoding="utf-8"))["program"]["horizon_start"])
    assert shifted - original == timedelta(days=100)


# ---------- every identifier and every text, in a program that uses every part of the model ----------


def _secret_program() -> OKRProgram:
    """A program whose every identifier and text carries the word SECRET or СЕКРЕТ."""
    weld, stand_id, engine, person = (
        "SECRET-skill-weld",
        "SECRET-res-stand",
        "SECRET-res-engine",
        "SECRET-ivanov",
    )
    hot, cold, product, configuration = "SECRET-state-hot", "SECRET-state-cold", "SECRET-prod", "SECRET-cfg"
    first, second = "SECRET-proj-alpha", "SECRET-proj-beta"
    attributes = {
        "СЕКРЕТ договор": "СЕКРЕТ № 17/2-сс",
        "SECRET signed": "2026-09-01",
        "amount": 12345,
        "nested": {"SECRET key": ["SECRET item", 7, True, None]},
    }

    def job(task_id: str, duration: int, project: str = first, **extra: object) -> Task:
        kind = TaskKind.MILESTONE if duration == 0 else TaskKind.WORK
        name = f"СЕКРЕТ работа {task_id}"
        return Task(id=task_id, project_id=project, name=name, duration_wd=duration, kind=kind, **extra)

    tasks = [
        job(
            "SECRET-t-design",
            5,
            wbs_id="SECRET-wbs-leaf",
            demands=needs(weld, 5),
            okr_stage="СЕКРЕТ Государственные испытания",
            deliverable="СЕКРЕТ ТУ 1-2345-2027",
            acceptance_doc="СЕКРЕТ Акт ГИ № 17",
            critical_element="СЕКРЕТ камера сгорания",
            trl_level=4,
            earliest_start=START,
            due_date=date(2026, 11, 20),
            planned_start=START,
            planned_finish=date(2026, 10, 9),
            baseline_start=START,
            baseline_finish=date(2026, 10, 9),
            domain_attributes=attributes,
        ),
        job("SECRET-t-hot", 3, demands=uses(stand_id), stand_state_id=hot, product_id=product),
        job("SECRET-t-cold", 2, demands=uses(stand_id), stand_state_id=cold, configuration_id=configuration),
        job(
            "SECRET-t-engine",
            2,
            modes=[
                ExecutionMode(code="SECRET-fast", duration_wd=2, demands=uses(engine)),
                ExecutionMode(code="SECRET-slow", duration_wd=4, demands=uses(engine)),
            ],
            test_article_id="SECRET-article",
            product_id=product,
            configuration_id=configuration,
        ),
        job(
            "SECRET-t-started",
            4,
            second,
            demands=uses(person, 5),
            status=TaskStatus.IN_PROGRESS,
            actual_start=START,
            remaining_wd=3,
            percent_complete=25,
        ),
        job("SECRET-m-ready", 0, deadline=date(2027, 3, 31)),
    ]
    links = [
        dep("SECRET-t-design", "SECRET-t-hot"),
        dep("SECRET-t-hot", "SECRET-t-cold", "SS", 1, max_lag_wd=30),
        dep("SECRET-t-engine", "SECRET-m-ready", "FF"),
        dep("SECRET-t-cold", "SECRET-m-ready"),
        dep("SECRET-t-started", "SECRET-m-ready", source=DependencySource.CROSS_PROJECT),
    ]
    resources = [
        Resource(
            id=stand_id, kind=ResourceKind.STAND, code="СЕКРЕТ-СТ", name="СЕКРЕТ стенд", capacity_units=1
        ),
        Resource(
            id=engine,
            kind=ResourceKind.EQUIPMENT,
            code="СЕКРЕТ-ДВ",
            name="СЕКРЕТ двигатель",
            capacity_units=1,
            org_unit="СЕКРЕТ цех 7",
        ),
        Resource(
            id=person,
            kind=ResourceKind.PERSON,
            code="СЕКРЕТ-ИИ",
            name="СЕКРЕТ Иванов И. И.",
            capacity_units=10,
            calendar_id="SECRET-cal-shift",
            skills=[weld],
            org_unit="СЕКРЕТ отдел 12",
        ),
        Resource(
            id="SECRET-welder",
            kind=ResourceKind.PERSON,
            code="СЕКРЕТ-СВ",
            name="СЕКРЕТ сварщик",
            capacity_units=10,
            skills=[weld],
        ),
    ]
    return OKRProgram(
        program=Program(
            id="SECRET-program",
            name="СЕКРЕТ программа изделия 117",
            calendar_id="SECRET-cal-main",
            horizon_start=START,
            horizon_end=date(2027, 12, 31),
            status_date=START,
            control_dates=[date(2027, 6, 30)],
        ),
        calendars=[
            Calendar(id="SECRET-cal-main", base=CalendarBase.FIVE_DAY, extra_holidays=[date(2026, 11, 4)]),
            Calendar(id="SECRET-cal-shift", base=CalendarBase.FIVE_DAY, extra_workdays=[date(2026, 10, 10)]),
        ],
        projects=[
            Project(
                id=first,
                code="СЕКРЕТ-01",
                name="СЕКРЕТ ОКР «Изделие»",
                customer="СЕКРЕТ в/ч 12345",
                enterprise="СЕКРЕТ ПАО «Завод»",
                due_date=date(2027, 6, 30),
                domain_attributes=attributes,
            ),
            Project(id=second, code="СЕКРЕТ-02", name="СЕКРЕТ ОКР «Узел»", enterprise="СЕКРЕТ ПАО «Завод»"),
        ],
        wbs=[
            WBSNode(
                id="SECRET-wbs-root", project_id=first, code="СЕКРЕТ 1", name="СЕКРЕТ этап", kind="STAGE"
            ),
            WBSNode(
                id="SECRET-wbs-leaf",
                project_id=first,
                parent_id="SECRET-wbs-root",
                code="СЕКРЕТ 1.1",
                name="СЕКРЕТ пакет",
            ),
        ],
        tasks=tasks,
        dependencies=links,
        resources=resources,
        skills=[Skill(id=weld, code="СЕКРЕТ-С", name="СЕКРЕТ сварка")],
        products=[Product(id=product, project_id=first, code="СЕКРЕТ-117", name="СЕКРЕТ изделие")],
        configurations=[
            ProductConfiguration(id=configuration, product_id=product, code="СЕКРЕТ-Б", name="СЕКРЕТ база")
        ],
        articles=[
            Prototype(
                id="SECRET-article",
                configuration_id=configuration,
                code="СЕКРЕТ-О1",
                name="СЕКРЕТ опытный образец",
                resource_id=engine,
            )
        ],
        stand_states=[
            StandState(id=hot, resource_id=stand_id, code="СЕКРЕТ горячий", configuration_id=configuration),
            StandState(id=cold, resource_id=stand_id, code="СЕКРЕТ холодный"),
        ],
        changeovers=[
            Changeover(resource_id=stand_id, from_state_id=hot, to_state_id=cold, duration_wd=2),
            Changeover(resource_id=stand_id, from_state_id=cold, to_state_id=hot, duration_wd=3),
        ],
        capacity_exceptions=[
            CapacityException(
                resource_id=person,
                start=date(2026, 10, 12),
                end=date(2026, 10, 16),
                reason=ExceptionReason.VACATION,
            )
        ],
        baseline=Baseline(
            id="SECRET-baseline",
            approved_at=datetime(2026, 9, 30, 12, 0, tzinfo=UTC),
            approved_by="СЕКРЕТ Генеральный конструктор Петров",
            task_dates={"SECRET-t-design": BaselineDates(start=START, finish=date(2026, 10, 9))},
        ),
        freeze=FreezePolicy(freeze_until=date(2026, 10, 6)),
        risk_drivers=[
            RiskDriver(
                id="SECRET-risk",
                name="СЕКРЕТ поставка лопаток",
                probability=0.3,
                task_ids=["SECRET-t-design", "SECRET-t-hot"],
                owner="СЕКРЕТ Сидоров",
                group="СЕКРЕТ АО «Смежник»",
            )
        ],
        provenance=Provenance(
            kind=ProvenanceKind.EXPERIMENT,
            source="СЕКРЕТ Изделие_117_график.mpp",
            source_file_hash="SECRET-sha256-of-the-original",
            imported_at=datetime(2026, 10, 1, 9, 30),
        ),
    )


def _marked(text: str) -> bool:
    return "SECRET" in text.upper() or "СЕКРЕТ" in text.upper()


def _strings(node: object) -> set[str]:
    if isinstance(node, dict):
        return {str(key) for key in node} | {text for value in node.values() for text in _strings(value)}
    if isinstance(node, list):
        return {text for item in node for text in _strings(item)}
    return {node} if isinstance(node, str) else set()


def test_the_key_is_written_only_on_request_and_reads_the_copy_back(tmp_path: Path) -> None:
    secret = "=Стенд «Секретный»"
    prog = program([task("a", 5).model_copy(update={"name": secret})])
    source, target, key = tmp_path / "program.json", tmp_path / "out.json", tmp_path / "keep" / "key.csv"
    source.write_text(prog.model_dump_json(), encoding="utf-8")
    assert main([str(source), "--shift-days", "7", "--out", str(target)]) == 0
    # Without --key-out nothing but the copy is written.
    assert sorted(path.name for path in tmp_path.iterdir()) == ["out.json", "program.json"]
    key.parent.mkdir()
    key.write_text("old", encoding="utf-8")
    key.chmod(0o644)
    assert main([str(source), "--shift-days", "7", "--out", str(target), "--key-out", str(key)]) == 0
    if os.name == "posix":
        assert key.stat().st_mode & 0o777 == 0o600  # the key undoes the copy: its owner only
    text = target.read_text(encoding="utf-8")
    assert secret not in text
    copy = json.loads(text)
    with key.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.reader(stream))
    assert rows[:2] == [["kind", "code", "original"], ["shift_days", "", "7"]]
    lookup = {(kind, code): original for kind, code, original in rows[2:]}
    assert lookup[("task", copy["tasks"][0]["id"])] == "a"
    # The expert reads the name back; a spreadsheet does not run it as a formula.
    assert lookup[("text", copy["tasks"][0]["name"])] == "'" + secret
    with pytest.raises(SystemExit):
        main([str(source), "--shift-days", "7", "--out", str(target), "--key-out", str(target)])


def _makespan(prog: OKRProgram) -> int:
    result = plan(prog, SolveConfig(solver="cpsat", time_limit_s=10, seed=3))
    assert result.outcome.ok
    return max(row.end_index for row in result.tasks)


def test_no_identifier_or_text_of_the_program_survives_and_the_copy_plans_alike(tmp_path: Path) -> None:
    prog = _secret_program()
    source, target = tmp_path / "program.json", tmp_path / "anonymized.json"
    source.write_text(prog.model_dump_json(), encoding="utf-8")
    # Whole weeks on a five-day calendar: every working day stays a working day.
    assert main([str(source), "--shift-days", "364", "--out", str(target)]) == 0
    text = target.read_text(encoding="utf-8")
    # Every identifier, reference, text, attribute key and provenance value of the input.
    planted = {value for value in _strings(json.loads(source.read_text(encoding="utf-8"))) if _marked(value)}
    assert len(planted) > 60
    assert not [value for value in planted if value in text]
    assert not _marked(text)
    copy = OKRProgram.model_validate_json(text)
    assert copy.provenance.kind is ProvenanceKind.CUSTOMER_ANONYMIZED
    assert copy.provenance.source == "" and copy.provenance.source_file_hash is None
    # Numbers, links and the shape stay; references follow the new identifiers.
    assert [row.duration_wd for row in copy.tasks] == [row.duration_wd for row in prog.tasks]
    assert [(edge.type, edge.lag_wd, edge.max_lag_wd) for edge in copy.dependencies] == [
        (edge.type, edge.lag_wd, edge.max_lag_wd) for edge in prog.dependencies
    ]
    assert copy.program.horizon_start == prog.program.horizon_start + timedelta(days=364)
    assert copy.baseline is not None and list(copy.baseline.task_dates) == [copy.tasks[0].id]
    assert copy.risk_drivers[0].task_ids == [copy.tasks[0].id, copy.tasks[1].id]
    assert copy.projects[0].enterprise == copy.projects[1].enterprise  # equal texts, equal codes
    # Codes sort as the identifiers they replace, so ties break the same way.
    order = sorted(range(len(prog.tasks)), key=lambda index: prog.tasks[index].id)
    assert sorted(row.id for row in copy.tasks) == [copy.tasks[index].id for index in order]
    assert _makespan(copy) == _makespan(prog)


def test_dates_inside_attributes_move_and_numbers_stay() -> None:
    payload = _secret_program().model_dump(mode="json")
    copy = anonymize(payload, 7)
    attributes = list(copy["projects"][0]["domain_attributes"].values())
    assert "2026-09-08" in attributes and 12345 in attributes
    assert copy["baseline"]["approved_at"].startswith("2026-10-07T12:00")
    assert copy["provenance"]["imported_at"] == "2026-10-08T09:30:00"


def test_a_field_the_script_does_not_know_stops_it(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = _secret_program().model_dump(mode="json")
    payload["tasks"][0]["note"] = "СЕКРЕТ"
    with pytest.raises(ValueError, match="no such field"):
        anonymize(payload, 7)
    payload = _secret_program().model_dump(mode="json")
    payload["tasks"][0]["name"] = 117
    with pytest.raises(ValueError, match="expected a string"):
        anonymize(payload, 7)
    rules = dict(anonymize_program._FIELDS[Task])
    del rules["deliverable"]
    monkeypatch.setitem(anonymize_program._FIELDS, Task, rules)
    with pytest.raises(RuntimeError, match="Task.deliverable"):
        anonymize(_secret_program().model_dump(mode="json"), 7)


def test_a_program_that_does_not_load_is_still_stripped(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    payload = _secret_program().model_dump(mode="json")
    payload["dependencies"].append({"src_task_id": "SECRET-ghost", "dst_task_id": "SECRET-t-hot"})
    source, target = tmp_path / "program.json", tmp_path / "anonymized.json"
    source.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    assert main([str(source), "--shift-days", "14", "--out", str(target)]) == 0
    assert "SECRET" not in target.read_text(encoding="utf-8")
    assert "does not load" in capsys.readouterr().err
