from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import date

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.requests import Request

from synaps_programplan import api
from synaps_programplan.api import app
from synaps_programplan.isolate import ComputeFailed, ComputeTimeout
from synaps_programplan.model import MAX_RESOURCE_DAYS, OKRProgram, planning_workdays, resource_days
from synaps_programplan.planner import SolveConfig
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
    api._BUSY_USERS.clear()
    yield
    api._HITS.clear()
    api._USER_HITS.clear()
    api._BUSY_USERS.clear()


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


def test_a_solve_in_a_child_gets_the_time_its_steps_can_take(monkeypatch: pytest.MonkeyPatch) -> None:
    given: list[float] = []
    asked: list[float] = []

    def child(job: Callable[[bytes], bytes], payload: bytes, *, memory_mb: int, timeout_s: float) -> bytes:
        given.append(timeout_s)
        return job(payload)

    monkeypatch.setattr(api, "run_isolated", child)
    monkeypatch.setattr(api, "limit_time", asked.append)
    monkeypatch.setenv("SYNAPS_PROGRAMPLAN_MEMORY_MB", "1024")
    prog = _body(program([task("a", 2)]))
    solve = {"program": prog, "time_limit_s": 5}
    # A plan takes several solves of five seconds, not one: the old limit of 35 s cut them short.
    assert client.post("/solve", json=solve).status_code == 200
    assert client.post("/analyze", json=prog).status_code == 200
    assert (given, asked) == ([api.SOLVE_TIMEOUT_S, 150], [SolveConfig(time_limit_s=5).longest_s])
    assert asked[0] == 4 * 2 * 5 + 10 + 6 * 5 + 60
    monkeypatch.setenv("SYNAPS_PROGRAMPLAN_JOB_TIMEOUT_S", "40")
    assert client.post("/solve", json=solve).status_code == 200
    assert given[-1] == 40


@pytest.mark.parametrize(
    ("failure", "status", "says"),
    [
        (ComputeTimeout(38), 504, "самый долгий расчёт с этим time_limit_s"),
        (ComputeTimeout(150), 504, "SYNAPS_PROGRAMPLAN_JOB_TIMEOUT_S"),
        (MemoryError("compute process exceeded 512 MiB"), 503, "512 МиБ"),
        (RuntimeError("compute process exited with code -9"), 500, "code -9"),
        (ComputeFailed("in method 'SatParameters_random_seed_set' at 0x7f3a"), 500, "журнале службы"),
        (ValueError("internal state at 0x7f3a"), 500, "журнале службы"),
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
    assert "0x7f3a" not in answer.text  # the job's own text goes to the service log only
    assert api._running == 0


def test_a_streamed_body_past_the_cap_is_refused_while_it_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api, "MAX_BODY_BYTES", 32)
    chunks = iter([b'{"program": ', b"[" + b"0," * 40 + b"0]}"])
    response = client.post("/analyze", content=chunks, headers={"content-type": "application/json"})
    assert response.status_code == 413
    assert api._running == 0


# ---------- roles and one computation per user ----------


def test_only_the_planner_makes_a_plan_and_every_role_may_check(monkeypatch: pytest.MonkeyPatch) -> None:
    tokens = "alpha=planner:ivanov,beta=observer:petrov,gamma=manager:orlov"
    monkeypatch.setenv("SYNAPS_PROGRAMPLAN_TOKENS", tokens)
    remote = TestClient(app, client=("203.0.113.8", 9), base_url="https://compute.example")
    prog = _body(program([task("a", 2), task("b", 2)], [dep("a", "b")]))
    solve = {"program": prog, "solver": "greedy"}
    for token in ("beta", "gamma"):
        refused = remote.post("/solve", json=solve, headers=_bearer(token))
        assert refused.status_code == 403
        assert "planner" in refused.json()["detail"]
    solved = remote.post("/solve", json=solve, headers=_bearer("alpha"))
    assert solved.status_code == 200
    plan = solved.json()["result"]
    for token in ("alpha", "beta", "gamma"):
        headers = _bearer(token)
        assert remote.get("/version", headers=headers).status_code == 200
        assert remote.post("/analyze", json=prog, headers=headers).status_code == 200
        assert remote.post("/check", json={"program": prog, "plan": plan}, headers=headers).status_code == 200
        risk = {"program": prog, "plan": plan, "runs": 5, "seed": 1}
        assert remote.post("/risk", json=risk, headers=headers).status_code == 200


@pytest.mark.parametrize("prefix", ["", "/plan"])
@pytest.mark.parametrize("path", ["/solve", "/solve/", "/%73olve", "//solve", "/solve%0A", "/SOLVE"])
def test_no_spelling_of_the_path_gets_a_plan_for_another_role(
    monkeypatch: pytest.MonkeyPatch, prefix: str, path: str
) -> None:
    """Behind ``uvicorn --root-path /plan`` the raw path is ``/plan/solve``, the endpoint is ``/solve``."""
    monkeypatch.setenv("SYNAPS_PROGRAMPLAN_TOKENS", "alpha=planner:ivanov,beta=observer:petrov")
    remote = TestClient(app, client=("203.0.113.8", 9), base_url="https://compute.example", root_path=prefix)
    solve = {"program": _body(program([task("a", 2)])), "solver": "greedy"}
    refused = remote.post(prefix + path, json=solve, headers=_bearer("beta"))
    assert refused.status_code in (403, 404)
    assert remote.post(prefix + "/solve", json=solve, headers=_bearer("alpha")).status_code == 200


@pytest.mark.parametrize("prefix", ["", "/plan"])
def test_the_slot_of_a_user_holds_under_a_url_prefix(monkeypatch: pytest.MonkeyPatch, prefix: str) -> None:
    monkeypatch.setattr(api, "_BUSY_USERS", {"local"})
    local = TestClient(app, client=("127.0.0.1", 9), base_url="http://127.0.0.1", root_path=prefix)
    assert local.post(prefix + "/analyze", json=_body(program([task("a", 1)]))).status_code == 429


def test_a_user_runs_one_computation_at_a_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SYNAPS_PROGRAMPLAN_TOKENS", "alpha=planner:ivanov,beta=observer:petrov")
    remote = TestClient(app, client=("203.0.113.8", 9), base_url="https://compute.example")
    prog = _body(program([task("a", 1)]))
    api._BUSY_USERS.add("ivanov")  # a computation of ivanov is running
    busy = remote.post("/analyze", json=prog, headers=_bearer("alpha"))
    assert busy.status_code == 429
    assert busy.headers["retry-after"] == "5"
    assert "один расчёт" in busy.json()["detail"]
    assert remote.get("/version", headers=_bearer("alpha")).status_code == 200  # no computation
    assert remote.post("/analyze", json=prog, headers=_bearer("beta")).status_code == 200
    assert sorted(api._BUSY_USERS) == ["ivanov"]
    api._BUSY_USERS.clear()
    assert remote.post("/analyze", json=prog, headers=_bearer("alpha")).status_code == 200
    # The slot is given back after an answer of any kind, a refused body included.
    assert remote.post("/analyze", json=[1], headers=_bearer("alpha")).status_code == 422
    assert not api._BUSY_USERS


def test_local_mode_is_one_user_with_one_computation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api, "_BUSY_USERS", {"local"})
    assert client.post("/analyze", json=_body(program([task("a", 1)]))).status_code == 429


def test_two_computations_of_one_user_at_once_get_one_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    started, release = threading.Event(), threading.Event()
    answers: list[int] = []

    def slow(_body: bytes) -> dict[str, bool]:
        started.set()
        release.wait(10)
        return {"done": True}

    monkeypatch.setitem(api._JOB_FUNCTIONS, "analyze", slow)
    first = threading.Thread(target=lambda: answers.append(client.post("/analyze", json={}).status_code))
    first.start()
    assert started.wait(10)
    assert client.post("/analyze", json={}).status_code == 429
    release.set()
    first.join(10)
    assert answers == [200]
    assert not api._BUSY_USERS and api._running == 0


# ---------- numbers and dates out of range ----------


@pytest.mark.parametrize("seed", [-1, 2**31, 2**63])
def test_a_seed_past_32_bits_is_a_422(seed: int) -> None:
    prog = _body(program([task("a", 1)]))
    refused = client.post("/solve", json={"program": prog, "seed": seed, "time_limit_s": 1})
    assert refused.status_code == 422
    assert refused.json()["detail"][0]["loc"] == ["body", "seed"]
    largest = {"program": prog, "seed": api.MAX_SEED, "time_limit_s": 1}
    assert client.post("/solve", json=largest).status_code == 200


def test_a_date_past_the_calendar_is_a_422_not_a_crash() -> None:
    prog = _body(program([task("a", 1)]))
    prog["projects"][0]["deadline"] = "9999-12-31"
    answer = client.post("/analyze", json=prog)
    assert answer.status_code == 422, answer.text
