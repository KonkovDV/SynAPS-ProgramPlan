"""What the gates promise holds against edited files, large or slow bodies, crashes and concurrent writers."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import json
import multiprocessing
import re
import zipfile
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from synaps_programplan import api, journal, workbench
from synaps_programplan.auth import TokenStore
from synaps_programplan.cli import main
from synaps_programplan.compiler import compile_program
from synaps_programplan.io import save_plan, save_program
from synaps_programplan.io.plan_mspdi import write_plan_mspdi
from synaps_programplan.isolate import plan_isolated
from synaps_programplan.journal import (
    NOT_WITNESSED,
    JournalError,
    append_decision,
    read_journal,
    seal_journal,
    verify_journal,
    witness_path,
)
from synaps_programplan.model import OKRProgram
from synaps_programplan.planner import SolveConfig, compute_kpi, plan, plan_hash
from synaps_programplan.publish import attestation_error
from synaps_programplan.report import render_html, report_data
from synaps_programplan.result import PlanResult
from synaps_programplan.scenarios import WhatIf, run_scenarios
from synaps_programplan.workbench import LOOPBACK_HOSTS, Workbench, create_app, exposure_refusal
from tests.conftest import START, dep, program, stand, task, uses

LOCAL = "http://127.0.0.1:8765"
KEY = "journal-key"
PROXIED = {"X-Synaps-Proxy-Secret": "s3cret", "X-Remote-User": "ivanov", "X-Remote-Role": "planner"}


@pytest.fixture(autouse=True)
def _no_site_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "SYNAPS_PROGRAMPLAN_TOKENS",
        "SYNAPS_PROGRAMPLAN_PROXY_SECRET",
        "SYNAPS_PROGRAMPLAN_JOURNAL_KEY",
        "SYNAPS_PROGRAMPLAN_RATE_PER_MIN",
    ):
        monkeypatch.delenv(name, raising=False)


def _bench(tmp_path: Path, tokens: str = "") -> tuple[TestClient, Workbench]:
    prog = program(
        [task("a", 3, demands=uses("st")), task("b", 2, demands=uses("st")), task("c", 2)],
        [dep("a", "b")],
        resources=[stand()],
    )
    accepted = plan(prog, SolveConfig(solver="greedy"))
    assert accepted.outcome.ok
    bench = Workbench(
        program=prog,
        plans=[accepted],
        journal=tmp_path / "decisions.jsonl",
        config=SolveConfig(solver="greedy"),
        tokens=TokenStore.parse(tokens),
    )
    return TestClient(create_app(bench), base_url=LOCAL), bench


# ---------- publish gate: the dates themselves are checked ----------


def _overbooked() -> tuple[OKRProgram, PlanResult, PlanResult]:
    """A solved plan, and the same file edited: both stand tasks on one week, hashes and KPI recomputed."""
    prog = program([task("x", 5, demands=uses("st")), task("y", 5, demands=uses("st"))], resources=[stand()])
    honest = plan(prog, SolveConfig(solver="greedy"))
    assert honest.outcome.ok
    edited = honest.model_copy(deep=True)
    for row in edited.tasks:
        row.end_index -= row.start_index
        row.start_index = 0
        row.start, row.finish = START, date(2026, 10, 9)
        row.shift_wd = None
    edited.kpi = compute_kpi(prog, compile_program(prog), edited.tasks)
    edited.evidence["plan_hash"] = plan_hash(edited)
    return prog, honest, edited


def test_a_plan_with_recomputed_hashes_is_still_checked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    prog, honest, edited = _overbooked()
    assert attestation_error(prog, honest) is None
    error = attestation_error(prog, edited)
    assert error is not None
    assert "independent check" in error and "CAPACITY_EXCEEDED" in error

    program_path, plan_path = tmp_path / "program.json", tmp_path / "plan.json"
    save_program(prog, program_path)
    save_plan(edited, plan_path)
    exported = tmp_path / "plan.xml"
    assert main(["export", str(program_path), str(plan_path), "--out", str(exported)]) == 1
    assert not exported.exists()
    capsys.readouterr()
    assert main(["report", str(program_path), str(plan_path), "--out", str(tmp_path / "r.html")]) == 1
    summary = json.loads(capsys.readouterr().out)
    assert summary["accepted"] == 0
    assert summary["rejected"][0]["scenario"] == edited.scenario_id
    shown = report_data(prog, [edited], analysis=None)["scenarios"][0]
    assert shown["ok"] is False and "tasks" not in shown

    checked = TestClient(api.app, client=("127.0.0.1", 50000), base_url=LOCAL).post(
        "/check", json={"program": prog.model_dump(mode="json"), "plan": edited.model_dump(mode="json")}
    )
    assert checked.status_code == 409


# ---------- isolated solve: a large plan does not stall the pipe ----------


def test_a_plan_larger_than_the_pipe_buffer_comes_back_from_the_solver_process() -> None:
    count = 250
    prog = program(
        [task(f"t{i}", 1 + i % 3) for i in range(count)],
        [dep(f"t{i}", f"t{i + 10}") for i in range(count - 10)],
    )
    config = SolveConfig(solver="greedy", time_limit_s=5)
    isolated = plan_isolated(prog, config, memory_mb=2048, timeout_s=15)
    assert len(isolated.model_dump_json()) > 64 * 1024
    assert isolated.outcome.ok
    assert isolated.evidence["plan_hash"] == plan(prog, config).evidence["plan_hash"]


# ---------- request gates: identity, size and media type before the body ----------


def _send(app: Any, method: str, path: str, headers: dict[str, str], chunks: int) -> tuple[int, int]:
    """Status of a request whose body arrives in 100-byte chunks, and how many chunks the app read."""
    read = 0

    async def receive() -> dict[str, Any]:
        nonlocal read
        if read < chunks:
            read += 1
            return {"type": "http.request", "body": b"x" * 100, "more_body": read < chunks}
        return {"type": "http.disconnect"}

    statuses: list[int] = []

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            statuses.append(message["status"])

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "root_path": "",
        "headers": [(name.encode("latin-1"), value.encode("latin-1")) for name, value in headers.items()],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 8765),
    }
    asyncio.run(app(scope, receive, send))
    return statuses[0], read


JSON_BODY = {"host": "127.0.0.1:8765", "content-type": "application/json"}


def test_api_stops_reading_a_body_without_length_at_the_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api, "MAX_BODY_BYTES", 1000)
    status, read = _send(api.app, "POST", "/solve", JSON_BODY, chunks=500)
    assert status == 413
    assert read <= 11


def test_api_answers_from_the_headers_without_reading_the_body(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api, "MAX_BODY_BYTES", 1000)
    assert _send(api.app, "POST", "/solve", {**JSON_BODY, "content-length": "50000"}, chunks=500) == (413, 0)
    assert _send(api.app, "POST", "/solve", {"host": "127.0.0.1:8765"}, chunks=5) == (415, 0)
    plain = {"host": "127.0.0.1:8765", "content-type": "text/plain"}
    assert _send(api.app, "POST", "/solve", plain, chunks=5) == (415, 0)
    monkeypatch.setenv("SYNAPS_PROGRAMPLAN_TOKENS", "secret=planner:ivanov")
    assert _send(api.app, "POST", "/solve", JSON_BODY, chunks=500) == (401, 0)


def test_workbench_caps_the_body_and_answers_from_the_headers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workbench, "MAX_BODY_BYTES", 1000)
    client, bench = _bench(tmp_path)
    app = client.app
    status, read = _send(app, "POST", "/api/check", JSON_BODY, chunks=500)
    assert status == 413
    assert read <= 11
    assert _send(app, "POST", "/api/check", {**JSON_BODY, "content-length": "50000"}, chunks=500) == (413, 0)
    assert _send(app, "POST", "/api/decisions", {"host": "127.0.0.1:8765"}, chunks=5) == (415, 0)
    form = {"host": "127.0.0.1:8765", "content-type": "application/x-www-form-urlencoded"}
    assert _send(app, "POST", "/api/decisions", form, chunks=5) == (415, 0)
    small = client.post("/api/check", json={"scenario": bench.plans[0].scenario_id, "moves": {}})
    assert small.status_code == 200

    guarded, _ = _bench(tmp_path, "pt=planner:ivanov")
    assert _send(guarded.app, "POST", "/api/decisions", JSON_BODY, chunks=500) == (401, 0)


def test_a_cross_site_form_cannot_record_a_decision(tmp_path: Path) -> None:
    client, bench = _bench(tmp_path)
    body = json.dumps({"scenario": bench.plans[0].scenario_id, "action": "accept", "reason": "берём"})
    for content_type in (None, "text/plain", "application/x-www-form-urlencoded", "multipart/form-data"):
        headers = {"content-type": content_type} if content_type else {}
        response = client.post("/api/decisions", content=body.encode("utf-8"), headers=headers)
        assert response.status_code == 415, content_type
    assert read_journal(bench.journal) == []
    json_headers = {"content-type": "application/json"}
    assert (
        client.post("/api/decisions", content=body.encode("utf-8"), headers=json_headers).status_code == 200
    )


@pytest.mark.parametrize("tokens", ["", "pt=planner:ivanov"])
def test_with_a_proxy_secret_only_the_proxy_is_a_way_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tokens: str
) -> None:
    monkeypatch.setenv("SYNAPS_PROGRAMPLAN_PROXY_SECRET", "s3cret")
    client, bench = _bench(tmp_path, tokens)
    bearer = {"Authorization": "Bearer pt"}
    assert client.get("/").status_code == 401
    assert client.get("/api/data").status_code == 401
    assert client.get("/api/data", headers=bearer).status_code == 401
    check = {"scenario": bench.plans[0].scenario_id, "moves": {}}
    assert client.post("/api/check", json=check, headers=bearer).status_code == 401
    assert client.get("/api/data", headers={**PROXIED, "X-Synaps-Proxy-Secret": "nope"}).status_code == 401
    proxied = client.get("/api/data", headers=PROXIED)
    assert proxied.status_code == 200
    assert proxied.json()["workbench"]["user"] == "ivanov"
    assert client.get("/", headers=PROXIED).status_code == 200


def test_testserver_is_not_a_loopback_name(tmp_path: Path) -> None:
    assert "testserver" not in LOOPBACK_HOSTS
    assert exposure_refusal("testserver", authenticated=False, tls=False) is not None
    client, _ = _bench(tmp_path)
    assert client.get("/api/data", headers={"host": "testserver"}).status_code == 400
    assert client.get("/api/data").status_code == 200


def test_repair_with_an_unknown_task_is_refused_before_any_work(tmp_path: Path) -> None:
    client, bench = _bench(tmp_path)
    response = client.post(
        "/api/repair", json={"scenario": bench.plans[0].scenario_id, "moves": {"zz": "2026-10-12"}}
    )
    assert response.status_code == 422
    assert "zz" in response.json()["detail"]
    assert len(bench.plans) == 1
    assert read_journal(bench.journal) == []


def test_a_what_if_plan_is_not_exported_or_accepted_by_the_workbench(tmp_path: Path) -> None:
    # Its change comes from its own file: exported or accepted, a plan of another
    # program would leave the workbench as a plan of this one.
    prog = program(
        [
            task("a", 5, demands=uses("st")),
            task("b", 5, demands=uses("st"), deadline=date(2026, 10, 16)),
            task("m", 0),
        ],
        [dep("b", "m")],
        resources=[stand()],
    )
    what_if = WhatIf(label="второй стенд", add_capacity={"st": 1}, move_deadline={"b": date(2026, 10, 30)})
    scenarios = run_scenarios(prog, SolveConfig(solver="greedy"), what_ifs=[what_if])
    base = next(p for p in scenarios.plans if p.outcome.ok and not p.metadata.get("what_if"))
    changed = next(p for p in scenarios.plans if p.outcome.ok and p.metadata.get("what_if"))
    bench = Workbench(program=prog, plans=[base, changed], journal=tmp_path / "decisions.jsonl")
    client = TestClient(create_app(bench), base_url=LOCAL)
    for suffix in ("", "/mspdi", "/xlsx"):
        refused = client.get(f"/api/plans/{changed.scenario_id}{suffix}")
        assert refused.status_code == 409
        assert "что если" in refused.json()["detail"]
    decided = client.post(
        "/api/decisions", json={"scenario": changed.scenario_id, "action": "accept", "reason": "берём"}
    )
    assert decided.status_code == 409
    assert client.get(f"/api/plans/{base.scenario_id}/mspdi").status_code == 200
    row = next(
        r for r in client.get("/api/data").json()["comparison"] if r["scenario"] == changed.scenario_id
    )
    assert row["ok"] is True
    assert any(part.endswith(": +1 шт.") for part in row["what_if"])


# ---------- decision journal: signed witness, crashes, several writers ----------


def _decide(path: Path, key: str | None = None, reason: str = "берём") -> dict[str, Any]:
    return append_decision(
        path,
        action="accept",
        user="ivanov",
        role="manager",
        scenario_id="A",
        plan_hash="h",
        input_hash="i",
        reason=reason,
        key=key,
    )


def _keep_first(path: Path, count: int) -> None:
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    path.write_text("".join(lines[:count]), encoding="utf-8")


def test_with_a_key_a_cut_tail_needs_a_witness_only_the_key_can_write(tmp_path: Path) -> None:
    path = tmp_path / "decisions.jsonl"
    for _ in range(3):
        _decide(path, KEY)
    assert verify_journal(path, key=KEY).ok
    _keep_first(path, 2)
    head = read_journal(path)[-1]["hash"]
    witness = witness_path(path)
    witness.write_text(json.dumps({"records": 2, "hash": head}), encoding="utf-8")
    unsigned = verify_journal(path, key=KEY)
    assert not unsigned.ok and "unsigned" in unsigned.reason
    witness.write_text(json.dumps({"records": 2, "hash": head, "sig": "0" * 64}), encoding="utf-8")
    forged = verify_journal(path, key=KEY)
    assert not forged.ok and "journal key" in forged.reason
    with pytest.raises(JournalError):
        _decide(path, KEY)
    assert len(read_journal(path)) == 2


def test_seal_does_not_make_a_cut_signed_journal_the_new_head(tmp_path: Path) -> None:
    path = tmp_path / "decisions.jsonl"
    for _ in range(3):
        _decide(path, KEY)
    anchor = read_journal(path)[-1]["hash"]
    _keep_first(path, 2)
    witness_path(path).unlink()
    assert not verify_journal(path, key=KEY).ok
    refused = seal_journal(path, key=KEY)
    assert not refused.ok and "--anchor" in refused.reason
    assert not seal_journal(path).ok
    assert not seal_journal(path, key=KEY, anchor=anchor).ok
    assert not witness_path(path).exists()


def test_an_unsigned_witness_of_a_signed_journal_is_signed_against_the_anchor(tmp_path: Path) -> None:
    path = tmp_path / "decisions.jsonl"
    for _ in range(2):
        _decide(path, KEY)
    anchor = read_journal(path)[-1]["hash"]
    # The witness as versions without witness signatures wrote it.
    witness_path(path).write_text(json.dumps({"hash": anchor, "records": 2}) + "\n", encoding="utf-8")
    assert verify_journal(path).ok
    assert not verify_journal(path, key=KEY).ok
    assert not seal_journal(path, key=KEY).ok
    sealed = seal_journal(path, key=KEY, anchor=anchor)
    assert sealed.ok, sealed.reason
    assert verify_journal(path, key=KEY, anchor=anchor).ok
    _decide(path, KEY)
    assert verify_journal(path, key=KEY).records == 3


class _Stopped(Exception):
    """The writing process ended here."""


@pytest.mark.parametrize("key", [None, KEY])
def test_a_writer_stopped_before_the_witness_leaves_a_journal_that_verifies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str | None
) -> None:
    path = tmp_path / "decisions.jsonl"
    _decide(path, key)

    def stop(*_args: Any, **_kwargs: Any) -> None:
        raise _Stopped

    with monkeypatch.context() as patch:
        patch.setattr(journal, "_write_witness", stop)
        with pytest.raises(_Stopped):
            _decide(path, key)
    # Without the key every check also says that it did not check authenticity.
    unkeyed = journal.AUTHENTICITY_NOT_CHECKED if key is None else ""
    behind = verify_journal(path, key=key)
    assert behind.ok and behind.records == 2
    assert behind.note == "; ".join(filter(None, [NOT_WITNESSED, unkeyed]))
    sealed = seal_journal(path, key=key)
    assert sealed.ok and sealed.note
    assert verify_journal(path, key=key).note == unkeyed

    with monkeypatch.context() as patch:
        patch.setattr(journal, "_write_witness", stop)
        with pytest.raises(_Stopped):
            _decide(path, key)
    _decide(path, key)
    caught_up = verify_journal(path, key=key)
    assert caught_up.ok and caught_up.records == 4 and caught_up.note == unkeyed


def test_a_writer_stopped_before_its_first_witness_leaves_a_journal_that_verifies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "decisions.jsonl"
    write_witness = journal._write_witness
    calls: list[int] = []

    def first_only(target: Path, records: int, head: str, key: str | None) -> None:
        calls.append(records)
        if len(calls) > 1:
            raise _Stopped
        write_witness(target, records, head, key)

    with monkeypatch.context() as patch:
        patch.setattr(journal, "_write_witness", first_only)
        with pytest.raises(_Stopped):
            _decide(path, KEY)
    assert calls == [0, 1]
    check = verify_journal(path, key=KEY)
    assert check.ok and check.records == 1 and check.note == NOT_WITNESSED


def _append_many(path: str, count: int, start: Any) -> None:
    start.wait()
    for number in range(count):
        append_decision(
            Path(path),
            action="check",
            user="ivanov",
            role="planner",
            scenario_id="A",
            plan_hash=None,
            input_hash=None,
            reason=str(number),
        )


def test_writers_in_several_processes_keep_one_chain(tmp_path: Path) -> None:
    path = tmp_path / "decisions.jsonl"
    context = multiprocessing.get_context("spawn")
    start = context.Barrier(3)
    writers = [context.Process(target=_append_many, args=(str(path), 30, start)) for _ in range(3)]
    for writer in writers:
        writer.start()
    for writer in writers:
        writer.join(120)
    assert [writer.exitcode for writer in writers] == [0, 0, 0]
    check = verify_journal(path)
    assert check.ok and check.records == 90 and check.note == journal.AUTHENTICITY_NOT_CHECKED, check.reason
    assert sorted(item.name for item in tmp_path.iterdir()) == ["decisions.jsonl", "decisions.jsonl.head"]


def test_a_reason_with_a_line_separator_stays_one_record(tmp_path: Path) -> None:
    path = tmp_path / "decisions.jsonl"
    _decide(path, reason="сроки сдвинуты")
    _decide(path)
    assert read_journal(path)[0]["reason"] == "сроки сдвинуты"
    assert verify_journal(path).records == 2


# ---------- report template: a name is text, never a slot ----------


@pytest.mark.parametrize("slot", ["__DATA__", "__TITLE__", "__SCRIPT_SRC__"])
def test_a_name_that_spells_a_template_slot_stays_text(slot: str) -> None:
    name = f"Программа {slot} <b>"
    page = render_html(
        {"program": {"id": "p", "name": name}, "projects": [], "resources": [], "scenarios": []}
    )
    title = re.search(r"<title>(.*?)</title>", page, re.DOTALL)
    assert title is not None
    assert title.group(1) == html.escape(f"Сводный план программы ОКР — {name}")
    marker = '<script type="application/json" id="data">'
    assert page.count(marker) == 1
    blob = page[page.index(marker) + len(marker) : page.index("</script>", page.index(marker))]
    assert json.loads(blob)["program"]["name"] == name
    policy = re.search(r'Content-Security-Policy" content="([^"]+)"', page)
    assert policy is not None
    for body in re.findall(r"<script\b[^>]*>(.*?)</script>", page, re.DOTALL):
        digest = base64.b64encode(hashlib.sha256(body.encode("utf-8")).digest()).decode("ascii")
        assert f"'sha256-{digest}'" in policy.group(1)
    stamped = render_html(
        {"program": {"id": "p", "name": name}, "projects": [], "resources": []}, nonce="ab12"
    )
    assert stamped.count(marker.replace("<script ", '<script nonce="ab12" ')) == 1


# ---------- command line: an unreadable file is an input error ----------


def _mspdi(tmp_path: Path) -> Path:
    prog = program([task("a", 2)])
    path = tmp_path / "project.xml"
    write_plan_mspdi(prog, plan(prog, SolveConfig(solver="greedy")), path)
    return path


def _xer_without_project_id() -> str:
    def table(name: str, fields: list[str], rows: list[list[str]]) -> list[str]:
        return [f"%T\t{name}", "%F\t" + "\t".join(fields), *("%R\t" + "\t".join(row) for row in rows)]

    lines = ["ERMHDR\t19.12\t2026-10-01\tProject\tadmin\tdb\tProject Management\tRUB"]
    lines += table("PROJECT", ["proj_short_name", "plan_start_date"], [["OKR-D", "2026-10-05 08:00"]])
    lines += table("CALENDAR", ["clndr_id", "clndr_name", "day_hr_cnt"], [["10", "Standard", "8"]])
    lines += table(
        "TASK",
        ["task_id", "proj_id", "clndr_id", "task_code", "task_name", "task_type", "status_code"],
        [["1", "1", "10", "D10", "T", "TT_Task", "TK_NotStart"]],
    )
    return "\r\n".join([*lines, "%E"]) + "\r\n"


def _unreadable(tmp_path: Path, case: str) -> list[str]:
    out = str(tmp_path / "program.json")
    if case == "malformed MSPDI":
        broken = tmp_path / "broken.xml"
        broken.write_text('<?xml version="1.0"?><Project><Name>x</Name>', encoding="utf-8")
        return ["import", str(broken), "--out", out]
    if case == "zip that is not a workbook":
        book = tmp_path / "book.xlsx"
        with zipfile.ZipFile(book, "w") as archive:
            archive.writestr("word/document.xml", "<w/>")
        return ["import", str(book), "--out", out]
    if case == "XER without proj_id":
        xer = tmp_path / "project.xer"
        xer.write_text(_xer_without_project_id(), encoding="utf-8")
        return ["import", str(xer), "--out", out]
    if case in ("links without dst_uid", "empty links"):
        links = tmp_path / "links.csv"
        text = "src_project,src_uid,dst_project\nokr1,1,okr1\n" if case == "links without dst_uid" else ""
        links.write_text(text, encoding="utf-8")
        return ["import", str(_mspdi(tmp_path)), "--links", str(links), "--out", out]
    if case == "directory as program":
        return ["solve", str(tmp_path), "--out", out]
    if case == "what-if file is not a list":
        program_path, what_if = tmp_path / "in.json", tmp_path / "what_if.json"
        save_program(program([task("a", 2)]), program_path)
        what_if.write_text(json.dumps({"label": "x"}), encoding="utf-8")
        return ["scenarios", str(program_path), "--out-dir", str(tmp_path / "s"), "--what-if", str(what_if)]
    if case == "journal line that is not an object":
        decisions = tmp_path / "decisions.jsonl"
        decisions.write_text("[1, 2]\n", encoding="utf-8")
        return ["journal", str(decisions)]
    if case == "moves naming an unknown task":
        prog = program([task("a", 2)])
        program_path, plan_path, moves = tmp_path / "in.json", tmp_path / "plan.json", tmp_path / "moves.json"
        save_program(prog, program_path)
        save_plan(plan(prog, SolveConfig(solver="greedy")), plan_path)
        moves.write_text(json.dumps({"moves": {"zz": "2026-10-12"}}), encoding="utf-8")
        return ["replan", str(program_path), str(plan_path), "--moves", str(moves), "--out", out]
    raise AssertionError(case)


@pytest.mark.parametrize(
    "case",
    [
        "malformed MSPDI",
        "zip that is not a workbook",
        "XER without proj_id",
        "links without dst_uid",
        "empty links",
        "directory as program",
        "what-if file is not a list",
        "journal line that is not an object",
        "moves naming an unknown task",
    ],
)
def test_an_unreadable_input_file_is_a_coded_input_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], case: str
) -> None:
    argv = _unreadable(tmp_path, case)
    capsys.readouterr()
    assert main(argv) == 2
    error = capsys.readouterr().err
    assert "SynAPS-ProgramPlan: input error:" in error
    assert "Traceback" not in error
