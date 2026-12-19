"""Plan signatures close what the publish gate cannot rebuild without solving again.

The gate rebuilds dates, rows, findings, KPI and reasons from the program, but
it takes the stored levers, labels, metadata and counterfactual sentences as
written. The first test shows the gap: levers rewritten together with every
value the gate recomputes pass it. With ``SYNAPS_PROGRAMPLAN_PLAN_KEY`` set the
same file is refused, and so is any other edit of a signed plan.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from synaps_programplan.api import app
from synaps_programplan.checker import check_plan
from synaps_programplan.cli import main
from synaps_programplan.evidence import fingerprint
from synaps_programplan.explanations import attach_counterfactuals, explain
from synaps_programplan.io import load_plan, save_plan
from synaps_programplan.isolate import plan_isolated
from synaps_programplan.model import OKRProgram
from synaps_programplan.planner import (
    SolveConfig,
    compute_kpi,
    plan,
    plan_hash,
    plan_violations,
    rebuild_rows,
)
from synaps_programplan.publish import attestation_error
from synaps_programplan.result import PlanResult
from synaps_programplan.signing import PLAN_KEY_VARIABLE, SIGNATURE, made_here, seal
from synaps_programplan.workbench import Workbench, create_app
from tests.conftest import dep, program, stand, task, uses

KEY = "desk-key-for-tests"


def _program() -> OKRProgram:
    # "b" has float: it may finish three working days later without moving "m".
    return program([task("a", 5), task("b", 2), task("m", 0)], [dep("a", "m"), dep("b", "m")])


def _from_file(result: PlanResult) -> PlanResult:
    """The plan as another process reads it: not made here."""
    return PlanResult.model_validate_json(result.model_dump_json())


def _forge_levers(prog: OKRProgram, honest: PlanResult) -> PlanResult:
    """Cap the window of the task with float at its own end, then rewrite all the gate recomputes."""
    forged = _from_file(honest)
    row = next(r for r in forged.tasks if r.total_float_wd)
    config = forged.evidence["config"]
    config["adjustments"]["extra_hi"] = {row.task_id: row.end_index}
    forged.evidence["config_hash"] = fingerprint(config)
    rows, compiled = rebuild_rows(prog, forged)
    forged.tasks = rows
    forged.violations = plan_violations(prog, compiled, rows, check_plan(prog, rows))
    forged.kpi = compute_kpi(prog, compiled, rows)
    forged.evidence["plan_hash"] = plan_hash(forged)
    return forged


def _changed_row(honest: PlanResult, forged: PlanResult) -> tuple[str, int | None, int | None]:
    before = {r.task_id: r.total_float_wd for r in honest.tasks}
    changed = [
        (r.task_id, before[r.task_id], r.total_float_wd)
        for r in forged.tasks
        if r.total_float_wd != before[r.task_id]
    ]
    assert changed, "the forged levers should change the float of a task"
    return changed[0]


def test_without_a_key_rewritten_levers_pass_the_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    """The documented gap: float and criticality follow levers nobody can check without a key."""
    monkeypatch.delenv(PLAN_KEY_VARIABLE, raising=False)
    prog = _program()
    honest = plan(prog, SolveConfig(time_limit_s=5))
    forged = _forge_levers(prog, honest)
    task_id, before, after = _changed_row(honest, forged)
    assert before and after == 0
    assert attestation_error(prog, forged) is None


def test_with_a_key_rewritten_levers_are_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(PLAN_KEY_VARIABLE, KEY)
    prog = _program()
    path = tmp_path / "plan.json"
    save_plan(plan(prog, SolveConfig(time_limit_s=5)), path)
    signed = load_plan(path)
    assert isinstance(signed.evidence[SIGNATURE], str)
    assert attestation_error(prog, signed) is None
    error = attestation_error(prog, _forge_levers(prog, signed))
    assert error is not None and "signature" in error


@pytest.mark.parametrize(
    "edit",
    [
        lambda p: setattr(p, "label", "A · Сроки (согласовано)"),
        lambda p: p.metadata.update(skill_binding="two_phase"),
        lambda p: p.evidence.pop(SIGNATURE),
    ],
    ids=["label", "metadata", "signature removed"],
)
def test_any_edit_of_a_signed_plan_is_refused(monkeypatch: pytest.MonkeyPatch, edit) -> None:  # noqa: ANN001
    monkeypatch.setenv(PLAN_KEY_VARIABLE, KEY)
    prog = _program()
    made = plan(prog, SolveConfig(time_limit_s=5))
    assert attestation_error(prog, _from_file(made)) is not None, "a plan from outside must carry a signature"
    sealed = _from_file(seal(made))
    assert attestation_error(prog, sealed) is None
    edit(sealed)
    error = attestation_error(prog, sealed)
    assert error is not None and "sign" in error


def test_a_plan_signed_with_another_key_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    prog = _program()
    path = tmp_path / "plan.json"
    monkeypatch.setenv(PLAN_KEY_VARIABLE, "another-desk")
    save_plan(plan(prog, SolveConfig(time_limit_s=5)), path)
    monkeypatch.setenv(PLAN_KEY_VARIABLE, KEY)
    error = attestation_error(prog, load_plan(path))
    assert error is not None and "signature does not match" in error


def test_without_a_key_nothing_is_signed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv(PLAN_KEY_VARIABLE, raising=False)
    prog = _program()
    path = tmp_path / "plan.json"
    save_plan(plan(prog, SolveConfig(time_limit_s=5)), path)
    loaded = load_plan(path)
    assert SIGNATURE not in loaded.evidence
    assert attestation_error(prog, loaded) is None


def test_a_file_is_never_signed_on_the_way_out_unless_made_here(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Writing a plan read from a file must not vouch for an edit made to it."""
    monkeypatch.setenv(PLAN_KEY_VARIABLE, KEY)
    prog = _program()
    path = tmp_path / "plan.json"
    save_plan(plan(prog, SolveConfig(time_limit_s=5)), path)
    edited = load_plan(path)
    edited.label = "edited"
    save_plan(edited, tmp_path / "again.json")
    error = attestation_error(prog, load_plan(tmp_path / "again.json"))
    assert error is not None and "signature does not match" in error


def test_explain_signs_the_reasons_it_adds(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(PLAN_KEY_VARIABLE, KEY)
    prog = _program()
    program_path, plan_path, explained = (
        tmp_path / "program.json",
        tmp_path / "plan.json",
        tmp_path / "explained.json",
    )
    program_path.write_text(prog.model_dump_json(), encoding="utf-8")
    assert main(["solve", str(program_path), "--out", str(plan_path), "--time-limit", "5"]) == 0
    assert main(["explain", str(program_path), str(plan_path), "--out", str(explained)]) == 0
    assert attestation_error(prog, load_plan(explained)) is None
    tampered = load_plan(explained)
    tampered.metadata["note"] = "added by hand"
    assert attestation_error(prog, tampered) is not None


def test_http_solve_returns_a_signed_plan_that_check_accepts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PLAN_KEY_VARIABLE, KEY)
    client = TestClient(app, client=("127.0.0.1", 50000), base_url="http://127.0.0.1")
    body = _program().model_dump(mode="json")
    solved = client.post("/solve", json={"program": body, "solver": "greedy"})
    assert solved.status_code == 200
    result = solved.json()["result"]
    assert isinstance(result["evidence"][SIGNATURE], str)
    assert client.post("/check", json={"program": body, "plan": result}).status_code == 200
    result["label"] = "relabelled"
    refused = client.post("/check", json={"program": body, "plan": result})
    assert refused.status_code == 409
    assert "signature" in refused.json()["detail"]["detail"]


def test_the_isolated_solver_returns_a_signed_plan(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PLAN_KEY_VARIABLE, KEY)
    prog = _program()
    result = plan_isolated(prog, SolveConfig(time_limit_s=5), memory_mb=1024)
    assert isinstance(result.evidence[SIGNATURE], str)
    assert attestation_error(prog, _from_file(result)) is None


def test_the_workbench_downloads_a_signed_plan(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(PLAN_KEY_VARIABLE, KEY)
    prog = _program()
    made = made_here(plan(prog, SolveConfig(time_limit_s=5)))
    bench = Workbench(
        program=prog,
        plans=[made],
        journal=tmp_path / "decisions.jsonl",
        save_dir=tmp_path,
        config=SolveConfig(time_limit_s=5),
    )
    client = TestClient(create_app(bench), base_url="http://127.0.0.1:8765")
    response = client.get(f"/api/plans/{made.scenario_id}")
    assert response.status_code == 200
    downloaded = PlanResult.model_validate_json(response.content)
    assert attestation_error(prog, downloaded) is None


def _shifted_program() -> OKRProgram:
    monday, wednesday = date(2026, 10, 5), date(2026, 10, 7)
    approved = {"planned_start": monday, "planned_finish": wednesday}
    return program(
        [
            task("a", 3, "p1", demands=uses("st"), **approved),
            task("b", 3, "p2", demands=uses("st"), **approved),
        ],
        resources=[stand()],
    )


def test_a_rewritten_counterfactual_needs_a_key_to_be_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    """The gate rebuilds reasons, not the "what if it had stayed" figures: those need a solve."""
    monkeypatch.delenv(PLAN_KEY_VARIABLE, raising=False)
    prog = _shifted_program()
    made = plan(prog, SolveConfig(time_limit_s=5))
    made.explanations = explain(prog, made)
    attach_counterfactuals(prog, made, top=3)
    assert any(item.counterfactual for item in made.explanations)

    def rewritten(source: PlanResult) -> PlanResult:
        copy = _from_file(source)
        item = next(e for e in copy.explanations if e.counterfactual)
        item.counterfactual = {**item.counterfactual, "note": "the program would finish a month earlier"}
        return copy

    assert attestation_error(prog, rewritten(made)) is None  # the gap without a key
    monkeypatch.setenv(PLAN_KEY_VARIABLE, KEY)
    error = attestation_error(prog, rewritten(seal(made)))
    assert error is not None and "signature does not match" in error
