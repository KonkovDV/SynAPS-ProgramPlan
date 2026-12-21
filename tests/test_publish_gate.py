"""No exit path may publish dates of a plan that was not accepted for this program."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from synaps_programplan.api import app
from synaps_programplan.cli import main
from synaps_programplan.io import load_plan, load_program, save_plan
from synaps_programplan.planner import SolveConfig, plan
from synaps_programplan.publish import attestation_error
from synaps_programplan.report import report_data
from synaps_programplan.result import Claim, PlanResult, Severity, Violation
from synaps_programplan.scenarios import compare
from tests.conftest import dep, program, task
from tests.test_cli import _solve

client = TestClient(app, client=("127.0.0.1", 50000), base_url="http://127.0.0.1")


def _solved() -> tuple[dict, dict]:
    prog = program([task("a", 2), task("b", 2)], [dep("a", "b")])
    response = client.post("/solve", json={"program": prog.model_dump(mode="json"), "solver": "greedy"})
    assert response.status_code == 200
    return prog.model_dump(mode="json"), response.json()["result"]


def test_solve_withholds_dates_when_attestation_fails(monkeypatch) -> None:
    monkeypatch.setattr(
        "synaps_programplan.api.attestation_error",
        lambda _program, _plan: "plan evidence.plan_hash does not match the plan",
    )
    prog = program([task("a", 2)])
    response = client.post("/solve", json={"program": prog.model_dump(mode="json"), "solver": "greedy"})
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["accepted"] is False
    assert "plan_hash" in detail["detail"]
    assert "result" not in detail


def test_check_rejects_an_unaccepted_plan_even_when_the_dates_are_clean() -> None:
    body, plan = _solved()
    plan["outcome"]["ok"] = False
    plan["outcome"]["claim"] = "REJECTED"
    response = client.post("/check", json={"program": body, "plan": plan})
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["accepted"] is False
    assert detail["ok"] is False
    assert "start" not in detail


def test_check_and_risk_reject_a_rewritten_program_hash() -> None:
    body, plan = _solved()
    plan["evidence"]["input_hash"] = "0" * 64
    checked = client.post("/check", json={"program": body, "plan": plan})
    assert checked.status_code == 409
    risk = client.post("/risk", json={"program": body, "plan": plan, "runs": 2})
    assert risk.status_code == 409


def test_report_export_and_cli_check_do_not_publish_unaccepted_dates(tmp_path: Path) -> None:
    program_path, plan_path, code = _solve(tmp_path, None)
    assert code == 0
    loaded = load_program(program_path)
    stored = PlanResult.model_validate_json(plan_path.read_text(encoding="utf-8"))
    finish = stored.task("b").finish.isoformat()
    rejected = stored.model_copy(update={"outcome": stored.outcome.model_copy(update={"ok": False})})
    assert attestation_error(loaded, rejected)
    save_plan(rejected, plan_path)
    assert main(["check", str(program_path), str(plan_path)]) == 1
    exported = tmp_path / "out.xml"
    assert main(["export", str(program_path), str(plan_path), "--out", str(exported)]) == 1
    assert not exported.exists()
    # risk answers like check and export: no accepted plan is 1, an input error would be 2.
    risk_out = tmp_path / "risk.json"
    assert main(["risk", str(program_path), str(plan_path), "--runs", "5", "--out", str(risk_out)]) == 1
    assert not risk_out.exists()
    payload = report_data(loaded, [rejected], analysis=None)
    assert payload["scenarios"][0]["ok"] is False
    assert "tasks" not in payload["scenarios"][0]
    assert finish not in str(payload["comparison"])


def test_a_rewritten_kpi_is_refused_while_dates_and_hashes_stay_clean() -> None:
    prog = program([task("a", 2), task("b", 2)], [dep("a", "b")])
    result = plan(prog, SolveConfig(solver="greedy"))
    assert result.outcome.ok
    assert attestation_error(prog, result) is None
    assert result.kpi is not None
    wrong = result.kpi.model_copy(update={"tardiness_wd": result.kpi.tardiness_wd + 5})
    error = attestation_error(prog, result.model_copy(update={"kpi": wrong}))
    assert error is not None
    assert "kpi" in error


def test_comparison_table_does_not_show_a_rewritten_kpi() -> None:
    prog = program([task("a", 2), task("b", 2)], [dep("a", "b")])
    result = plan(prog, SolveConfig(solver="greedy"))
    honest = compare(prog, [result])[0]
    assert honest["ok"] is True
    assert "tardiness_wd" in honest
    assert result.kpi is not None
    wrong = result.kpi.model_copy(update={"tardiness_wd": result.kpi.tardiness_wd + 5})
    row = compare(prog, [result.model_copy(update={"kpi": wrong})])[0]
    assert row["ok"] is False
    assert "tardiness_wd" not in row
    assert "program_finish" not in row


def test_a_plan_of_other_rules_is_refused_as_an_old_one_not_as_an_edited_one() -> None:
    prog = program([task("a", 2), task("b", 2)], [dep("a", "b")])
    result = plan(prog, SolveConfig(solver="greedy"))
    assert attestation_error(prog, result) is None
    for rules, made in ((None, "an earlier version"), (1, "rules 1")):
        old = result.model_copy(deep=True)
        old.evidence.pop("rules")
        if rules is not None:
            old.evidence["rules"] = rules
        error = attestation_error(prog, old)
        assert error is not None and made in error and "solve the program again" in error


def test_a_plan_that_failed_the_check_leaves_no_dates_in_the_file(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    broken = Violation(code="CAPACITY_EXCEEDED", severity=Severity.HARD, message="стенд занят дважды")
    monkeypatch.setattr("synaps_programplan.planner.check_plan", lambda _program, _rows: [broken])
    _program_path, plan_path, code = _solve(tmp_path, None)
    assert code == 1
    stored = load_plan(plan_path)
    assert stored.outcome.claim is Claim.REJECTED and [v.code for v in stored.violations] == [broken.code]
    assert stored.tasks == [] and stored.kpi is None
    printed = json.loads(capsys.readouterr().out)
    assert printed["claim"] == "REJECTED"
    assert printed["program_finish"] is None and printed["late"] is None and printed["moved"] is None
