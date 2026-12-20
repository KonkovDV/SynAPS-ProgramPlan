"""Regressions of the red-team review of 20.12.2026 (docs/audit-2026-12.md, section 2.8)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from synaps_programplan.auth import proxy_principal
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
