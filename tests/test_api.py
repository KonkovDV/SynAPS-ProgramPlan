from __future__ import annotations

from collections.abc import Iterator
from datetime import date

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.requests import Request

from synaps_programplan import api
from synaps_programplan.api import app
from synaps_programplan.isolate import ComputeTimeout
from synaps_programplan.model import MAX_RESOURCE_DAYS, OKRProgram, planning_workdays, resource_days
from synaps_programplan.synthetic import SyntheticSpec, generate
from tests.conftest import dep, program, stand, task

# A local client: loopback peer, loopback host name, nothing forwarded.
LOCAL = "http://127.0.0.1"
client = TestClient(app, client=("127.0.0.1", 50000), base_url=LOCAL)
SITE_SETTINGS = (
    "SYNAPS_PROGRAMPLAN_TOKENS",
    "SYNAPS_PROGRAMPLAN_RATE_PER_MIN",
    "SYNAPS_PROGRAMPLAN_MEMORY_MB",
    "SYNAPS_PROGRAMPLAN_MAX_JOBS",
    "SYNAPS_PROGRAMPLAN_JOB_TIMEOUT_S",
    "SYNAPS_PROGRAMPLAN_MAX_RISK_WORK",
    "SYNAPS_PROGRAMPLAN_MAX_RESOURCE_DAYS",
)


@pytest.fixture(autouse=True)
def _no_site_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in SITE_SETTINGS:
        monkeypatch.delenv(name, raising=False)
    api._HITS.clear()
    api._USER_HITS.clear()
    yield
    api._HITS.clear()
    api._USER_HITS.clear()


def _body(prog) -> dict:
    return prog.model_dump(mode="json")


def test_version_names_the_product() -> None:
    response = client.get("/version")
    assert response.status_code == 200
    assert response.json()["name"] == "SynAPS-ProgramPlan"


def test_solve_rejects_an_impossible_deadline() -> None:
    prog = program([task("a", 5, deadline=date(2026, 10, 6))])
    response = client.post("/solve", json={"program": _body(prog), "solver": "cpsat", "time_limit_s": 5})
    assert response.status_code == 409
    body = response.json()["detail"]
    assert body["accepted"] is False
    assert body["result"]["outcome"]["ok"] is False


def test_solve_and_risk_on_a_chain() -> None:
    prog = program([task("a", 2), task("b", 2)], [dep("a", "b")])
    solved = client.post("/solve", json={"program": _body(prog), "solver": "greedy"})
    assert solved.status_code == 200
    assert solved.json()["accepted"] is True
    risk = client.post(
        "/risk",
        json={"program": _body(prog), "plan": solved.json()["result"], "runs": 5, "seed": 1},
    )
    assert risk.status_code == 200
    assert risk.json()["scheduled_runs"] == 5
    assert "не доказанная вероятность" in risk.json()["note"]
    checked = client.post("/check", json={"program": _body(prog), "plan": solved.json()["result"]})
    assert checked.json() == {"ok": True, "hard": 0, "violations": []}
    moved = client.post(
        "/check",
        json={"program": _body(prog), "plan": solved.json()["result"], "moves": {"b": "2026-10-05"}},
    )
    assert moved.status_code == 409 and moved.json()["detail"]["hard"] >= 1
    assert moved.json()["detail"]["ok"] is False
    unknown = client.post(
        "/check", json={"program": _body(prog), "plan": solved.json()["result"], "moves": {"z": "2026-10-05"}}
    )
    assert unknown.status_code == 422


def test_remote_client_without_a_token_is_refused(monkeypatch) -> None:
    monkeypatch.delenv("SYNAPS_PROGRAMPLAN_TOKENS", raising=False)
    remote = TestClient(app, client=("203.0.113.8", 9))
    assert remote.get("/version").status_code == 401
    local = TestClient(app, client=("127.0.0.1", 9), base_url=LOCAL)
    assert local.get("/version").status_code == 200


def test_remote_bearer_over_plain_http_is_refused(monkeypatch) -> None:
    monkeypatch.setenv("SYNAPS_PROGRAMPLAN_TOKENS", "secret=planner:ivanov")
    remote = TestClient(app, client=("203.0.113.8", 9))
    refused = remote.get("/version", headers={"Authorization": "Bearer secret"})
    assert refused.status_code == 401
    assert "HTTPS" in refused.json()["detail"]


def test_remote_bearer_over_https_is_answered(monkeypatch) -> None:
    monkeypatch.setenv("SYNAPS_PROGRAMPLAN_TOKENS", "secret=planner:ivanov")
    remote = TestClient(app, client=("203.0.113.8", 9), base_url="https://testserver")
    assert remote.get("/version").status_code == 401
    allowed = remote.get("/version", headers={"Authorization": "Bearer secret"})
    assert allowed.status_code == 200


def test_rate_limit_refuses_the_next_request(monkeypatch) -> None:
    monkeypatch.setenv("SYNAPS_PROGRAMPLAN_RATE_PER_MIN", "1")
    api._HITS.clear()
    local = TestClient(app, client=("127.0.0.1", 9), base_url=LOCAL)
    assert local.get("/version").status_code == 200
    assert local.get("/version").status_code == 429
    api._HITS.clear()


def test_the_workbench_does_not_import_the_compute_api() -> None:
    from pathlib import Path

    source = Path("src/synaps_programplan/workbench.py").read_text(encoding="utf-8")
    assert "synaps_programplan.api" not in source
    assert "import api" not in source


def test_oversized_body_is_refused(monkeypatch) -> None:
    monkeypatch.setattr(api, "MAX_BODY_BYTES", 32)
    response = client.post("/version", content=b"x" * 64)
    assert response.status_code == 413


# ---------- who is local, who needs a token ----------


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"])
def test_no_documentation_page_or_schema_is_served(path: str) -> None:
    assert client.get(path).status_code == 404


@pytest.mark.parametrize("host", ["localhost", "LOCALHOST:8000", "127.0.0.1:8765", "[::1]", "[::1]:8000"])
def test_a_loopback_peer_that_asks_for_a_loopback_host_is_local(host: str) -> None:
    assert client.get("/version", headers={"Host": host}).status_code == 200


@pytest.mark.parametrize(
    "host", ["evil.example", "testserver", "127.0.0.1.evil.example", "localhost.evil.example:80", "[::1"]
)
def test_a_loopback_peer_that_asks_for_another_host_is_not_local(host: str) -> None:
    # A page whose name resolves to 127.0.0.1 (DNS rebinding) sends its own name in Host.
    assert client.get("/version", headers={"Host": host}).status_code == 401


@pytest.mark.parametrize(
    "header",
    [("X-Forwarded-For", "127.0.0.1"), ("Forwarded", "for=127.0.0.1"), ("X-Real-IP", "127.0.0.1")],
)
def test_a_request_forwarded_by_a_proxy_on_this_machine_is_not_local(header: tuple[str, str]) -> None:
    assert client.get("/version", headers=dict([header])).status_code == 401


@pytest.mark.parametrize("peer", ["::1", "::ffff:127.0.0.1", "127.0.0.2"])
def test_every_loopback_address_is_a_local_peer(peer: str) -> None:
    assert TestClient(app, client=(peer, 9), base_url=LOCAL).get("/version").status_code == 200


def test_a_remote_peer_that_names_localhost_is_not_local() -> None:
    remote = TestClient(app, client=("203.0.113.8", 9), base_url="http://localhost")
    assert remote.get("/version").status_code == 401


def test_two_host_headers_are_not_local() -> None:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/version",
        "query_string": b"",
        "client": ("127.0.0.1", 9),
        "headers": [(b"host", b"localhost"), (b"host", b"evil.example")],
    }
    assert api._is_local(Request(scope)) is False
    scope["headers"] = [(b"host", b"localhost")]
    assert api._is_local(Request(scope)) is True


def test_a_forwarded_request_with_a_token_over_https_is_answered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SYNAPS_PROGRAMPLAN_TOKENS", "alpha=planner:ivanov")
    proxied = TestClient(app, client=("127.0.0.1", 9), base_url="https://compute.example")
    headers = {"X-Forwarded-For": "203.0.113.8", "Authorization": "Bearer alpha"}
    assert proxied.get("/version", headers=headers).status_code == 200
    assert proxied.get("/version", headers={"X-Forwarded-For": "203.0.113.8"}).status_code == 401


# ---------- rate limit ----------


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_the_rate_limit_counts_users_after_the_token_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SYNAPS_PROGRAMPLAN_TOKENS", "alpha=planner:ivanov,beta=observer:petrov")
    monkeypatch.setenv("SYNAPS_PROGRAMPLAN_RATE_PER_MIN", "2")
    remote = TestClient(app, client=("203.0.113.8", 9), base_url="https://compute.example")
    # Refused requests spend the budget of their address, not the budget of a user.
    assert [remote.get("/version", headers=_bearer("wrong")).status_code for _ in range(3)] == [401, 401, 429]
    assert [remote.get("/version", headers=_bearer("alpha")).status_code for _ in range(3)] == [200, 200, 429]
    # Another user behind the same address has a budget of its own...
    assert remote.get("/version", headers=_bearer("beta")).status_code == 200
    # ...and one user from another address still has one budget.
    elsewhere = TestClient(app, client=("198.51.100.7", 9), base_url="https://compute.example")
    assert elsewhere.get("/version", headers=_bearer("alpha")).status_code == 429


def test_the_rate_table_forgets_idle_addresses_and_holds_a_bounded_number(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(api, "MAX_RATE_KEYS", 3)
    table = api._HITS
    for index in range(5):
        assert api._admit(table, f"198.51.100.{index}", 1, api.MAX_RATE_KEYS, now=100.0 + index)
    assert list(table) == ["198.51.100.2", "198.51.100.3", "198.51.100.4"]
    assert not api._admit(table, "198.51.100.4", 1, api.MAX_RATE_KEYS, now=104.5)
    # A minute after their last request the addresses have nothing left in the window.
    assert api._admit(table, "198.51.100.9", 1, api.MAX_RATE_KEYS, now=165.0)
    assert list(table) == ["198.51.100.9"]


def test_requests_from_many_addresses_hold_a_bounded_rate_table(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SYNAPS_PROGRAMPLAN_RATE_PER_MIN", "5")
    monkeypatch.setattr(api, "MAX_RATE_KEYS", 100)
    for index in range(1000):
        scope = {"type": "http", "headers": [], "client": (f"2001:db8::{index:x}", 9)}
        assert api._too_many_requests(Request(scope)) is None
    assert len(api._HITS) == 100


# ---------- what one request may cost ----------


def test_resources_times_working_days_past_the_limit_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    prog = program([task("a", 2), task("b", 2)], [dep("a", "b")], resources=[stand("s1"), stand("s2")])
    product = resource_days(prog)
    assert product == 2 * planning_workdays(prog)
    monkeypatch.setenv("SYNAPS_PROGRAMPLAN_MAX_RESOURCE_DAYS", str(product - 1))
    with pytest.raises(ValidationError, match="ресурсо-дней"):
        OKRProgram.model_validate(_body(prog))
    refused = client.post("/analyze", json=_body(prog))
    assert refused.status_code == 422
    detail = refused.json()["detail"]
    assert "2 ресурсов" in detail and "SYNAPS_PROGRAMPLAN_MAX_RESOURCE_DAYS" in detail
    monkeypatch.setenv("SYNAPS_PROGRAMPLAN_MAX_RESOURCE_DAYS", str(product))
    assert client.post("/analyze", json=_body(prog)).status_code == 200


def test_a_risk_request_past_the_work_limit_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    prog = program([task("a", 2), task("b", 2)], [dep("a", "b")])
    solved = client.post("/solve", json={"program": _body(prog), "solver": "greedy"}).json()["result"]
    work = api.risk_work(prog, 50)
    assert work == 50 * (2 + 1)  # one pass per run (no drivers) over two tasks and one link
    monkeypatch.setenv("SYNAPS_PROGRAMPLAN_MAX_RISK_WORK", str(work - 1))
    refused = client.post("/risk", json={"program": _body(prog), "plan": solved, "runs": 50})
    assert refused.status_code == 422
    assert "runs" in refused.json()["detail"]
    assert "SYNAPS_PROGRAMPLAN_MAX_RISK_WORK" in refused.json()["detail"]
    monkeypatch.setenv("SYNAPS_PROGRAMPLAN_MAX_RISK_WORK", str(work))
    assert client.post("/risk", json={"program": _body(prog), "plan": solved, "runs": 50}).status_code == 200


def test_the_demo_program_stays_well_inside_the_limits() -> None:
    demo = generate(SyntheticSpec(projects=4, deadline_slack=3.0))
    assert resource_days(demo) * 100 < MAX_RESOURCE_DAYS
    # The largest risk request the API takes (2 000 runs) on the demo, with room to spare.
    assert api.risk_work(demo, 2000) * 2 < api.MAX_RISK_WORK


def test_a_computation_past_the_free_slots_is_answered_503(monkeypatch: pytest.MonkeyPatch) -> None:
    body = _body(program([task("a", 1)]))
    monkeypatch.setattr(api, "_running", api.MAX_JOBS)
    busy = client.post("/analyze", json=body)
    assert busy.status_code == 503
    assert busy.headers["retry-after"] == "5"
    assert "SYNAPS_PROGRAMPLAN_MAX_JOBS" in busy.json()["detail"]
    assert client.get("/version").status_code == 200  # no computation, no slot
    monkeypatch.setenv("SYNAPS_PROGRAMPLAN_MAX_JOBS", str(api.MAX_JOBS + 1))
    assert client.post("/analyze", json=body).status_code == 200
    assert api._running == api.MAX_JOBS


def test_an_unreadable_body_is_a_422_list_that_does_not_echo_the_input() -> None:
    response = client.post("/solve", json={"solver": "greedy", "note": "секрет" * 50})
    assert response.status_code == 422
    errors = response.json()["detail"]
    assert errors[0]["loc"] == ["body", "program"]
    assert errors[0]["type"] == "missing"
    assert "секрет" not in response.text
    assert (
        client.post("/analyze", content=b"{", headers={"content-type": "application/json"}).status_code == 422
    )
    assert client.post("/analyze", json=[1, 2]).status_code == 422
    assert client.post("/solve", json={"program": {}, "solver": "other"}).status_code == 422


# ---------- the child process ----------


def test_with_a_memory_cap_every_computation_runs_in_a_child_process(monkeypatch: pytest.MonkeyPatch) -> None:
    prog = program([task("a", 2), task("b", 2)], [dep("a", "b")])
    solved = client.post("/solve", json={"program": _body(prog), "solver": "greedy"}).json()["result"]
    requests = {
        "analyze": _body(prog),
        "check": {"program": _body(prog), "plan": solved},
        "risk": {"program": _body(prog), "plan": solved, "runs": 5, "seed": 1},
    }
    inline = {path: client.post(f"/{path}", json=body).json() for path, body in requests.items()}
    jobs: list[str] = []
    isolated = api.run_isolated

    def watched(job, payload, **limits):  # type: ignore[no-untyped-def]
        jobs.append(job.args[0])
        return isolated(job, payload, **limits)

    monkeypatch.setattr(api, "run_isolated", watched)
    monkeypatch.setenv("SYNAPS_PROGRAMPLAN_MEMORY_MB", "1024")
    for path, body in requests.items():
        answer = client.post(f"/{path}", json=body)
        assert answer.status_code == 200
        assert answer.json() == inline[path]
    solve = client.post("/solve", json={"program": _body(prog), "solver": "greedy"})
    assert solve.status_code == 200
    assert solve.json()["result"]["evidence"]["plan_hash"] == solved["evidence"]["plan_hash"]
    refused = client.post("/solve", json={"program": _body(prog), "solver": "other"})
    assert refused.status_code == 422
    assert jobs == ["analyze", "check", "risk", "solve", "solve"]


def test_a_child_past_the_memory_cap_is_answered_503(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SYNAPS_PROGRAMPLAN_MEMORY_MB", "1")
    refused = client.post("/analyze", json=_body(program([task("a", 1)])))
    assert refused.status_code == 503
    assert "1 МиБ" in refused.json()["detail"]
    monkeypatch.setenv("SYNAPS_PROGRAMPLAN_MEMORY_MB", "много")
    assert client.post("/analyze", json=_body(program([task("a", 1)]))).status_code == 500


@pytest.mark.parametrize(
    ("failure", "status", "says"),
    [
        (ComputeTimeout(38), 504, "лимит решателя"),
        (ComputeTimeout(150), 504, "SYNAPS_PROGRAMPLAN_JOB_TIMEOUT_S"),
        (MemoryError("compute process exceeded 512 MiB"), 503, "512 МиБ"),
        (RuntimeError("compute process exited with code -9"), 500, "code -9"),
    ],
)
def test_how_the_child_process_ended_is_the_status(
    monkeypatch: pytest.MonkeyPatch, failure: Exception, status: int, says: str
) -> None:
    def fails(*_args: object, **_limits: object) -> bytes:
        raise failure

    monkeypatch.setattr(api, "run_isolated", fails)
    monkeypatch.setenv("SYNAPS_PROGRAMPLAN_MEMORY_MB", "512")
    answer = client.post("/analyze", json=_body(program([task("a", 1)])))
    assert answer.status_code == status
    assert says in answer.json()["detail"]
    assert api._running == 0


def test_a_streamed_body_past_the_cap_is_refused_while_it_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api, "MAX_BODY_BYTES", 32)
    chunks = iter([b'{"program": ', b"[" + b"0," * 40 + b"0]}"])
    response = client.post("/analyze", content=chunks, headers={"content-type": "application/json"})
    assert response.status_code == 413
    assert api._running == 0
