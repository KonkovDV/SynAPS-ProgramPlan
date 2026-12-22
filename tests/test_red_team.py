"""Regressions of the red-team review of 20.12.2026 (docs/audit-2026-12.md, section 2.9)."""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest

from synaps_programplan import journal
from synaps_programplan.auth import proxy_principal
from synaps_programplan.journal import append_decision, verify_journal
from tests.conftest import program, task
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


def test_a_plan_file_is_never_left_half_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from synaps_programplan import io

    _, bench = _client(tmp_path)
    target = tmp_path / "plan_copy.json"
    io.save_plan(bench.plans[0], target)
    before = target.read_bytes()

    def full_disk(descriptor: int) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(io.os, "fsync", full_disk)
    changed = bench.plans[0].model_copy(update={"label": "другой план"})
    with pytest.raises(OSError, match="No space left"):
        io.save_plan(changed, target)
    assert target.read_bytes() == before
    assert not list(tmp_path.glob(".plan_copy*"))


def test_a_saved_plan_keeps_the_link_and_the_rights_of_the_file(tmp_path: Path) -> None:
    from synaps_programplan.io import load_plan, save_plan

    _, bench = _client(tmp_path)
    store = tmp_path / "store"
    store.mkdir()
    real, link = store / "plan.json", tmp_path / "current.json"
    real.write_text("{}", encoding="utf-8")
    real.chmod(0o600)
    link.symlink_to(real)
    save_plan(bench.plans[0], link)
    assert link.is_symlink() and load_plan(real).tasks == bench.plans[0].tasks
    assert stat.S_IMODE(real.stat().st_mode) == 0o600
    assert sorted(path.name for path in store.iterdir()) == ["plan.json"]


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

    from synaps_programplan.io.mspdi import read_mspdi
    from synaps_programplan.io.plan_excel import write_plan_excel
    from synaps_programplan.io.plan_mspdi import write_plan_mspdi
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


# ---------- a workbook that claims more than it holds ----------


def _claiming(template: Path, out: Path, last_row: int) -> None:
    """``template`` with its Tasks sheet claiming A1:XFD<last_row> and holding a cell in that row."""
    import re
    import zipfile

    with zipfile.ZipFile(template) as source, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        workbook = source.read("xl/workbook.xml").decode("utf-8")
        rels = source.read("xl/_rels/workbook.xml.rels").decode("utf-8")
        rid = re.search(r'<sheet[^>]*name="Tasks"[^>]*r:id="(rId\d+)"', workbook)
        assert rid is not None
        part = re.search(rf'Id="{rid.group(1)}"[^>]*Target="/?(?:xl/)?([^"]+)"', rels) or re.search(
            rf'Target="/?(?:xl/)?([^"]+)"[^>]*Id="{rid.group(1)}"', rels
        )
        assert part is not None
        sheet = "xl/" + part.group(1)
        for item in source.infolist():
            data = source.read(item.filename)
            if item.filename == sheet:
                text = data.decode("utf-8")
                text = re.sub(r"<dimension ref=\"[^\"]*\"/>", f'<dimension ref="A1:XFD{last_row}"/>', text)
                cell = f'<c r="Z{last_row}" t="inlineStr"><is><t>x</t></is></c>'
                text = text.replace("</sheetData>", f'<row r="{last_row}">{cell}</row></sheetData>')
                data = text.encode("utf-8")
            target.writestr(item, data)


def test_a_sheet_that_claims_a_million_rows_is_read_or_refused_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    from synaps_programplan.io import excel

    template = tmp_path / "template.xlsx"
    excel.write_template(template)
    excel.write_excel(program([task(f"t{i}", 1) for i in range(12)]), tmp_path / "program.xlsx")
    bottom, beyond = tmp_path / "bottom.xlsx", tmp_path / "beyond.xlsx"
    _claiming(tmp_path / "program.xlsx", bottom, 1_048_576)
    _claiming(template, beyond, 4_000_000_000)
    started = time.monotonic()
    # One stray cell in the last row of a sheet: the rows between are empty, not a table.
    assert len(excel.read_excel(bottom).tasks) == 12
    with pytest.raises(ValueError, match="the last one Excel has"):
        excel.read_excel(beyond)
    monkeypatch.setattr(excel, "MAX_SHEET_ROWS", 11)
    with pytest.raises(ValueError, match="more than 11 rows"):
        excel.read_excel(bottom)
    assert time.monotonic() - started < 20


# ---------- what one computation may cost ----------


def _slot_search_before_the_audit(
    free: dict[str, list[int]], needs: list[tuple[str, int]], earliest: int, duration: int, horizon: int
) -> int | None:
    candidate = max(0, earliest)
    last = horizon - duration
    while candidate <= last:
        blocked = -1
        for resource_id, units in needs:
            row = free[resource_id]
            for day in range(candidate, candidate + duration):
                if row[day] < units:
                    blocked = day
                    break
        if blocked < 0:
            return candidate
        candidate = blocked + 1
    return None


def test_the_risk_slot_search_finds_the_start_it_found_before() -> None:
    import random

    from synaps_programplan.montecarlo import _fit

    rng = random.Random(7)
    for _ in range(3000):
        horizon = rng.randint(1, 60)
        free = {f"r{i}": [rng.choice([0, 1, 2, 3]) for _ in range(horizon)] for i in range(rng.randint(1, 4))}
        needs = [(rid, rng.randint(1, 3)) for rid in rng.sample(sorted(free), rng.randint(0, len(free)))]
        duration, earliest = rng.randint(0, horizon), rng.randint(-3, horizon)
        args = (free, needs, earliest, duration, horizon)
        assert _fit(*args) == _slot_search_before_the_audit(*args)


def test_skills_held_times_working_days_past_the_limit_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    from pydantic import ValidationError

    from synaps_programplan.model import MAX_RESOURCE_DAYS, MAX_SKILL_DAYS, OKRProgram, planning_workdays
    from tests.conftest import person, program, task

    crew = [person("ivanov", ["weld", "test"]), person("petrov", ["weld", "test", "weld"])]
    prog = program([task("a", 2)], resources=crew, skills=["weld", "test"])
    held = prog.model_dump(mode="json")
    count = 4  # a skill listed twice by one person is held once
    days = planning_workdays(prog)
    monkeypatch.setenv("SYNAPS_PROGRAMPLAN_MAX_SKILL_DAYS", str(count * days - 1))
    with pytest.raises(ValidationError, match="SYNAPS_PROGRAMPLAN_MAX_SKILL_DAYS"):
        OKRProgram.model_validate(held)
    monkeypatch.setenv("SYNAPS_PROGRAMPLAN_MAX_SKILL_DAYS", str(count * days))
    OKRProgram.model_validate(held)
    assert MAX_SKILL_DAYS == 4 * MAX_RESOURCE_DAYS


def test_local_mode_answers_the_ipv6_loopback_and_no_other_host(tmp_path: Path) -> None:
    client, _bench = _client(tmp_path)
    for host in ("[::1]:8765", "[::1]", "localhost:8765", "127.0.0.1"):
        assert client.get("/api/whoami", headers={"Host": host}).status_code == 200, host
    for host in ("evil.example", "localhost.", "127.1", "[::2]:8765", "[::1"):
        assert client.get("/api/whoami", headers={"Host": host}).status_code == 400, host


@pytest.mark.parametrize("seed", ["-1", "2147483648", "x"])
def test_the_command_line_refuses_a_seed_cp_sat_cannot_take(
    seed: str, capsys: pytest.CaptureFixture[str]
) -> None:
    from synaps_programplan.cli import build_parser

    with pytest.raises(SystemExit) as stopped:
        build_parser().parse_args(["solve", "program.json", "--out", "plan.json", "--seed", seed])
    assert stopped.value.code == 2
    assert "--seed" in capsys.readouterr().err
    largest = ["solve", "program.json", "--out", "plan.json", "--seed", "2147483647"]
    assert build_parser().parse_args(largest).seed == 2**31 - 1


def test_the_risk_draws_stop_at_their_time_limit_in_any_process(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    from synaps_programplan import api
    from synaps_programplan.montecarlo import RiskTimeout, simulate
    from synaps_programplan.planner import SolveConfig, plan
    from synaps_programplan.signing import sealed_json
    from tests.conftest import dep, program, task

    prog = program([task("a", 2), task("b", 2)], [dep("a", "b")])
    accepted = plan(prog, SolveConfig(solver="greedy"))
    with pytest.raises(RiskTimeout):
        simulate(prog, accepted, runs=5, time_limit_s=0)
    assert simulate(prog, accepted, runs=5, time_limit_s=60).scheduled_runs == 5
    # Without SYNAPS_PROGRAMPLAN_MEMORY_MB /risk runs in the service process: it answers 504 too.
    monkeypatch.delenv("SYNAPS_PROGRAMPLAN_MEMORY_MB", raising=False)
    monkeypatch.delenv("SYNAPS_PROGRAMPLAN_TOKENS", raising=False)
    monkeypatch.delenv("SYNAPS_PROGRAMPLAN_RATE_PER_MIN", raising=False)
    monkeypatch.setenv("SYNAPS_PROGRAMPLAN_JOB_TIMEOUT_S", "7")

    def out_of_time(*_args: object, time_limit_s: float, **_kwargs: object) -> None:
        raise RiskTimeout(time_limit_s)

    monkeypatch.setattr(api, "simulate", out_of_time)
    client = TestClient(api.app, client=("127.0.0.1", 9), base_url="http://127.0.0.1")
    # The plan as it leaves this process: signed when the run signs plans.
    plan_json = json.loads(sealed_json(accepted))
    body = {"program": prog.model_dump(mode="json"), "plan": plan_json, "runs": 5}
    answer = client.post("/risk", json=body)
    assert answer.status_code == 504
    assert "7 с" in answer.json()["detail"] and "runs" in answer.json()["detail"]
