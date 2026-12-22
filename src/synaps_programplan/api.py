"""Stateless HTTP surface over the same functions as the command line.

A solve response is HTTP 200 only when the plan passes ``attestation_error``:
accepted by the solver, both hashes match and the checker finds no hard
violation. Anything else is 409. Storage, roles and the operator journal live
in the workbench (``workbench.py``, ``SynAPS-ProgramPlan serve``), not in this
process.

Who is answered. A request is local only when it comes from a loopback
address, carries no ``Forwarded``, ``X-Forwarded-For`` or ``X-Real-IP``
header and names ``localhost``, ``127.0.0.1`` or ``[::1]`` (any port) in
``Host``. So a proxy on this machine, or a web page whose host name resolves
to 127.0.0.1, is not local. Without ``SYNAPS_PROGRAMPLAN_TOKENS`` only a local
request is answered; with tokens every request needs ``Authorization:
Bearer``, and anything that is not local also needs HTTPS. The rate limit
(``SYNAPS_PROGRAMPLAN_RATE_PER_MIN``) is counted after that: per token user for
an accepted request, per peer address for a refused one, so refused requests
never spend a user's budget.

What one request may cost. The program model caps resources times working
days of the horizon (``model.MAX_RESOURCE_DAYS``); ``/risk`` also caps runs
times passes times model size (``MAX_RISK_WORK``). At most
``SYNAPS_PROGRAMPLAN_MAX_JOBS`` computations run at once and the next one gets
503. With ``SYNAPS_PROGRAMPLAN_MEMORY_MB`` every computation, the parsing of
its body included, runs in a child process (``isolate.py``) under that memory
cap and a time limit: ``SYNAPS_PROGRAMPLAN_JOB_TIMEOUT_S``, and for ``/solve``
the longest its solver limit can take (``SolveConfig.longest_s``) when that is
shorter. This process then holds only the raw request and response bytes.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date
from functools import partial
from threading import Lock
from typing import Any, Literal, TypeVar

from fastapi import FastAPI, HTTPException
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field, TypeAdapter, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Match, Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from synaps_programplan.auth import LOCAL, Principal, TokenStore
from synaps_programplan.checker import check_plan
from synaps_programplan.conflicts import analyze
from synaps_programplan.dcma import assess
from synaps_programplan.edits import check_moves
from synaps_programplan.isolate import ComputeFailed, ComputeTimeout, limit_time, run_isolated
from synaps_programplan.model import OKRProgram, resource_days
from synaps_programplan.montecarlo import RiskTimeout, simulate
from synaps_programplan.planner import MAX_SEED, SolveConfig, plan
from synaps_programplan.publish import attestation_error, require_attestation
from synaps_programplan.quality import quality_report
from synaps_programplan.result import PlanResult, Severity
from synaps_programplan.signing import seal
from synaps_programplan.versions import CLAIM_LEVEL, ISO16290_TRL, NAME, SYNAPS_COMMIT, VERSION
from synaps_programplan.wording import verdict

# No /docs, /redoc or /openapi.json: those pages load unpinned scripts from a
# CDN, and a caller of this service needs neither them nor the schema.
app = FastAPI(title=NAME, version=VERSION, docs_url=None, redoc_url=None, openapi_url=None)
MAX_BODY_BYTES = 32 * 1024 * 1024
_TOO_LARGE = "request body is larger than 32 MiB"
_LOCAL_HOST_NAMES = frozenset({"localhost", "127.0.0.1", "[::1]"})
_FORWARDING_HEADERS = ("forwarded", "x-forwarded-for", "x-real-ip")
_LOG = logging.getLogger(__name__)

RATE_WINDOW_S = 60.0
# Refused requests, per peer address. Past this many addresses the least
# recently seen one is dropped, so requests from many addresses hold a table of
# bounded size (about 9 MB).
MAX_RATE_KEYS = 10_000
_HITS: OrderedDict[str, deque[float]] = OrderedDict()
# Accepted requests, per token user, or "local": no more keys than token users.
_USER_HITS: OrderedDict[str, deque[float]] = OrderedDict()
_RATE_LOCK = Lock()

# What each computation asks of the caller's role (auth.PERMISSIONS): any role may
# analyze, check and run the risk model, only the planner makes a plan.
_PATH_ACTIONS = {"/analyze": "check", "/solve": "repair", "/check": "check", "/risk": "check"}
# Users with a computation running. One at a time each: a user, local mode
# included, holds at most one of the MAX_JOBS slots; the next request gets 429.
_BUSY_USERS: set[str] = set()

# Computations at once (SYNAPS_PROGRAMPLAN_MAX_JOBS); the next request gets 503.
MAX_JOBS = 2
# The largest solver limit a request may ask for, seconds.
MAX_TIME_LIMIT_S = 120
# Time limit of one computation in its child process, unless SYNAPS_PROGRAMPLAN_JOB_TIMEOUT_S sets
# one for all of them. A plan takes several solves, so its limit follows from the solver limit.
JOB_TIMEOUT_S = 150
SOLVE_TIMEOUT_S = SolveConfig(time_limit_s=MAX_TIME_LIMIT_S).longest_s
# Runs x passes x model size of one /risk request (SYNAPS_PROGRAMPLAN_MAX_RISK_WORK).
MAX_RISK_WORK = 10_000_000
_running = 0
_JOBS_LOCK = Lock()


def _declared_body_too_large(request: Request) -> JSONResponse | None:
    declared = request.headers.get("content-length")
    if declared is None:
        return None
    try:
        size = int(declared)
    except ValueError:
        return JSONResponse(status_code=400, content={"detail": "content-length is not an integer"})
    if size > MAX_BODY_BYTES:
        return JSONResponse(status_code=413, content={"detail": _TOO_LARGE})
    return None


def _not_json(request: Request) -> JSONResponse | None:
    """Every POST carries JSON. A form or a bare body from another site's page gets 415."""
    if request.method != "POST":
        return None
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type != "application/json":
        return JSONResponse(status_code=415, content={"detail": "request body must be application/json"})
    return None


def _too_many_requests(request: Request, user: str | None = None) -> JSONResponse | None:
    """Cap for one minute per ``user``, or per peer address when there is no user.

    Unset means the proxy of the site applies it.
    """
    raw = os.environ.get("SYNAPS_PROGRAMPLAN_RATE_PER_MIN", "").strip()
    if not raw:
        return None
    try:
        limit = int(raw)
    except ValueError:
        return JSONResponse(
            status_code=500,
            content={"detail": "SYNAPS_PROGRAMPLAN_RATE_PER_MIN is not an integer"},
        )
    if limit < 1:
        return None
    if user is None:
        admitted = _admit(_HITS, request.client.host if request.client else "", limit, MAX_RATE_KEYS)
    else:
        admitted = _admit(_USER_HITS, user, limit)
    if not admitted:
        return JSONResponse(status_code=429, content={"detail": "rate limit exceeded"})
    return None


def _admit(
    table: OrderedDict[str, deque[float]],
    key: str,
    limit: int,
    room: int | None = None,
    now: float | None = None,
) -> bool:
    """Count one request of ``key`` unless it already made ``limit`` in the window.

    ``table`` keeps keys from least to most recently seen. Keys with nothing
    left in the window are dropped; past ``room`` keys, the oldest one too.
    """
    now = time.monotonic() if now is None else now
    with _RATE_LOCK:
        while table:
            oldest = next(iter(table.values()))
            if oldest and now - oldest[-1] < RATE_WINDOW_S:
                break
            table.popitem(last=False)
        bucket = table.get(key)
        if bucket is None:
            while room is not None and len(table) >= room:
                table.popitem(last=False)
            bucket = table[key] = deque()
        else:
            table.move_to_end(key)
        while bucket and now - bucket[0] >= RATE_WINDOW_S:
            bucket.popleft()
        if len(bucket) >= limit:
            return False
        bucket.append(now)
        return True


def _is_local(request: Request) -> bool:
    """A loopback peer that nothing forwarded and that asked for a loopback host name."""
    if request.client is None or not _loopback(request.client.host):
        return False
    if any(name in request.headers for name in _FORWARDING_HEADERS):
        return False
    hosts = request.headers.getlist("host")
    return len(hosts) == 1 and _host_name(hosts[0]) in _LOCAL_HOST_NAMES


def _loopback(address: str) -> bool:
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(parsed, ipaddress.IPv6Address) and parsed.ipv4_mapped is not None:
        return parsed.ipv4_mapped.is_loopback
    return parsed.is_loopback


def _host_name(header: str) -> str:
    """``Host`` without its port, in lower case: ``[::1]:8000`` is ``[::1]``."""
    value = header.strip().lower()
    if value.startswith("["):
        end = value.find("]")
        return value[: end + 1] if end > 0 else ""
    return value.partition(":")[0]


def _authenticate(request: Request) -> tuple[Principal | None, JSONResponse | None]:
    """Who sent the request (the rate limit counts it against that user), or the refusal.

    Without tokens only a local client is answered, as the local planner;
    anything else also needs HTTPS.
    """
    local = _is_local(request)
    if not local and request.url.scheme != "https":
        return None, JSONResponse(
            status_code=401,
            content={"detail": "a remote client is answered only over HTTPS"},
        )
    tokens = TokenStore.from_env()
    if tokens.enabled:
        header = request.headers.get("authorization", "")
        token = header[7:].strip() if header.startswith("Bearer ") else None
        principal = tokens.authenticate(token)
        if principal is None:
            return None, JSONResponse(status_code=401, content={"detail": "token rejected"})
        return principal, None
    if not local:
        return None, JSONResponse(status_code=401, content={"detail": "remote API requires a token"})
    return LOCAL, None


def _computation(scope: Scope) -> str | None:
    """Path of the computation this request starts, None when it starts none.

    The router itself is asked. It strips ``root_path`` (``uvicorn --root-path``) before it picks an
    endpoint, so the raw path of the request may differ from the path of the endpoint that answers.
    """
    for route in app.routes:
        if isinstance(route, Route) and route.matches(scope)[0] is Match.FULL:
            return route.path if route.path in _PATH_ACTIONS else None
    return None


def _forbidden(principal: Principal, computation: str | None) -> JSONResponse | None:
    """403 when the caller's role may not run this computation."""
    if computation is None or principal.may(_PATH_ACTIONS[computation]):
        return None
    detail = f"role {principal.role.value} may not call {computation}: a plan is made by the planner"
    return JSONResponse(status_code=403, content={"detail": detail})


@contextmanager
def _user_slot(user: str) -> Iterator[bool]:
    """True while ``user`` runs this computation, False when one of theirs is already running."""
    with _JOBS_LOCK:
        admitted = user not in _BUSY_USERS
        if admitted:
            _BUSY_USERS.add(user)
    try:
        yield admitted
    finally:
        if admitted:
            with _JOBS_LOCK:
                _BUSY_USERS.discard(user)


def _capped(receive: Receive) -> Receive:
    """``receive`` that stops a body without ``Content-Length`` once it passes the cap.

    The endpoint reads the body through this, so at most the cap and one chunk
    are held. FastAPI passes an ``HTTPException`` raised while it reads the
    body on to its handler, which answers 413.
    """
    received = 0

    async def capped() -> Message:
        nonlocal received
        message = await receive()
        if message["type"] == "http.request":
            received += len(message.get("body", b""))
            if received > MAX_BODY_BYTES:
                raise HTTPException(status_code=413, detail=_TOO_LARGE)
        return message

    return capped


class _RequestGate:
    """Identity, rate, size and media type, all from headers, before any body is read.

    32 MiB is the body cap: ``Content-Length`` above it is refused at once, and
    a chunked body is counted while it streams in.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        principal, refusal = _authenticate(request)
        # A refused request is counted against its peer address, an accepted one against its user.
        refusal = _too_many_requests(request, principal.user if principal else None) or refusal
        computation = _computation(scope)
        if refusal is None and principal is not None:
            refusal = _forbidden(principal, computation)
        if refusal is None:
            refusal = _declared_body_too_large(request) or _not_json(request)
        if refusal is not None:
            await refusal(scope, receive, send)
            return
        assert principal is not None  # every refusal above returned
        if computation is None:
            await self.app(scope, _capped(receive), send)
            return
        # The slot is held until the answer is sent: a client that hangs up does not stop the
        # computation, so it keeps the slot until the computation ends or its time limit stops it.
        with _user_slot(principal.user) as admitted:
            if not admitted:
                busy = JSONResponse(
                    status_code=429,
                    content={
                        "detail": "Расчёт этого пользователя уже идёт: одновременно идёт один расчёт "
                        "на пользователя. Повторите запрос, когда он закончится."
                    },
                    headers={"Retry-After": "5"},
                )
                await busy(scope, receive, send)
                return
            await self.app(scope, _capped(receive), send)


app.add_middleware(_RequestGate)


class SolveRequest(BaseModel):
    program: dict[str, Any]
    # The command line's solver: the greedy dispatcher proves nothing, refuses modes and builds no
    # plan on the larger study programmes. The limit stays short: the answer waits for the solve.
    solver: str = "cpsat"
    time_limit_s: int = Field(default=8, ge=1, le=MAX_TIME_LIMIT_S)
    seed: int = Field(default=42, ge=0, le=MAX_SEED)


class RiskRequest(BaseModel):
    program: dict[str, Any]
    plan: dict[str, Any]
    runs: int = Field(default=100, ge=1, le=2000)
    seed: int = Field(default=42, ge=0, le=MAX_SEED)


class CheckRequest(BaseModel):
    program: dict[str, Any]
    plan: dict[str, Any]
    moves: dict[str, date] = Field(default_factory=dict, max_length=5000)


_Body = TypeVar("_Body", bound=BaseModel)
_OBJECT: TypeAdapter[dict[str, Any]] = TypeAdapter(dict[str, Any])


def _parse(model: type[_Body], body: bytes) -> _Body:
    try:
        return model.model_validate_json(body)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=_request_errors(exc)) from exc


def _parse_object(body: bytes) -> dict[str, Any]:
    try:
        return _OBJECT.validate_json(body)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=_request_errors(exc)) from exc


def _request_errors(exc: ValidationError) -> list[dict[str, Any]]:
    """FastAPI's 422 list for a body it cannot read, without echoing the input back."""
    errors: list[dict[str, Any]] = json.loads(exc.json(include_url=False, include_input=False))
    for error in errors:
        error["loc"] = ["body", *error.get("loc", [])]
    return errors


def _program(payload: dict[str, Any]) -> OKRProgram:
    try:
        return OKRProgram.model_validate(payload)
    except MemoryError:
        raise
    except Exception as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/version")
def version() -> dict[str, object]:
    return {
        "name": NAME,
        "version": VERSION,
        "synaps_commit": SYNAPS_COMMIT,
        "trl_iso16290": ISO16290_TRL,
        "claim_level": CLAIM_LEVEL,
    }


# Each endpoint hands the raw body to ``_compute``, which runs the function of
# the same path below (``analyze_program``, ``solve_program``, ``check``,
# ``risk``) here or in the child process.


@app.post("/analyze")
async def post_analyze(request: Request) -> Response:
    return await _compute("analyze", request)


@app.post("/solve")
async def post_solve(request: Request) -> Response:
    return await _compute("solve", request)


@app.post("/check")
async def post_check(request: Request) -> Response:
    return await _compute("check", request)


@app.post("/risk")
async def post_risk(request: Request) -> Response:
    return await _compute("risk", request)


def analyze_program(body: bytes) -> dict[str, object]:
    program = _program(_parse_object(body))
    try:
        found = analyze(program)
        quality = quality_report(program)
        dcma = assess(program)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        "summary": found.summary(),
        "cpm_finish": found.cpm_finish.isoformat() if found.cpm_finish else None,
        "conflicts": [item.as_dict() for item in found.conflicts],
        "quality": quality,
        "dcma": dcma.as_dict(),
    }


def solve_program(body: bytes) -> dict[str, Any]:
    request = _parse(SolveRequest, body)
    if request.solver not in {"cpsat", "greedy"}:
        raise HTTPException(status_code=422, detail="solver must be cpsat or greedy")
    solver_name: Literal["cpsat", "greedy"] = "greedy" if request.solver == "greedy" else "cpsat"
    config = SolveConfig(solver=solver_name, time_limit_s=request.time_limit_s, seed=request.seed)
    limit_time(config.longest_s)
    program = _program(request.program)
    try:
        result = plan(program, config)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    payload = seal(result).model_dump(mode="json")
    if not result.outcome.ok:
        refusal = {"accepted": False, "says": verdict(result.outcome, program), "result": payload}
        raise HTTPException(status_code=409, detail=refusal)
    rejected = attestation_error(program, result)
    if rejected:
        raise HTTPException(status_code=409, detail={"accepted": False, "detail": rejected})
    return {"accepted": True, "result": payload}


def check(body: bytes) -> dict[str, Any]:
    """Independent check of a plan, optionally with manual moves (no solver).

    HTTP 200 only when the checker found no hard violation. A plan that fails
    is 409, the same rule as ``/solve``: a client that publishes on status 200
    cannot publish a broken plan.
    """
    request = _parse(CheckRequest, body)
    program = _program(request.program)
    try:
        accepted = PlanResult.model_validate(request.plan)
        rejected = attestation_error(program, accepted)
        if rejected:
            raise HTTPException(
                status_code=409,
                detail={
                    "ok": False,
                    "accepted": False,
                    "claim": accepted.outcome.claim.value,
                    "detail": rejected,
                },
            )
        if request.moves:
            payload = check_moves(program, accepted, request.moves)
        else:
            violations = check_plan(program, accepted.tasks)
            hard = sum(v.severity is Severity.HARD for v in violations)
            payload = {
                "ok": hard == 0,
                "hard": hard,
                "violations": [v.model_dump(mode="json") for v in violations],
            }
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not payload["ok"]:
        raise HTTPException(status_code=409, detail=payload)
    return payload


def risk(body: bytes) -> dict[str, object]:
    request = _parse(RiskRequest, body)
    program = _program(request.program)
    work = risk_work(program, request.runs)
    limit = _limit("SYNAPS_PROGRAMPLAN_MAX_RISK_WORK", MAX_RISK_WORK)
    if work > limit:
        passes = 1 + len(program.risk_drivers)
        raise HTTPException(
            status_code=422,
            detail=(
                f"Расчёт риска слишком велик: {request.runs} прогонов × {passes} проходов "
                f"(драйверы риска + 1) × {_grouped(work // (request.runs * passes))} элементов модели "
                "(работы, связи, ссылки драйверов на работы и ресурсо-дни / 1000) = "
                f"{_grouped(work)}, предел {_grouped(limit)} (SYNAPS_PROGRAMPLAN_MAX_RISK_WORK). "
                "Уменьшите число прогонов runs."
            ),
        )
    try:
        accepted = PlanResult.model_validate(request.plan)
        require_attestation(program, accepted)
        # The same limit as the child process: in this process too the draws stop at it.
        timeout_s = _limit("SYNAPS_PROGRAMPLAN_JOB_TIMEOUT_S", JOB_TIMEOUT_S)
        report = simulate(program, accepted, runs=request.runs, seed=request.seed, time_limit_s=timeout_s)
    except RiskTimeout as exc:
        raise HTTPException(
            status_code=504,
            detail=(
                f"Расчёт риска остановлен: выборки не уложились в {exc.limit_s:g} с "
                "(SYNAPS_PROGRAMPLAN_JOB_TIMEOUT_S). Уменьшите число прогонов runs."
            ),
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return report.as_dict()


def risk_work(program: OKRProgram, runs: int) -> int:
    """Runs x passes x model size of one ``/risk`` request.

    ``simulate`` schedules each run once and once more per risk driver, to rank
    the drivers. Every pass walks the tasks, the links and the tasks the drivers
    name, and copies the availability table, which costs about as much as one
    task per thousand resource-days.
    """
    named = sum(len(driver.task_ids) for driver in program.risk_drivers)
    size = len(program.tasks) + len(program.dependencies) + named + resource_days(program) // 1000
    return runs * (1 + len(program.risk_drivers)) * size


_JOB_FUNCTIONS: dict[str, Callable[[bytes], object]] = {
    "analyze": analyze_program,
    "solve": solve_program,
    "check": check,
    "risk": risk,
}


def _run_job(job: str, body: bytes) -> tuple[int, bytes]:
    """Status and JSON body of one computation, here or in the child process alike."""
    content: object
    try:
        status, content = 200, _JOB_FUNCTIONS[job](body)
    except HTTPException as exc:
        status, content = exc.status_code, {"detail": exc.detail}
    except ArithmeticError as exc:
        # A date such as 9999-12-31 or a number past what the calendar and the solver hold.
        status = 422
        content = {"detail": f"Дата или число в запросе вне допустимого диапазона ({type(exc).__name__})."}
    return status, _render(content)


def _isolated_job(job: str, body: bytes) -> bytes:
    """Entry point in the child process: three digits of status, then the JSON body."""
    status, content = _run_job(job, body)
    return b"%03d" % status + content


def _render(content: object) -> bytes:
    """The bytes ``JSONResponse`` would send for ``content``."""
    return json.dumps(
        jsonable_encoder(content), ensure_ascii=False, allow_nan=False, indent=None, separators=(",", ":")
    ).encode("utf-8")


async def _compute(job: str, request: Request) -> Response:
    body = await request.body()
    return await run_in_threadpool(_dispatch, job, body)


def _dispatch(job: str, body: bytes) -> Response:
    try:
        memory_mb = _setting("SYNAPS_PROGRAMPLAN_MEMORY_MB")
    except ValueError as exc:
        return _answer(500, str(exc))
    if memory_mb is not None and memory_mb < 1:
        return _answer(500, "SYNAPS_PROGRAMPLAN_MEMORY_MB must be a positive integer")
    slots = _limit("SYNAPS_PROGRAMPLAN_MAX_JOBS", MAX_JOBS)
    timeout_s = _limit(
        "SYNAPS_PROGRAMPLAN_JOB_TIMEOUT_S", SOLVE_TIMEOUT_S if job == "solve" else JOB_TIMEOUT_S
    )
    with _job_slot(slots) as admitted:
        if not admitted:
            return _answer(
                503,
                f"Сервис занят: идёт предельное число расчётов ({slots}, SYNAPS_PROGRAMPLAN_MAX_JOBS). "
                "Повторите запрос позже.",
                headers={"Retry-After": "5"},
            )
        if memory_mb is None:
            status, content = _run_job(job, body)
        else:
            try:
                raw = run_isolated(
                    partial(_isolated_job, job), body, memory_mb=memory_mb, timeout_s=timeout_s
                )
            except MemoryError:
                return _answer(
                    503,
                    f"Расчёт остановлен: процесс превысил потолок памяти {memory_mb} МиБ "
                    "(SYNAPS_PROGRAMPLAN_MEMORY_MB).",
                )
            except ComputeTimeout as exc:
                source = (
                    "SYNAPS_PROGRAMPLAN_JOB_TIMEOUT_S"
                    if exc.limit_s >= timeout_s
                    else "самый долгий расчёт с этим time_limit_s"
                )
                return _answer(504, f"Расчёт остановлен: процесс не уложился в {exc.limit_s:g} с ({source}).")
            except (ComputeFailed, ValueError) as exc:
                # The text of the job's own exception may hold internals: it goes to the service log.
                _LOG.error("computation %s failed in its child process: %s", job, exc)
                return _answer(500, "Расчёт завершился внутренней ошибкой; подробности — в журнале службы.")
            except RuntimeError as exc:
                return _answer(500, f"Процесс расчёта завершился с ошибкой: {exc}")
            status, content = int(raw[:3]), raw[3:]
    return Response(content=content, status_code=status, media_type="application/json")


@contextmanager
def _job_slot(slots: int) -> Iterator[bool]:
    """True while this request holds one of ``slots`` computation slots, False when all are taken."""
    global _running
    with _JOBS_LOCK:
        admitted = _running < slots
        if admitted:
            _running += 1
    try:
        yield admitted
    finally:
        if admitted:
            with _JOBS_LOCK:
                _running -= 1


def _answer(status: int, detail: str, headers: dict[str, str] | None = None) -> Response:
    return Response(
        content=_render({"detail": detail}),
        status_code=status,
        media_type="application/json",
        headers=headers,
    )


def _setting(name: str) -> int | None:
    """An integer site setting, None when unset. A value that is not an integer fails every request."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} is not an integer") from exc


def _limit(name: str, default: int) -> int:
    """A positive integer setting; unset, malformed or not positive gives ``default``, as in ``model``."""
    try:
        value = _setting(name)
    except ValueError:
        return default
    return value if value is not None and value > 0 else default


def _grouped(number: int) -> str:
    return f"{number:,}".replace(",", " ")
