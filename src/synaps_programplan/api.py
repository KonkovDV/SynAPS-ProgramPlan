"""Stateless HTTP surface over the same functions as the command line.

A solve response is HTTP 200 only when the plan passes ``attestation_error``:
accepted by the solver, both hashes match and the checker finds no hard
violation. Anything else is 409. Storage, roles and the operator journal live
in the workbench (``workbench.py``, ``SynAPS-ProgramPlan serve``), not in this
process.
"""

from __future__ import annotations

import os
import time
from collections import deque
from datetime import date
from threading import Lock
from typing import Any, Literal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from synaps_programplan.auth import TokenStore
from synaps_programplan.checker import check_plan
from synaps_programplan.conflicts import analyze
from synaps_programplan.edits import check_moves
from synaps_programplan.isolate import plan_isolated
from synaps_programplan.model import OKRProgram
from synaps_programplan.montecarlo import simulate
from synaps_programplan.planner import SolveConfig, plan
from synaps_programplan.publish import attestation_error, require_attestation
from synaps_programplan.quality import quality_report
from synaps_programplan.result import PlanResult, Severity
from synaps_programplan.versions import CLAIM_LEVEL, ISO16290_TRL, NAME, SYNAPS_COMMIT, VERSION

app = FastAPI(title=NAME, version=VERSION)
MAX_BODY_BYTES = 32 * 1024 * 1024
_TOO_LARGE = "request body is larger than 32 MiB"
_LOCAL_CLIENTS = frozenset({"127.0.0.1", "::1", "localhost"})
_HITS: dict[str, deque[float]] = {}
_RATE_LOCK = Lock()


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


def _too_many_requests(request: Request) -> JSONResponse | None:
    """Per-address cap for one minute. Unset means the proxy of the site applies it."""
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
    host = request.client.host if request.client else ""
    now = time.monotonic()
    with _RATE_LOCK:
        bucket = _HITS.setdefault(host, deque())
        while bucket and now - bucket[0] >= 60:
            bucket.popleft()
        if len(bucket) >= limit:
            return JSONResponse(status_code=429, content={"detail": "rate limit exceeded"})
        bucket.append(now)
    return None


def _anonymous_or_remote(request: Request) -> JSONResponse | None:
    """Without tokens only a local client is answered; a remote one also needs HTTPS."""
    host = request.client.host if request.client else ""
    remote = host not in _LOCAL_CLIENTS
    if remote and request.url.scheme != "https":
        return JSONResponse(
            status_code=401,
            content={"detail": "a remote client is answered only over HTTPS"},
        )
    tokens = TokenStore.from_env()
    if tokens.enabled:
        header = request.headers.get("authorization", "")
        token = header[7:].strip() if header.startswith("Bearer ") else None
        if tokens.authenticate(token) is None:
            return JSONResponse(status_code=401, content={"detail": "token rejected"})
    elif remote:
        return JSONResponse(status_code=401, content={"detail": "remote API requires a token"})
    return None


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
    """Rate, address, token, size and media type, all from headers, before any body is read.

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
        for check in (_too_many_requests, _anonymous_or_remote, _declared_body_too_large, _not_json):
            refused = check(request)
            if refused is not None:
                await refused(scope, receive, send)
                return
        await self.app(scope, _capped(receive), send)


app.add_middleware(_RequestGate)


class SolveRequest(BaseModel):
    program: dict[str, Any]
    solver: str = "greedy"
    time_limit_s: int = Field(default=8, ge=1, le=120)
    seed: int = 42


class RiskRequest(BaseModel):
    program: dict[str, Any]
    plan: dict[str, Any]
    runs: int = Field(default=100, ge=1, le=2000)
    seed: int = 42


def _program(payload: dict[str, Any]) -> OKRProgram:
    try:
        return OKRProgram.model_validate(payload)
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


@app.post("/analyze")
def analyze_program(payload: dict[str, Any]) -> dict[str, object]:
    program = _program(payload)
    found = analyze(program)
    return {
        "summary": found.summary(),
        "cpm_finish": found.cpm_finish.isoformat() if found.cpm_finish else None,
        "conflicts": [item.as_dict() for item in found.conflicts],
        "quality": quality_report(program),
    }


@app.post("/solve")
def solve_program(body: SolveRequest) -> dict[str, Any]:
    if body.solver not in {"cpsat", "greedy"}:
        raise HTTPException(status_code=422, detail="solver must be cpsat or greedy")
    program = _program(body.program)
    solver_name: Literal["cpsat", "greedy"] = "greedy" if body.solver == "greedy" else "cpsat"
    config = SolveConfig(solver=solver_name, time_limit_s=body.time_limit_s, seed=body.seed)
    memory = os.environ.get("SYNAPS_PROGRAMPLAN_MEMORY_MB", "").strip()
    if memory:
        try:
            cap = int(memory)
        except ValueError as exc:
            raise HTTPException(
                status_code=500, detail="SYNAPS_PROGRAMPLAN_MEMORY_MB is not an integer"
            ) from exc
        try:
            result = plan_isolated(program, config, memory_mb=cap)
        except MemoryError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except TimeoutError as exc:
            raise HTTPException(status_code=504, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
    else:
        try:
            result = plan(program, config)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    payload = result.model_dump(mode="json")
    if not result.outcome.ok:
        raise HTTPException(status_code=409, detail={"accepted": False, "result": payload})
    rejected = attestation_error(program, result)
    if rejected:
        raise HTTPException(status_code=409, detail={"accepted": False, "detail": rejected})
    return {"accepted": True, "result": payload}


class CheckRequest(BaseModel):
    program: dict[str, Any]
    plan: dict[str, Any]
    moves: dict[str, date] = Field(default_factory=dict, max_length=5000)


@app.post("/check")
def check(body: CheckRequest) -> dict[str, Any]:
    """Independent check of a plan, optionally with manual moves (no solver).

    HTTP 200 only when the checker found no hard violation. A plan that fails
    is 409, the same rule as ``/solve``: a client that publishes on status 200
    cannot publish a broken plan.
    """
    program = _program(body.program)
    try:
        accepted = PlanResult.model_validate(body.plan)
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
        if body.moves:
            payload = check_moves(program, accepted, body.moves)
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


@app.post("/risk")
def risk(body: RiskRequest) -> dict[str, object]:
    program = _program(body.program)
    try:
        accepted = PlanResult.model_validate(body.plan)
        require_attestation(program, accepted)
        report = simulate(program, accepted, runs=body.runs, seed=body.seed)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return report.as_dict()
