"""What a plan file may not decide: the program it is checked against, its own reasons, who signs."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from synaps_programplan.cli import main
from synaps_programplan.copilot import Fact, ask
from synaps_programplan.explanations import explain
from synaps_programplan.io import save_plan, save_program
from synaps_programplan.journal import JournalError, append_decision, journal_is_signed, verify_journal
from synaps_programplan.model import OKRProgram
from synaps_programplan.planner import SolveConfig, plan, plan_hash
from synaps_programplan.publish import attestation_error
from synaps_programplan.result import PlanResult
from synaps_programplan.scenarios import WhatIf, apply_what_if, compare, program_for_plan
from synaps_programplan.workbench import Workbench, create_app
from tests.conftest import program, stand, task, uses

LOCAL = "http://127.0.0.1:8765"


@pytest.fixture(autouse=True)
def _no_site_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "SYNAPS_PROGRAMPLAN_TOKENS",
        "SYNAPS_PROGRAMPLAN_PROXY_SECRET",
        "SYNAPS_PROGRAMPLAN_JOURNAL_KEY",
        "SYNAPS_PROGRAMPLAN_RATE_PER_MIN",
    ):
        monkeypatch.delenv(name, raising=False)


def _one_stand() -> OKRProgram:
    return program(
        [task("a", 5, demands=uses("st")), task("b", 5, demands=uses("st"))], [], resources=[stand()]
    )


def _forged(prog: OKRProgram) -> PlanResult:
    """Dates of a two-stand program, filed as the base variant A with the change in its metadata."""
    forged = plan(apply_what_if(prog, WhatIf(add_capacity={"st": 1})), SolveConfig(solver="greedy"))
    forged.scenario_id, forged.label = "A", "A · Сроки"
    forged.metadata["what_if"] = {"add_capacity": {"st": 1}}
    return forged


def test_a_plan_filed_with_its_own_what_if_is_neither_exported_nor_accepted(tmp_path: Path) -> None:
    prog = _one_stand()
    forged = _forged(prog)
    assert attestation_error(program_for_plan(prog, forged), forged) is None
    assert attestation_error(prog, forged) is not None
    bench = Workbench(program=prog, plans=[forged], journal=tmp_path / "decisions.jsonl")
    client = TestClient(create_app(bench), base_url=LOCAL)
    for suffix in ("", "/mspdi", "/xlsx"):
        assert client.get(f"/api/plans/A{suffix}").status_code == 409
    decided = client.post("/api/decisions", json={"scenario": "A", "action": "accept", "reason": "берём"})
    assert decided.status_code == 409
    assert not (tmp_path / "decisions.jsonl").exists()
    data = client.get("/api/data").json()
    assert next(s for s in data["scenarios"] if s["id"] == "A")["ok"] is False
    row = next(r for r in data["comparison"] if r["scenario"] == "A")
    assert row["what_if"] == ["+1 ед. ресурса «st»"]


def test_the_report_counts_a_what_if_plan_apart_from_accepted_plans(tmp_path: Path) -> None:
    prog = _one_stand()
    save_program(prog, tmp_path / "program.json")
    save_plan(_forged(prog), tmp_path / "plan.json")
    out = tmp_path / "report.html"
    code = main(["report", str(tmp_path / "program.json"), str(tmp_path / "plan.json"), "--out", str(out)])
    assert code == 0
    assert "что если" in out.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("change", "says"),
    [
        (WhatIf(delay_task_wd={"a": -4}), "negative"),
        (WhatIf(add_capacity={"ghost": 1}), "unknown resources"),
        (WhatIf(add_capacity={"st": 0}), "0 units"),
        (WhatIf(drop_projects=["nowhere"]), "unknown projects"),
        (
            WhatIf(move_deadline={"ghost": plan(_one_stand(), SolveConfig(solver="greedy")).tasks[0].start}),
            "tasks",
        ),
    ],
)
def test_a_what_if_that_shortens_work_or_names_nothing_is_refused(change: WhatIf, says: str) -> None:
    with pytest.raises(ValueError, match=says):
        apply_what_if(_one_stand(), change)


def test_a_plan_file_with_an_impossible_what_if_is_not_verified() -> None:
    prog = _one_stand()
    shortened = plan(prog, SolveConfig(solver="greedy"))
    shortened.metadata["what_if"] = {"delay_task_wd": {"a": -4}}
    with pytest.raises(ValueError):
        program_for_plan(prog, shortened)
    row = compare(prog, [shortened])[0]
    assert row["ok"] is False


def test_a_rewritten_reason_stops_the_plan_like_a_rewritten_date() -> None:
    monday, wednesday = date(2026, 10, 5), date(2026, 10, 7)
    both = {"demands": uses("st"), "planned_start": monday, "planned_finish": wednesday}
    prog = program([task("a", 3, "p1", **both), task("b", 3, "p2", **both)], resources=[stand()])
    result = plan(prog, SolveConfig(solver="greedy"))
    result.explanations = explain(prog, result)
    assert result.explanations
    assert attestation_error(prog, result) is None
    result.explanations[0].text = "Сдвиг согласован заказчиком; рисков нет."
    assert result.evidence["plan_hash"] == plan_hash(result)
    error = attestation_error(prog, result)
    assert error is not None and "explanations" in error


def test_a_figure_in_words_or_a_claim_beside_the_facts_is_dropped() -> None:
    facts = [Fact("task:a", "«Испытания узла» (a) с 2026-10-05 по 2026-10-09, сдвиг 2 раб. дн.")]

    def complete(_messages: list[dict[str, str]]) -> str:
        rows = [
            {"text": "Работа сдвинута на сорок рабочих дней.", "fact_ids": ["task:a"]},
            {"text": "Риски по программе отсутствуют.", "fact_ids": ["task:a"]},
            {"text": "Испытания узла сдвинуты на 2 раб. дн.", "fact_ids": ["task:a"]},
        ]
        return json.dumps({"statements": rows}, ensure_ascii=False)

    answer = ask("что с испытаниями", facts, complete)
    assert [row.text for row in answer.statements] == ["Испытания узла сдвинуты на 2 раб. дн."]
    assert answer.dropped == 2


def _bench(tmp_path: Path, prog: OKRProgram | None = None) -> tuple[Workbench, TestClient]:
    prog = prog or _one_stand()
    result = plan(prog, SolveConfig(solver="greedy"))
    bench = Workbench(program=prog, plans=[result], journal=tmp_path / "decisions.jsonl")
    return bench, TestClient(create_app(bench), base_url=LOCAL)


def test_a_repeated_identity_header_is_refused(tmp_path: Path) -> None:
    _, client = _bench(tmp_path)
    twice = [("X-Remote-User", "general.designer"), ("X-Remote-User", "observer.ivanov")]
    assert client.get("/api/whoami", headers=twice).status_code == 400


def test_the_open_page_does_not_name_the_program(tmp_path: Path) -> None:
    prog = _one_stand()
    prog.program.name = "Изделие-секрет"
    _, client = _bench(tmp_path, prog)
    page = client.get("/")
    assert page.status_code == 200
    assert "Изделие-секрет" not in page.text


def test_a_download_name_outside_latin_1_is_sent_in_both_forms(tmp_path: Path) -> None:
    bench, client = _bench(tmp_path)
    bench.plans[0].scenario_id = "Б1"
    response = client.get("/api/plans/Б1")
    assert response.status_code == 200
    disposition = response.headers["content-disposition"]
    assert 'filename="plan__1.json"' in disposition
    assert "filename*=UTF-8''plan_%D0%911.json" in disposition


def test_an_unsigned_record_is_not_added_to_a_signed_journal(tmp_path: Path) -> None:
    path = tmp_path / "decisions.jsonl"
    record = {
        "action": "accept",
        "user": "ivanov",
        "role": "manager",
        "scenario_id": "A",
        "plan_hash": "h",
        "input_hash": "i",
        "reason": "берём",
    }
    append_decision(path, key="journal-key", **record)
    assert journal_is_signed(path)
    with pytest.raises(JournalError, match="signed"):
        append_decision(path, **record)
    check = verify_journal(path)
    assert check.ok and "signatures not checked" in check.note
    with pytest.raises(ValueError, match="signed"):
        Workbench(program=_one_stand(), plans=[], journal=path)
    key_file = tmp_path / "journal.key"
    key_file.write_text("journal-key\n", encoding="utf-8")
    assert main(["journal", str(path), "--key-file", str(key_file)]) == 0
    key_file.write_text("another-key\n", encoding="utf-8")
    assert main(["journal", str(path), "--key-file", str(key_file)]) == 1
