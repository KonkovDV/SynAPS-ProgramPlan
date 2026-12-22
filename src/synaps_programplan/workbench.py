"""Planner workbench (requirement F5): the report as a working tool.

``SynAPS-ProgramPlan serve`` keeps one program and its accepted variants in
memory and serves the same HTML report with an edit mode on top:

* drag a task (or move it with the keyboard) - the independent checker judges
  the edited plan on the server, no solver involved;
* "re-plan with edits" pins the moved tasks and re-solves the rest, by default
  with as few changes to the edited variant as possible; the new variant is
  shown only if ``attestation_error`` accepts it;
* accept / reject a variant with a reason - written to a hash-chained journal.

A what-if variant was solved on a changed program that its own file describes,
so it is shown in the comparison table only: checks, downloads and acceptance
attest a plan against the base program the server was started with.

Roles come from ``SYNAPS_PROGRAMPLAN_TOKENS`` (see ``auth``). Without tokens
the server only answers on loopback host names. With
``SYNAPS_PROGRAMPLAN_PROXY_SECRET`` set, every request must come through the
proxy with that secret and a signed-in user. Identity, body size and media
type are settled from the headers before any body is read.
"""

from __future__ import annotations

import os
import re
import secrets
import tempfile
import threading
import urllib.parse
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from synaps_programplan.auth import PROXY_SECRET_ENV, Principal, TokenStore, proxy_principal
from synaps_programplan.checker import check_plan
from synaps_programplan.conflicts import Analysis, analyze
from synaps_programplan.edits import ReplanMode, check_moves, repair_with_moves
from synaps_programplan.evidence import fingerprint
from synaps_programplan.io import load_plan, save_plan
from synaps_programplan.io.plan_excel import write_plan_excel
from synaps_programplan.io.plan_mspdi import write_plan_mspdi
from synaps_programplan.journal import (
    JournalError,
    append_decision,
    journal_is_signed,
    journal_key,
    read_journal,
    verify_journal,
    witness_path,
)
from synaps_programplan.levers import on_terms_of_its_own
from synaps_programplan.model import OKRProgram
from synaps_programplan.montecarlo import RiskResult
from synaps_programplan.planner import SolveConfig, plan_hash
from synaps_programplan.publish import attestation_error
from synaps_programplan.report import render_html, report_data
from synaps_programplan.result import PlanResult, Severity
from synaps_programplan.signing import sealed_json
from synaps_programplan.versions import NAME, VERSION
from synaps_programplan.wording import verdict

LOOPBACK_HOSTS = ["127.0.0.1", "localhost", "::1"]
# Requests here are edits and decisions: a few hundred kilobytes at most.
MAX_BODY_BYTES = 1024 * 1024


def exposure_refusal(host: str, *, authenticated: bool, tls: bool) -> str | None:
    """Why ``serve`` must refuse this bind, or None when it may listen.

    Loopback needs nothing else. Any other address needs roles and TLS of its
    own: a TLS-terminating proxy should keep this process on loopback.
    """
    if host in LOOPBACK_HOSTS:
        return None
    if not authenticated:
        return "without SYNAPS_PROGRAMPLAN_TOKENS the workbench listens on loopback only"
    if not tls:
        return "a non-loopback address requires --tls-cert and --tls-key"
    return None


SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def content_security_policy(nonce: str) -> str:
    """Per-response script nonce. Styles stay inline: the page paints from script."""
    return (
        "default-src 'none'; "
        f"script-src 'nonce-{nonce}'; "
        "style-src 'unsafe-inline'; "
        "connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; "
        "frame-ancestors 'none'"
    )


@dataclass
class Workbench:
    program: OKRProgram
    plans: list[PlanResult]
    journal: Path
    save_dir: Path | None = None
    config: SolveConfig = field(default_factory=SolveConfig)
    witness: dict[str, Any] | None = None
    risk: RiskResult | None = None
    tokens: TokenStore = field(default_factory=TokenStore.from_env)
    _analysis: Analysis | None = None
    # Held while the variants or the journal change, never while a plan is being solved.
    _lock: threading.Lock = field(default_factory=threading.Lock)
    # Held by the one re-plan at a time: the others are told to come back, not kept waiting.
    _solving: threading.Lock = field(default_factory=threading.Lock)
    _edits: int = 0
    restored: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if journal_is_signed(self.journal) and journal_key() is None:
            raise ValueError(
                "decision journal is signed: start with SYNAPS_PROGRAMPLAN_JOURNAL_KEY, "
                "otherwise unsigned records would break it"
            )
        if self.journal.exists() or witness_path(self.journal).exists():
            check = verify_journal(self.journal)
            if not check.ok:
                raise ValueError(f"decision journal failed verification: {check.reason}")
        records = read_journal(self.journal)
        seen = [r.get("scenario_id") or "" for r in records] + [p.scenario_id for p in self.plans]
        self._edits = max([0, *(_edit_number(s) for s in seen)])
        if self.save_dir is not None and records:
            self._restore(records)

    def _restore(self, records: list[dict[str, Any]]) -> None:
        """Bring back re-planned variants of a previous session, but only those the
        journal vouches for: same input, same recomputed plan hash, no hard violation."""
        assert self.save_dir is not None
        loaded = {p.scenario_id for p in self.plans}
        input_hash = fingerprint(self.program)
        for record in records:
            scenario_id = record.get("scenario_id") or ""
            path = self.save_dir / f"plan_{scenario_id}.json"
            if (
                record.get("action") != "repair"
                or not record.get("plan_hash")
                or record.get("input_hash") != input_hash
                or scenario_id in loaded
                or not path.exists()
            ):
                continue
            try:
                result = load_plan(path)
            except ValueError:
                # A save cut short (power, disk, memory) must not keep the service from starting.
                continue
            if (
                result.scenario_id != scenario_id
                or not result.outcome.ok
                or plan_hash(result) != record["plan_hash"]
            ):
                continue
            if any(v.severity is Severity.HARD for v in check_plan(self.program, result.tasks)):
                continue
            self.plans.append(result)
            self.restored.append(scenario_id)
            loaded.add(scenario_id)

    @property
    def analysis(self) -> Analysis:
        if self._analysis is None:
            self._analysis = analyze(self.program)
        return self._analysis

    def find(self, scenario_id: str) -> PlanResult:
        for result in self.plans:
            if result.scenario_id == scenario_id:
                return result
        raise HTTPException(status_code=404, detail=f"unknown scenario {scenario_id!r}")

    def accepted(self, scenario_id: str) -> PlanResult:
        """A plan of the base program that passes the publish gate; 409 otherwise.

        The change of a what-if plan is read from its own file, which anyone can
        write, so the base program is the only one a plan is attested against here.
        """
        result = self.find(scenario_id)
        if result.metadata.get("what_if") is not None:
            raise HTTPException(
                status_code=409,
                detail=(
                    "вариант «что если» посчитан на изменённой программе и есть только в таблице "
                    "сравнения: чтобы проверять, выгружать или принять его, внесите изменение "
                    "в программу и пересчитайте"
                ),
            )
        error = attestation_error(self.program, result)
        if error:
            raise HTTPException(status_code=409, detail=error)
        return result

    def data(self, principal: Principal) -> dict[str, Any]:
        payload = report_data(self.program, self.plans, self.analysis, self.witness, self.risk)
        payload["workbench"] = {
            "auth": self.tokens.enabled,
            "user": principal.user,
            "role": principal.role.value,
            "may": sorted(a for a in ("view", "check", "decide", "repair") if principal.may(a)),
        }
        return payload


def _edit_number(scenario_id: str) -> int:
    match = re.fullmatch(r"R(\d+)", scenario_id)
    return int(match.group(1)) if match else 0


def _authenticate(bench: Workbench, headers: Headers) -> Principal:
    """The caller, from the headers alone.

    With ``SYNAPS_PROGRAMPLAN_PROXY_SECRET`` set, only the proxy is a way in:
    a request without the secret is refused even when tokens are set or none
    are. A user header from a proxy counts only together with the shared
    secret, and a secret that does not match is a rejection, not a
    fall-through to local mode.
    """
    for name in _IDENTITY_HEADERS:
        if len(headers.getlist(name)) > 1:
            # A proxy that appends rather than replaces would pass the client's copy first.
            raise HTTPException(status_code=400, detail=f"header {name} is repeated")
    secret = headers.get("x-synaps-proxy-secret")
    if secret is not None or os.environ.get(PROXY_SECRET_ENV):
        proxied = proxy_principal(secret, headers.get("x-remote-user"), headers.get("x-remote-role"))
        if proxied is None:
            raise HTTPException(status_code=401, detail="proxy authentication rejected")
        return proxied
    if not bench.tokens.enabled and any(name in headers for name in _FORWARDING_HEADERS):
        # Local mode is one planner at this machine. A request a proxy forwarded comes from
        # someone else: without tokens or the proxy secret it gets no role at all.
        raise HTTPException(status_code=401, detail="a forwarded request needs tokens or the proxy secret")
    authorization = headers.get("authorization") or ""
    token = authorization[7:].strip() if authorization.lower().startswith("bearer ") else None
    found = bench.tokens.authenticate(token)
    if found is None:
        raise HTTPException(status_code=401, detail="token required", headers={"WWW-Authenticate": "Bearer"})
    return found


_IDENTITY_HEADERS = ("x-synaps-proxy-secret", "x-remote-user", "x-remote-role", "authorization")
_FORWARDING_HEADERS = ("forwarded", "x-forwarded-for", "x-real-ip")


def _attachment(stem: str, suffix: str) -> dict[str, str]:
    """Content-Disposition with an ASCII name and the exact one in RFC 5987 form."""
    plain = re.sub(r"[^A-Za-z0-9._-]+", "_", stem) or "plan"
    exact = urllib.parse.quote(f"{stem}{suffix}", safe="")
    return {"Content-Disposition": f"attachment; filename=\"{plain}{suffix}\"; filename*=UTF-8''{exact}"}


def _principal(request: Request) -> Principal:
    bench: Workbench = request.app.state.bench
    return _authenticate(bench, request.headers)


User = Annotated[Principal, Depends(_principal)]


def _allowed(who: Principal, action: str) -> Principal:
    if not who.may(action):
        raise HTTPException(status_code=403, detail=f"role {who.role.value} may not {action}")
    return who


class MovesRequest(BaseModel):
    scenario: str
    moves: dict[str, date] = Field(max_length=5000)


class RepairRequest(MovesRequest):
    mode: ReplanMode = "stable"


class DecisionRequest(BaseModel):
    scenario: str
    action: Literal["accept", "reject"]
    reason: str = Field(min_length=3, max_length=2000)


def _too_large() -> HTTPException:
    return HTTPException(status_code=413, detail=f"request body is larger than {MAX_BODY_BYTES} bytes")


def _capped(receive: Receive) -> Receive:
    """``receive`` that stops a body without ``Content-Length`` once it passes the cap.

    FastAPI passes an ``HTTPException`` raised while it reads the body on to
    its handler, which answers 413; the rest of the body is never read.
    """
    received = 0

    async def capped() -> Message:
        nonlocal received
        message = await receive()
        if message["type"] == "http.request":
            received += len(message.get("body", b""))
            if received > MAX_BODY_BYTES:
                raise _too_large()
        return message

    return capped


class _RequestGate:
    """Identity, size and media type from the headers, before the body is read.

    Only ``GET /`` is open, and only outside proxy mode: the page carries no
    data and asks for a token itself. A POST must say ``application/json``, so
    a form or a bare body sent by another site's page is refused with 415
    whatever the installed FastAPI makes of it.
    """

    def __init__(self, app: ASGIApp, bench: Workbench) -> None:
        self.app = app
        self.bench = bench

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        try:
            self._admit(Request(scope))
        except HTTPException as exc:
            refusal = JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)
            await refusal(scope, receive, send)
            return
        await self.app(scope, _capped(receive), send)

    def _admit(self, request: Request) -> None:
        page = request.method in ("GET", "HEAD") and request.url.path == "/"
        if not page or os.environ.get(PROXY_SECRET_ENV):
            _authenticate(self.bench, request.headers)
        declared = request.headers.get("content-length")
        if declared is not None:
            try:
                size = int(declared)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="content-length is not an integer") from exc
            if size > MAX_BODY_BYTES:
                raise _too_large()
        if request.method == "POST":
            media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
            if media_type != "application/json":
                raise HTTPException(status_code=415, detail="request body must be application/json")


def _journal(bench: Workbench, **record: Any) -> dict[str, Any]:
    try:
        return append_decision(bench.journal, **record)
    except JournalError as exc:
        raise HTTPException(status_code=409, detail=f"decision journal failed verification: {exc}") from exc


def _host_name(header: str) -> str:
    """``Host`` without its port, in lower case: ``[::1]:8765`` is ``::1``."""
    value = header.strip().lower()
    if value.startswith("["):
        end = value.find("]")
        return value[1:end] if end > 0 else ""
    return value.partition(":")[0]


class _LoopbackHost:
    """In local mode only a request naming a loopback host is answered (400 otherwise).

    A page whose host name resolves to 127.0.0.1 is refused that way. Starlette's
    own check cuts ``[::1]:8765`` at its first colon, so it refused the IPv6 loopback.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            hosts = [value for name, value in scope["headers"] if name == b"host"]
            if len(hosts) != 1 or _host_name(hosts[0].decode("latin-1")) not in LOOPBACK_HOSTS:
                await PlainTextResponse("Invalid host header", status_code=400)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def create_app(bench: Workbench) -> FastAPI:
    app = FastAPI(title=f"{NAME} workbench", version=VERSION, docs_url=None, redoc_url=None)
    app.state.bench = bench
    if not bench.tokens.enabled:
        app.add_middleware(_LoopbackHost)
    app.add_middleware(_RequestGate, bench=bench)

    @app.middleware("http")
    async def _headers(request: Request, call_next: Any) -> Response:
        nonce = secrets.token_hex(16)
        request.state.csp_nonce = nonce
        response: Response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        response.headers["Content-Security-Policy"] = content_security_policy(nonce)
        return response

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request) -> str:
        shell = {"workbench": {"auth": bench.tokens.enabled, "remote": True}}
        # The page is open to anyone who reaches the port, so it names no program.
        return render_html(shell, title="Сводный план программы ОКР", nonce=request.state.csp_nonce)

    @app.get("/api/data")
    def data(who: User) -> dict[str, Any]:
        _allowed(who, "view")
        with bench._lock:
            return bench.data(who)

    @app.get("/api/whoami")
    def whoami(who: User) -> dict[str, Any]:
        return {"user": who.user, "role": who.role.value, "auth": bench.tokens.enabled}

    @app.post("/api/check")
    def check(body: MovesRequest, who: User) -> dict[str, Any]:
        _allowed(who, "check")
        base = bench.accepted(body.scenario)
        try:
            return check_moves(bench.program, base, body.moves)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/repair")
    def repair(body: RepairRequest, who: User) -> dict[str, Any]:
        _allowed(who, "repair")
        if not body.moves:
            raise HTTPException(status_code=422, detail="no edits to re-plan with")
        base = bench.accepted(body.scenario)
        unknown = sorted(set(body.moves) - {row.task_id for row in base.tasks})
        if unknown:
            raise HTTPException(status_code=422, detail=f"unknown tasks in moves: {unknown[:5]}")
        if not bench._solving.acquire(blocking=False):
            raise HTTPException(
                status_code=503,
                detail="сейчас пересчитывается другой вариант: дождитесь его и повторите",
                headers={"Retry-After": "10"},
            )
        try:
            with bench._lock:
                bench._edits += 1
                scenario_id = f"R{bench._edits}"
            result = repair_with_moves(
                bench.program,
                base,
                body.moves,
                bench.config,
                scenario_id=scenario_id,
                label=f"{scenario_id} · правка {base.scenario_id}: закреплено {len(body.moves)}",
                mode=body.mode,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        finally:
            bench._solving.release()
        replan = result.metadata.get("replan", {})
        error = attestation_error(bench.program, result)
        with bench._lock:
            # The journal comes first: a variant it refuses to record is not published.
            _journal(
                bench,
                action="repair",
                user=who.user,
                role=who.role.value,
                scenario_id=scenario_id if error is None else base.scenario_id,
                plan_hash=result.evidence.get("plan_hash") if error is None else None,
                input_hash=fingerprint(bench.program),
                reason=f"правка варианта {base.scenario_id}",
                details={
                    "base": base.scenario_id,
                    "moves": {k: v.isoformat() for k, v in sorted(body.moves.items())},
                    "claim": result.outcome.claim.value,
                    "mode": replan.get("mode", body.mode),
                    "requested_mode": body.mode,
                    "churn": replan.get("churn"),
                },
            )
            if error is None:
                bench.plans.append(result)
                if bench.save_dir is not None:
                    bench.save_dir.mkdir(parents=True, exist_ok=True)
                    save_plan(result, bench.save_dir / f"plan_{scenario_id}.json")
        summary = {
            "scenario": scenario_id,
            "ok": result.outcome.ok,
            "claim": result.outcome.claim.value,
            "says": verdict(
                result.outcome, bench.program, published=error is None, variant=on_terms_of_its_own(result)
            ),
            "detail": result.outcome.detail,
            "mode": replan.get("mode", body.mode),
            "requested_mode": body.mode,
            "churn": replan.get("churn"),
        }
        if error is not None:
            if result.outcome.ok:
                summary["ok"] = False
                summary["detail"] = error
            raise HTTPException(status_code=409, detail=summary)
        return summary

    @app.get("/api/decisions")
    def decisions(who: User) -> dict[str, Any]:
        _allowed(who, "view")
        try:
            return {
                "records": read_journal(bench.journal),
                "integrity": verify_journal(bench.journal).as_dict(),
            }
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=f"decision journal is unreadable: {exc}") from exc

    @app.post("/api/decisions")
    def decide(body: DecisionRequest, who: User) -> dict[str, Any]:
        _allowed(who, "decide")
        with bench._lock:
            result = bench.accepted(body.scenario) if body.action == "accept" else bench.find(body.scenario)
            return _journal(
                bench,
                action=body.action,
                user=who.user,
                role=who.role.value,
                scenario_id=result.scenario_id,
                plan_hash=result.evidence.get("plan_hash"),
                input_hash=result.evidence.get("input_hash") or fingerprint(bench.program),
                reason=body.reason,
                details={"claim": result.outcome.claim.value},
            )

    @app.get("/api/plans/{scenario_id}")
    def plan_json(scenario_id: str, who: User) -> Response:
        _allowed(who, "view")
        result = bench.accepted(scenario_id)
        return Response(
            sealed_json(result, indent=1),
            media_type="application/json",
            headers=_attachment(f"plan_{scenario_id}", ".json"),
        )

    @app.get("/api/plans/{scenario_id}/mspdi")
    def plan_mspdi(scenario_id: str, who: User) -> Response:
        _allowed(who, "view")
        result = bench.accepted(scenario_id)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan.xml"
            write_plan_mspdi(bench.program, result, path)
            body = path.read_bytes()
        return Response(
            body,
            media_type="application/xml",
            headers=_attachment(f"plan_{scenario_id}", ".xml"),
        )

    @app.get("/api/plans/{scenario_id}/xlsx")
    def plan_xlsx(scenario_id: str, who: User) -> Response:
        _allowed(who, "view")
        result = bench.accepted(scenario_id)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan.xlsx"
            write_plan_excel(bench.program, result, path)
            body = path.read_bytes()
        return Response(
            body,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers=_attachment(f"plan_{scenario_id}", ".xlsx"),
        )

    return app
