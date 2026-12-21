"""Regressions of the red-team review of 20.12.2026 (docs/audit-2026-12.md, section 2.8)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from synaps_programplan import journal
from synaps_programplan.auth import proxy_principal
from synaps_programplan.journal import append_decision, verify_journal
from tests.test_workbench import _client


def test_a_forwarded_request_gets_no_role_in_local_mode(tmp_path: Path) -> None:
    client, bench = _client(tmp_path)
    assert client.get("/api/whoami").json()["role"] == "planner"
    for header in ("X-Forwarded-For", "Forwarded", "X-Real-IP"):
        forwarded = {header: "for=10.20.30.40" if header == "Forwarded" else "10.20.30.40"}
        assert client.get("/api/whoami", headers=forwarded).status_code == 401, header
        decided = client.post(
            "/api/decisions",
            headers=forwarded,
            json={"scenario": bench.plans[0].scenario_id, "action": "accept", "reason": "через прокси"},
        )
        assert decided.status_code == 401, header
    assert not (tmp_path / "decisions.jsonl").exists() or "через прокси" not in (
        tmp_path / "decisions.jsonl"
    ).read_text(encoding="utf-8")


def test_a_saved_variant_cut_short_does_not_stop_the_workbench(tmp_path: Path) -> None:
    client, bench = _client(tmp_path)
    sid = bench.plans[0].scenario_id
    assert client.post("/api/repair", json={"scenario": sid, "moves": {"a": "2026-10-12"}}).status_code == 200
    saved = tmp_path / "plan_R1.json"
    saved.write_text(saved.read_text(encoding="utf-8")[:200], encoding="utf-8")
    _, again = _client(tmp_path)
    assert again.restored == [] and [p.scenario_id for p in again.plans] == [sid]


def test_a_saved_variant_renamed_in_its_file_is_not_restored(tmp_path: Path) -> None:
    client, bench = _client(tmp_path)
    sid = bench.plans[0].scenario_id
    assert client.post("/api/repair", json={"scenario": sid, "moves": {"a": "2026-10-12"}}).status_code == 200
    saved = tmp_path / "plan_R1.json"
    payload = json.loads(saved.read_text(encoding="utf-8"))
    payload["scenario_id"] = "R2"  # outside the plan hash: only the journal can tell
    saved.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    _, again = _client(tmp_path)
    assert again.restored == []


def test_a_plan_file_is_never_left_half_written(tmp_path: Path) -> None:
    from synaps_programplan.io import save_plan

    _, bench = _client(tmp_path)
    target = tmp_path / "plan_copy.json"
    save_plan(bench.plans[0], target)
    assert target.is_file() and not list(tmp_path.glob(".plan_copy.json.tmp"))


@pytest.mark.parametrize("secret", ["секрет", "s\u00e9cret"])
def test_a_proxy_secret_that_is_not_ascii_is_refused_not_a_crash(
    secret: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SYNAPS_PROGRAMPLAN_PROXY_SECRET", "configured-secret")
    assert proxy_principal(secret, "ivanov", "planner") is None


# ---------- the decision journal ----------


def _record(path: Path, reason: str, key: str | None) -> None:
    append_decision(
        path,
        action="reject",
        user="petrov",
        role="manager",
        scenario_id="A",
        plan_hash=None,
        input_hash=None,
        reason=reason,
        key=key,
    )


def test_without_a_key_a_check_never_vouches_for_authenticity(tmp_path: Path) -> None:
    path = tmp_path / "decisions.jsonl"
    _record(path, "Не утверждаю", "journal-key")
    # Strip every signature and rewrite the record: the chain then agrees with itself.
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    for record in lines:
        record.pop("sig", None)
        record.update(action="accept", user="director", reason="Утверждаю")
        record["hash"] = journal._digest(record)
    path.write_text("".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in lines), "utf-8")
    journal._write_witness(path, len(lines), lines[-1]["hash"], None)
    unkeyed = verify_journal(path)
    assert unkeyed.ok and unkeyed.note == journal.AUTHENTICITY_NOT_CHECKED
    assert not verify_journal(path, key="journal-key").ok


def test_a_journal_line_with_a_repeated_key_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "decisions.jsonl"
    _record(path, "Не утверждаю", None)
    line = path.read_text(encoding="utf-8")
    # A reader and grep see "accept, director"; a plain JSON parser keeps the real values.
    path.write_text('{"action": "accept", "user": "director", ' + line[1:], encoding="utf-8")
    with pytest.raises(ValueError, match="appears twice"):
        verify_journal(path)


# ---------- exports of imported names ----------


def test_control_characters_in_names_do_not_break_the_exports(tmp_path: Path) -> None:
    from defusedxml import ElementTree as SafeET
    from openpyxl import load_workbook

    from synaps_programplan.io.mspdi import read_mspdi, write_plan_mspdi
    from synaps_programplan.io.plan_excel import write_plan_excel
    from synaps_programplan.planner import SolveConfig, plan
    from tests.conftest import dep, program, task

    named = task("a", 2)
    named.name = "Испытание\x01 стенда\x1b[31m"
    prog = program([named, task("b", 2)], [dep("a", "b")])
    accepted = plan(prog, SolveConfig(solver="greedy"))
    assert accepted.outcome.ok
    write_plan_excel(prog, accepted, tmp_path / "plan.xlsx")
    names = [row[5] for row in load_workbook(tmp_path / "plan.xlsx")["План"].iter_rows(values_only=True)]
    assert "Испытание\ufffd стенда\ufffd[31m" in names
    write_plan_mspdi(prog, accepted, tmp_path / "plan.xml")
    SafeET.parse(tmp_path / "plan.xml")  # well-formed
    assert any(
        t.name == "Испытание\ufffd стенда\ufffd[31m"
        for t in read_mspdi(tmp_path / "plan.xml", code="P1").tasks
    )
