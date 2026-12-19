from __future__ import annotations

import json
from pathlib import Path

import pytest

from synaps_programplan.cli import main
from synaps_programplan.io import save_plan, save_program
from synaps_programplan.planner import SolveConfig, plan
from synaps_programplan.stand import demo_checks, environment_checks, stand_ok
from tests.conftest import dep, program, stand, task, uses


def _demo(tmp_path: Path) -> Path:
    prog = program(
        [task("a", 5, demands=uses("st")), task("b", 3, demands=uses("st"))],
        [dep("a", "b")],
        resources=[stand()],
    )
    result = plan(prog, SolveConfig(solver="greedy"), scenario_id="A", label="A")
    assert result.outcome.ok
    save_program(prog, tmp_path / "program.json")
    save_plan(result, tmp_path / "plan_A.json")
    stamp = str(result.evidence["plan_hash"])
    (tmp_path / "report.html").write_text(f"<html>{stamp}</html>", encoding="utf-8")
    for name in ("report_infeasible.html", "plan.xml", "plan.xlsx", "risk_A.json"):
        (tmp_path / name).write_text("x", encoding="utf-8")
    return tmp_path


def test_a_complete_demo_directory_is_ready(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("SYNAPS_PROGRAMPLAN_YANDEX_API_KEY", "SYNAPS_PROGRAMPLAN_YANDEX_FOLDER"):
        monkeypatch.delenv(name, raising=False)
    checks = environment_checks() + demo_checks(_demo(tmp_path))
    assert stand_ok(checks), [item.as_dict() for item in checks if not item.ok]


def test_a_rewritten_plan_date_blocks_the_stand(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SYNAPS_PROGRAMPLAN_PLAN_KEY", raising=False)  # the hash check, not the signature
    root = _demo(tmp_path)
    data = json.loads((root / "plan_A.json").read_text(encoding="utf-8"))
    data["tasks"][0]["finish"] = "2030-01-01"
    (root / "plan_A.json").write_text(json.dumps(data), encoding="utf-8")
    found = {item.name: item for item in demo_checks(root)}
    assert not found["plan:A"].ok
    assert "plan_hash" in found["plan:A"].detail


def test_a_missing_report_blocks_the_stand(tmp_path: Path) -> None:
    root = _demo(tmp_path)
    (root / "report.html").unlink()
    assert not stand_ok(demo_checks(root))


def test_a_configured_language_model_blocks_the_stand(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SYNAPS_PROGRAMPLAN_YANDEX_API_KEY", "k")
    found = {item.name: item for item in environment_checks()}
    assert not found["language_model_off"].ok
    assert not stand_ok(list(found.values()))


def test_doctor_exit_code_follows_the_checks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("SYNAPS_PROGRAMPLAN_YANDEX_API_KEY", "SYNAPS_PROGRAMPLAN_YANDEX_FOLDER"):
        monkeypatch.delenv(name, raising=False)
    root = _demo(tmp_path)
    assert main(["doctor", "--demo", str(root)]) == 0
    (root / "plan.xlsx").unlink()
    assert main(["doctor", "--demo", str(root)]) == 1


def test_a_kernel_from_another_commit_blocks_the_stand(monkeypatch: pytest.MonkeyPatch) -> None:
    from synaps_programplan import stand as stand_module

    monkeypatch.setattr(stand_module, "installed_kernel_commit", lambda: "0" * 40)
    found = {item.name: item for item in environment_checks()}
    assert not found["synaps_commit"].ok
    assert found["synaps_commit"].blocking
    assert "0" * 40 in found["synaps_commit"].detail


def test_a_kernel_wheel_without_a_recorded_commit_is_a_note(monkeypatch: pytest.MonkeyPatch) -> None:
    from synaps_programplan import stand as stand_module

    monkeypatch.setattr(stand_module, "installed_kernel_commit", lambda: None)
    found = {item.name: item for item in environment_checks()}
    assert found["synaps_commit"].ok
    assert not found["synaps_commit"].blocking
    assert "requirements-hashed.txt" in found["synaps_commit"].detail


def test_python_3_11_is_enough_for_the_stand() -> None:
    from synaps_programplan.stand import MIN_PYTHON

    # Astra Linux SE 1.8 ships Python 3.11; CI runs the suite on it.
    assert MIN_PYTHON == (3, 11)
