"""Command line: ``SynAPS-ProgramPlan <command>``.

Exit codes: 0 - accepted plan / check passed; 1 - no accepted plan, infeasible
or violations found; 2 - bad input or usage.
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import sys
import zipfile
import zlib
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any, Concatenate, ParamSpec, TypeVar
from xml.etree.ElementTree import ParseError

from pydantic import ValidationError

from synaps_programplan.checker import check_plan
from synaps_programplan.conflicts import analyze
from synaps_programplan.copilot import ask, facts_of, yandex_complete, yandex_settings
from synaps_programplan.dcma import assess, format_assessment
from synaps_programplan.diffing import diff_programs
from synaps_programplan.disrupt import Disruption, apply_disruption, roll_forward
from synaps_programplan.edits import check_moves, repair_with_moves
from synaps_programplan.evidence import fingerprint
from synaps_programplan.explanations import attach_counterfactuals, explain, infeasibility_witness
from synaps_programplan.io import file_sha256, load_plan, load_program, save_plan, save_program
from synaps_programplan.io.excel import TEMPLATE_SHEETS, read_excel, write_template
from synaps_programplan.io.imported import ImportReport
from synaps_programplan.io.mpp import read_mpp
from synaps_programplan.io.mspdi import read_mspdi
from synaps_programplan.io.plan_excel import write_plan_excel
from synaps_programplan.io.plan_mspdi import write_plan_mspdi
from synaps_programplan.io.xer import read_xer
from synaps_programplan.journal import read_journal, verify_journal
from synaps_programplan.levers import on_terms_of_its_own
from synaps_programplan.merge import merge_projects, read_aliases_csv, read_links_csv
from synaps_programplan.model import OKRProgram, Provenance, ProvenanceKind
from synaps_programplan.montecarlo import DEFAULT_RUNS, RiskResult, simulate
from synaps_programplan.planner import MAX_SEED, SolveConfig, plan
from synaps_programplan.publish import attestation_error
from synaps_programplan.report import build_report
from synaps_programplan.result import Claim, PlanResult, Severity
from synaps_programplan.scenarios import WhatIf, compare, program_for_plan, run_scenarios
from synaps_programplan.second_model import prove
from synaps_programplan.signing import made_here
from synaps_programplan.synthetic import SyntheticSpec, generate
from synaps_programplan.versions import CLAIM_LEVEL, ISO16290_TRL, NAME, SYNAPS_COMMIT, VERSION
from synaps_programplan.wording import proven_again, verdict


def _print(payload: Any) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=1, default=str) + "\n")


# What a reader raises on a file it cannot make sense of. They are caught only
# around the call that reads that file: the same exception anywhere else is a
# bug and keeps its traceback.
_UNREADABLE = (
    LookupError,  # KeyError, IndexError and an unknown encoding
    TypeError,
    AttributeError,
    ArithmeticError,
    EOFError,
    NotImplementedError,
    csv.Error,
    ParseError,
    zipfile.BadZipFile,
    zlib.error,
)


# ParamSpec and TypeVar rather than ``def _read[**P, T]``: the system Python of
# Astra Linux SE 1.8 is 3.11, and the PEP 695 form does not compile there.
_P = ParamSpec("_P")
_T = TypeVar("_T")


def _read(reader: Callable[Concatenate[Path, _P], _T], path: Path, *args: _P.args, **kwargs: _P.kwargs) -> _T:
    """``reader(path, ...)``; a file the reader cannot make sense of is an input error naming the file."""
    try:
        return reader(path, *args, **kwargs)
    except _UNREADABLE as exc:
        raise ValueError(f"{path.name}: the file cannot be read ({type(exc).__name__}: {exc})") from exc


def _config(args: argparse.Namespace) -> SolveConfig:
    return SolveConfig(
        solver=args.solver,
        time_limit_s=args.time_limit,
        seed=args.seed,
        objective=args.objective,
        edge_mode=args.edge_mode,
    )


def _solve_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--solver", choices=["cpsat", "greedy"], default="cpsat")
    parser.add_argument("--time-limit", type=_whole(1), default=20)
    parser.add_argument("--seed", type=_seed, default=42)
    parser.add_argument("--objective", choices=["finish", "due", "stability"], default="finish")
    parser.add_argument("--edge-mode", choices=["native", "windows"], default="native")


def _summary(program: OKRProgram, result: PlanResult) -> dict[str, Any]:
    """The verdict, and the figures of an accepted plan: dates that failed the check are nobody's plan."""
    kpi = result.kpi if result.outcome.ok else None
    return {
        "scenario": result.scenario_id,
        "label": result.label,
        "ok": result.outcome.ok,
        "claim": result.outcome.claim.value,
        "proofs": result.outcome.proofs,
        "gap": result.outcome.gap,
        "says": verdict(result.outcome, program, variant=on_terms_of_its_own(result)),
        "detail": result.outcome.detail,
        "program_finish": kpi.program_finish if kpi else None,
        "late": kpi.late_count if kpi else None,
        "moved": kpi.moved_count if kpi else None,
        "hard_violations": result.outcome.domain_hard_violations,
        "plan_hash": result.evidence.get("plan_hash"),
    }


def cmd_synth(args: argparse.Namespace) -> int:
    program = generate(
        SyntheticSpec(
            projects=args.projects, seed=args.seed, deadline_slack=args.slack, infeasible=args.infeasible
        )
    )
    save_program(program, args.out)
    _print({"out": str(args.out), "tasks": len(program.tasks), "input_hash": fingerprint(program)})
    return 0


def cmd_import(args: argparse.Namespace) -> int:
    if args.files[0].suffix.lower() == ".xlsx":
        if len(args.files) != 1:
            raise ValueError("Excel-импорт принимает одну книгу со всеми ОКР")
        program = _read(
            read_excel,
            args.files[0],
            provenance=Provenance(
                kind=ProvenanceKind(args.provenance),
                source=args.files[0].name,
                source_file_hash=file_sha256(args.files[0]),
            ),
        )
        save_program(program, args.out)
        _print(
            {
                "out": str(args.out),
                "tasks": len(program.tasks),
                "projects": len(program.projects),
                "input_hash": fingerprint(program),
            }
        )
        return 0
    report = ImportReport()
    projects = []
    links = _read(read_links_csv, args.links) if args.links else []
    aliases = _read(read_aliases_csv, args.aliases) if args.aliases else {}
    for index, path in enumerate(args.files):
        if path.suffix.lower() == ".xer":
            imported, cross = _read(read_xer, path, report=report, deadline_hard=not args.soft_deadlines)
            for project in imported:
                project.source_hash = file_sha256(path)
            projects.extend(imported)
            links.extend(cross)
            continue
        if path.suffix.lower() in {".mpp", ".mpx"}:
            code = args.codes[index] if args.codes and index < len(args.codes) else f"okr{index + 1}"
            project = _read(read_mpp, path, code=code, report=report, deadline_hard=not args.soft_deadlines)
            project.source_hash = file_sha256(path)
            projects.append(project)
            continue
        code = args.codes[index] if args.codes and index < len(args.codes) else f"okr{index + 1}"
        project = _read(read_mspdi, path, code=code, report=report, deadline_hard=not args.soft_deadlines)
        project.source_hash = file_sha256(path)
        projects.append(project)
    if len({p.code for p in projects}) != len(projects):
        raise ValueError("коды ОКР повторяются: задайте --codes или переименуйте проекты в источнике")
    provenance = Provenance(
        kind=ProvenanceKind(args.provenance),
        source=", ".join(p.name for p in args.files),
        source_file_hash=fingerprint([p.source_hash for p in projects]),
    )
    program, merge = merge_projects(
        projects,
        program_id=args.program_id,
        name=args.name,
        status_date=args.status_date,
        links=links,
        provenance=provenance,
        aliases=aliases,
        resource_calendars=not args.no_resource_calendars,
    )
    losses = [item.as_dict() for item in report.losses + merge.losses]
    blocking = [item for item in losses if item["action"] != "info"]
    if args.losses:
        args.losses.write_text(json.dumps(losses, ensure_ascii=False, indent=1), encoding="utf-8")
    if args.strict and blocking:
        _print(
            {
                "error": "strict import refused: the file lost or approximated data",
                "losses": blocking,
            }
        )
        return 2
    save_program(program, args.out)
    _print(
        {
            "out": str(args.out),
            "projects": len(projects),
            "tasks": len(program.tasks),
            "shared_resources": merge.shared_resources,
            "capacity_conflicts": merge.capacity_conflicts,
            "notes": report.notes + merge.notes,
            "losses": losses,
        }
    )
    return 0


def cmd_template(args: argparse.Namespace) -> int:
    write_template(args.out)
    _print({"out": str(args.out), "sheets": len(TEMPLATE_SHEETS)})
    return 0


def cmd_diff(args: argparse.Namespace) -> int:
    _print(diff_programs(load_program(args.before), load_program(args.after)))
    return 0


def cmd_analyze(args: argparse.Namespace) -> int:
    program = load_program(args.program)
    analysis = analyze(program)
    _print(
        {
            "summary": analysis.summary(),
            "cpm_finish": analysis.cpm_finish,
            "milestone_risk": analysis.milestone_risk,
            "conflicts": [c.as_dict() for c in analysis.conflicts],
            "quality": [q.as_dict() for q in analysis.quality],
            "dcma": assess(program).as_dict(),
        }
    )
    return 0


def cmd_dcma(args: argparse.Namespace) -> int:
    assessment = assess(load_program(args.program))
    if args.json:
        _print(assessment.as_dict())
    else:
        sys.stdout.write(format_assessment(assessment))
    return 0


def cmd_solve(args: argparse.Namespace) -> int:
    program = load_program(args.program)
    result = plan(program, _config(args))
    if result.outcome.ok and args.explain:
        result.explanations = explain(program, result)
        attach_counterfactuals(program, result, top=args.counterfactuals)
    save_plan(result, args.out)
    _print(_summary(program, result))
    return 0 if result.outcome.ok else 1


def _moves(path: Path) -> dict[str, date]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    moves = raw.get("moves", raw) if isinstance(raw, dict) else None
    if not isinstance(moves, dict):
        raise ValueError(f"{path.name}: expected {{'moves': {{task_id: 'YYYY-MM-DD'}}}}")
    return {str(task_id): date.fromisoformat(str(day)) for task_id, day in moves.items()}


def cmd_check(args: argparse.Namespace) -> int:
    program = load_program(args.program)
    result = load_plan(args.plan)
    rejected = attestation_error(program, result)
    if rejected:
        _print({"accepted": False, "claim": result.outcome.claim.value, "error": rejected})
        return 1
    if args.moves and args.prove:
        raise ValueError("--prove доказывает сохранённый план: с правками (--moves) сначала пересчитайте его")
    if args.moves:
        checked = check_moves(program, result, _moves(args.moves))
        _print(
            {
                "hard": checked["hard"],
                "moved": checked["moved"],
                "kpi": checked["kpi"],
                "violations": checked["violations"][:200],
            }
        )
        return 1 if checked["hard"] else 0
    violations = check_plan(program, result.tasks)
    hard = [v for v in violations if v.severity is Severity.HARD]
    report = {"hard": len(hard), "violations": [v.model_dump(mode="json") for v in violations[:200]]}
    if not args.prove or hard:
        _print(report)
        return 1 if hard else 0
    proof = prove(program, result, limit_s=args.time_limit)
    beaten = proof.better is not None or proof.bound > proof.value
    _print({**report, "proof": {"says": proven_again(proof), "gap": None if beaten else proof.gap}})
    return 1 if beaten and result.outcome.claim is Claim.OPTIMAL else 0


def cmd_replan(args: argparse.Namespace) -> int:
    program = load_program(args.program)
    base = load_plan(args.plan)
    # The edited plan keeps the dates of this one: like check and export, a plan the gate refuses is
    # "no accepted plan" (1), whatever the outcome stored in it says.
    rejected = attestation_error(program, base)
    if rejected:
        _print({"error": rejected})
        return 1
    moves = _moves(args.moves)
    unknown = sorted(set(moves) - {row.task_id for row in base.tasks})
    if unknown:
        raise ValueError(f"{args.moves.name}: unknown tasks in moves: {unknown[:5]}")
    result = repair_with_moves(
        program,
        base,
        moves,
        _config(args),
        scenario_id=args.scenario_id,
        label=f"{args.scenario_id} · правка {base.scenario_id}: закреплено {len(moves)}",
        mode=args.mode,
    )
    if attestation_error(program, result):
        _print(_summary(program, result))
        return 1
    save_plan(result, args.out)
    _print(_summary(program, result))
    return 0


def cmd_explain(args: argparse.Namespace) -> int:
    program = load_program(args.program)
    result = load_plan(args.plan)
    solved = program_for_plan(program, result)
    rejected = attestation_error(solved, result)
    if rejected:
        _print({"error": rejected})
        return 1
    # Checked by the gate: the new reasons may be signed with the plan when it is written.
    made_here(result)
    result.explanations = explain(solved, result, limit=args.limit)
    attach_counterfactuals(solved, result, top=args.counterfactuals)
    if args.out:
        save_plan(result, args.out)
    _print([e.model_dump(mode="json") for e in result.explanations])
    return 0


def cmd_ask(args: argparse.Namespace) -> int:
    """A note from Yandex Cloud, citing facts of an accepted plan. Off unless configured."""
    program = load_program(args.program)
    result = load_plan(args.plan)
    rejected = attestation_error(program, result)
    if rejected:
        _print({"error": rejected})
        return 1
    settings = yandex_settings()
    if settings is None:
        sys.stderr.write(
            "SynAPS-ProgramPlan: языковая модель выключена. "
            "Чтобы отправить факты принятого плана в Yandex Cloud, задайте "
            "SYNAPS_PROGRAMPLAN_YANDEX_API_KEY и SYNAPS_PROGRAMPLAN_YANDEX_FOLDER.\n"
        )
        return 2
    key, folder, model = settings
    facts = facts_of(program, result)
    answer = ask(args.question, facts, lambda messages: yandex_complete(key, folder, model, messages))
    _print(
        {
            "model": f"gpt://{folder}/{model}/latest",
            "statements": [{"text": row.text, "fact_ids": row.fact_ids} for row in answer.statements],
            "dropped": answer.dropped,
        }
    )
    return 0 if answer.statements else 2


def cmd_witness(args: argparse.Namespace) -> int:
    program = load_program(args.program)
    witness = infeasibility_witness(program, time_limit_s=args.time_limit)
    _print(witness)
    return 1 if witness.get("infeasible") else 0


def _what_ifs(spec: str | None) -> list[WhatIf]:
    if not spec:
        return []
    path = Path(spec)
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list) or not all(isinstance(item, dict) for item in raw):
        raise ValueError(f"{path.name}: expected a list of what-if objects")
    try:
        return [_what_if(item) for item in raw]
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{path.name}: {exc}") from exc


def _what_if(item: dict[str, Any]) -> WhatIf:
    def table(name: str) -> dict[str, Any]:
        value = item.get(name, {})
        if not isinstance(value, dict):
            raise TypeError(f"{name} must be an object")
        return value

    dropped = item.get("drop_projects", [])
    if not isinstance(dropped, list):
        raise TypeError("drop_projects must be a list")
    return WhatIf(
        label=str(item.get("label", "Что если")),
        add_capacity={str(key): int(value) for key, value in table("add_capacity").items()},
        move_deadline={
            str(key): date.fromisoformat(str(value)) for key, value in table("move_deadline").items()
        },
        drop_projects=[str(project) for project in dropped],
        delay_task_wd={str(key): int(value) for key, value in table("delay_task_wd").items()},
    )


def cmd_scenarios(args: argparse.Namespace) -> int:
    program = load_program(args.program)
    scenario_set = run_scenarios(program, _config(args), what_ifs=_what_ifs(args.what_if))
    args.out_dir.mkdir(parents=True, exist_ok=True)
    for result in scenario_set.plans:
        if result.outcome.ok and args.explain:
            result.explanations = explain(program_for_plan(program, result), result)
        save_plan(result, args.out_dir / f"plan_{result.scenario_id}.json")
    _print(compare(program, scenario_set.plans))
    return 0 if any(p.outcome.ok for p in scenario_set.plans) else 1


def cmd_report(args: argparse.Namespace) -> int:
    program = load_program(args.program)
    plans = [load_plan(path) for path in args.plans]
    witness = json.loads(args.witness.read_text(encoding="utf-8")) if args.witness else None
    risk = _risk_for(program, plans, args.risk_runs, args.risk_scenario, args.seed)
    html_text = build_report(program, plans, analyze(program), witness, risk=risk)
    args.out.write_text(html_text, encoding="utf-8")
    # Accepted means the plan passes the publish gate on this program. A what-if plan
    # is checked on the change its file states and counted apart: its figures hold
    # only under that change, which the comparison table prints next to them. A plan
    # that claims acceptance and does not pass is shown without dates and fails the command.
    errors = [_report_error(program, p) for p in plans]
    what_if = [p.metadata.get("what_if") is not None for p in plans]
    rejected = [
        {"scenario": p.scenario_id, "error": error}
        for p, error in zip(plans, errors, strict=True)
        if p.outcome.ok and error
    ]
    summary: dict[str, Any] = {
        "out": str(args.out),
        "plans": len(plans),
        "accepted": sum(e is None and not w for e, w in zip(errors, what_if, strict=True)),
        "what_if": sum(e is None and w for e, w in zip(errors, what_if, strict=True)),
    }
    if rejected:
        summary["rejected"] = rejected
    _print(summary)
    return 1 if rejected else 0


def _report_error(program: OKRProgram, plan: PlanResult) -> str | None:
    try:
        return attestation_error(program_for_plan(program, plan), plan)
    except ValueError as exc:
        return str(exc)


def _risk_for(
    program: OKRProgram, plans: list[PlanResult], runs: int, scenario: str | None, seed: int
) -> RiskResult | None:
    if runs <= 0:
        return None
    accepted = [
        p
        for p in plans
        if attestation_error(program, p) is None and (scenario is None or p.scenario_id == scenario)
    ]
    if not accepted:
        if scenario is not None:
            raise ValueError(f"scenario {scenario!r} has no accepted plan for the risk section")
        return None
    return simulate(program, accepted[0], runs=runs, seed=seed)


def cmd_serve(args: argparse.Namespace) -> int:
    try:
        import uvicorn

        from synaps_programplan.auth import TokenStore
        from synaps_programplan.workbench import Workbench, create_app, exposure_refusal
    except ImportError as exc:
        sys.stderr.write(f"SynAPS-ProgramPlan: serve needs the api extra (pip install .[api]): {exc}\n")
        return 2
    program = load_program(args.program)
    plans = [load_plan(path) for path in args.plans]
    tokens = TokenStore.from_env()
    tls = bool(args.tls_cert or args.tls_key)
    if tls and not (args.tls_cert and args.tls_key):
        sys.stderr.write("SynAPS-ProgramPlan: TLS needs both --tls-cert and --tls-key\n")
        return 2
    refusal = exposure_refusal(args.host, authenticated=tokens.enabled, tls=tls)
    if refusal:
        sys.stderr.write(f"SynAPS-ProgramPlan: {refusal}\n")
        return 2
    for label, path in (("certificate", args.tls_cert), ("key", args.tls_key)):
        if path is not None and not path.is_file():
            sys.stderr.write(f"SynAPS-ProgramPlan: TLS {label} not found: {path}\n")
            return 2
    witness = json.loads(args.witness.read_text(encoding="utf-8")) if args.witness else None
    try:
        bench = Workbench(
            program=program,
            plans=plans,
            journal=args.journal,
            save_dir=args.save_dir or args.journal.parent,
            config=_config(args),
            witness=witness,
            risk=_risk_for(program, plans, args.risk_runs, None, args.seed),
            tokens=tokens,
        )
    except ValueError as exc:
        sys.stderr.write(f"SynAPS-ProgramPlan: {exc}\n")
        return 2
    if bench.restored:
        sys.stderr.write(f"SynAPS-ProgramPlan: restored edited variants {', '.join(bench.restored)}\n")
    scheme = "https" if tls else "http"
    sys.stderr.write(
        f"SynAPS-ProgramPlan workbench: {scheme}://{args.host}:{args.port}/ "
        f"({'roles from SYNAPS_PROGRAMPLAN_TOKENS' if tokens.enabled else 'local mode, one planner'})\n"
    )
    uvicorn.run(
        create_app(bench),
        host=args.host,
        port=args.port,
        log_level="warning",
        ssl_certfile=str(args.tls_cert) if args.tls_cert else None,
        ssl_keyfile=str(args.tls_key) if args.tls_key else None,
    )
    return 0


_EXPORT_FORMATS = {".xml": "MSPDI", ".xlsx": "XLSX"}


def cmd_export(args: argparse.Namespace) -> int:
    suffix = Path(args.out).suffix.lower()
    if suffix not in _EXPORT_FORMATS:
        raise ValueError(f"--out must end in .xml (MS Project) or .xlsx (Excel), not {suffix or 'nothing'!r}")
    program = load_program(args.program)
    result = load_plan(args.plan)
    rejected = attestation_error(program, result)
    if rejected:
        _print({"error": rejected})
        return 1
    if suffix == ".xlsx":
        write_plan_excel(program, result, args.out)
    else:
        write_plan_mspdi(program, result, args.out)
    _print(
        {
            "out": str(args.out),
            "format": _EXPORT_FORMATS[suffix],
            "tasks": len(result.tasks),
            "plan_hash": result.evidence.get("plan_hash"),
        }
    )
    return 0


def cmd_repair(args: argparse.Namespace) -> int:
    program = load_program(args.program)
    previous = load_plan(args.plan)
    # Its dates become the actual dates and the baseline of the new program: a plan the gate refuses
    # (edited, unsigned where plans are signed, or of another program) must not become history.
    rejected = attestation_error(program, previous)
    if rejected:
        _print({"error": rejected})
        return 1
    rolled = roll_forward(program, previous, args.status_date, freeze_wd=args.freeze_wd)
    disruption = Disruption(
        delay_wd=dict(_pair(item) for item in args.delay),
        unavailable=[_unavailable(item) for item in args.unavailable],
    )
    disrupted = apply_disruption(rolled, disruption)
    result = plan(
        disrupted, _config(args), scenario_id="repair", label=f"Перепланирование на {args.status_date}"
    )
    if result.outcome.ok:
        result.explanations = explain(disrupted, result)
    save_program(disrupted, args.out_program)
    save_plan(result, args.out)
    _print(_summary(disrupted, result))
    return 0 if result.outcome.ok else 1


def _pair(text: str) -> tuple[str, int]:
    key, _, value = text.partition("=")
    return key, int(value)


def _unavailable(text: str) -> tuple[str, date, date]:
    resource, start, end = text.split(":")
    return resource, date.fromisoformat(start), date.fromisoformat(end)


def cmd_risk(args: argparse.Namespace) -> int:
    program = load_program(args.program)
    accepted = load_plan(args.plan)
    # Like check and export: a plan the gate refuses is "no accepted plan" (1), not an input error (2).
    rejected = attestation_error(program, accepted)
    if rejected:
        _print({"error": rejected})
        return 1
    report = simulate(program, accepted, runs=args.runs, seed=args.seed)
    payload = report.as_dict()
    if args.out:
        args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    _print({key: value for key, value in payload.items() if key != "criticality"} if args.brief else payload)
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    """One command: synthetic program -> analysis -> scenarios -> explanations -> report."""
    out: Path = args.out_dir
    out.mkdir(parents=True, exist_ok=True)
    program = generate(
        SyntheticSpec(
            projects=args.projects,
            seed=args.seed,
            deadline_slack=3.0,
            enterprises=("Конструкторское бюро", "Опытный завод", "Испытательная станция", "Серийный завод"),
        )
    )
    save_program(program, out / "program.json")
    analysis = analyze(program)
    config = SolveConfig(time_limit_s=args.time_limit, seed=args.seed)
    what_ifs = [WhatIf(label="второй стенд TS-1", add_capacity={"stand-1": 1})]
    if len(program.projects) > 1:
        last = program.projects[-1]
        what_ifs.append(WhatIf(label=f"без {last.code}", drop_projects=[last.id]))
    scenario_set = run_scenarios(program, config, what_ifs=what_ifs)
    for result in scenario_set.plans:
        if result.outcome.ok:
            result.explanations = explain(program_for_plan(program, result), result)
        save_plan(result, out / f"plan_{result.scenario_id}.json")
    base = scenario_set.plans[0]
    if base.outcome.ok and attestation_error(program, base) is None:
        attach_counterfactuals(program, base, top=args.counterfactuals, config=config)
        save_plan(base, out / f"plan_{base.scenario_id}.json")
        write_plan_mspdi(program, base, out / "plan.xml")
        write_plan_excel(program, base, out / "plan.xlsx")
    tight = generate(SyntheticSpec(projects=args.projects, seed=args.seed, infeasible=True))
    witness = infeasibility_witness(tight, time_limit_s=max(4, args.time_limit // 2))
    (out / "witness_infeasible.json").write_text(json.dumps(witness, ensure_ascii=False, indent=1), "utf-8")
    plans = [p for p in scenario_set.plans if p.scenario_id[0] != "E" or p.outcome.ok]
    risk = simulate(program, base, runs=args.risk_runs, seed=args.seed) if base.outcome.ok else None
    if risk is not None:
        (out / "risk_A.json").write_text(json.dumps(risk.as_dict(), ensure_ascii=False, indent=1), "utf-8")
    (out / "report.html").write_text(build_report(program, plans, analysis, risk=risk), encoding="utf-8")
    (out / "report_infeasible.html").write_text(
        build_report(
            tight, [plan(tight, config, scenario_id="A", label="A · Сроки")], analyze(tight), witness
        ),
        encoding="utf-8",
    )
    _print(
        {
            "out_dir": str(out),
            "conflicts": analysis.summary(),
            "scenarios": compare(program, scenario_set.plans),
            "risk_p80": risk.program_finish.get("p80") if risk else None,
            "risk_drivers": [d.as_dict() for d in risk.drivers] if risk else [],
            "infeasible_witness": witness.get("text"),
        }
    )
    return 0 if base.outcome.ok else 1


def cmd_journal(args: argparse.Namespace) -> int:
    from synaps_programplan.journal import seal_journal

    key = args.key
    if args.key_file is not None:
        key = args.key_file.read_text(encoding="utf-8").strip() or None
    check = (
        seal_journal(args.journal, key=key, anchor=args.anchor)
        if args.seal
        else verify_journal(args.journal, anchor=args.anchor, key=key)
    )
    records = read_journal(args.journal)
    head = records[-1]["hash"] if records and check.ok else None
    _print(
        {
            "integrity": check.as_dict(),
            "head": head,
            "records": records[-args.tail :] if args.tail else records,
        }
    )
    return 0 if check.ok else 1


def cmd_doctor(args: argparse.Namespace) -> int:
    from synaps_programplan.stand import demo_checks, environment_checks, stand_ok

    checks = environment_checks()
    if args.demo is not None:
        checks += demo_checks(args.demo)
    ready = stand_ok(checks)
    _print({"ready": ready, "checks": [item.as_dict() for item in checks]})
    return 0 if ready else 1


def cmd_version(_: argparse.Namespace) -> int:
    _print(
        {
            "name": NAME,
            "version": VERSION,
            "synaps_commit": SYNAPS_COMMIT,
            "trl_iso16290": ISO16290_TRL,
            "claim_level": CLAIM_LEVEL,
        }
    )
    return 0


# The risk section of ``report`` and ``serve`` stays opt-in: on a large program a thousand
# draws with every driver take minutes, and the command was fast before.
_RISK_RUNS_HELP = f"раздел риска: число выборок, обычно {DEFAULT_RUNS}; по умолчанию 0 — без раздела"


def _whole(least: int, most: int | None = None) -> Callable[[str], int]:
    """An argument type: a whole number from ``least`` to ``most``."""

    def read(text: str) -> int:
        span = f"от {least}" + (f" до {most}" if most is not None else "")
        try:
            value = int(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"нужно целое число {span}, а не {text!r}") from None
        if value < least or (most is not None and value > most):
            raise argparse.ArgumentTypeError(f"нужно целое число {span}, а не {value}")
        return value

    return read


# A seed for CP-SAT and the risk draws.
_seed = _whole(0, MAX_SEED)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="SynAPS-ProgramPlan", description="SynAPS-ProgramPlan: сводный план программы ОКР"
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("synth", help="сгенерировать синтетическую программу")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--projects", type=_whole(1), default=4)
    p.add_argument("--seed", type=_seed, default=7)
    p.add_argument("--slack", type=float, default=1.8)
    p.add_argument("--infeasible", action="store_true")
    p.set_defaults(func=cmd_synth)

    p = sub.add_parser(
        "import",
        help="импорт MS Project (XML, MPP, MPX), Primavera XER (несколько файлов) или одной книги Excel",
    )
    p.add_argument("files", type=Path, nargs="+")
    p.add_argument("--codes", nargs="*")
    p.add_argument("--links", type=Path, help="CSV межпроектных связей")
    p.add_argument("--aliases", type=Path, help="CSV соответствий имён ресурсов: alias, canonical")
    p.add_argument("--program-id", default="program")
    p.add_argument("--name", default="Программа ОКР")
    p.add_argument("--status-date", type=date.fromisoformat)
    p.add_argument(
        "--soft-deadlines",
        action="store_true",
        help="крайний срок из MS Project и Primavera (Deadline, Must Finish By) как плановый, не директивный",
    )
    p.add_argument(
        "--no-resource-calendars",
        action="store_true",
        help="не переносить отпуска, ремонты и мощность по датам из календарей ресурсов",
    )
    p.add_argument("--provenance", choices=[k.value for k in ProvenanceKind], default="experiment")
    p.add_argument(
        "--strict",
        action="store_true",
        help="не записывать программу, если импорт что-то пропустил или приблизил",
    )
    p.add_argument("--losses", type=Path, help="JSON отчёта потерь импорта")
    p.add_argument("--out", type=Path, required=True)
    p.set_defaults(func=cmd_import)

    p = sub.add_parser("template", help="пустая книга Excel для сводной программы")
    p.add_argument("--out", type=Path, required=True)
    p.set_defaults(func=cmd_template)

    p = sub.add_parser("diff", help="что изменилось между двумя версиями программы")
    p.add_argument("before", type=Path)
    p.add_argument("after", type=Path)
    p.set_defaults(func=cmd_diff)

    for name, func, text in (
        ("analyze", cmd_analyze, "конфликты и качество исходных планов"),
        ("quality", cmd_analyze, "то же, что analyze"),
    ):
        p = sub.add_parser(name, help=text)
        p.add_argument("program", type=Path)
        p.set_defaults(func=func)

    p = sub.add_parser("dcma", help="14 проверок графика DCMA: по программе и по каждой ОКР")
    p.add_argument("program", type=Path)
    p.add_argument("--json", action="store_true", help="вывести JSON вместо таблицы")
    p.set_defaults(func=cmd_dcma)

    p = sub.add_parser("solve", help="построить сводный план")
    p.add_argument("program", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--explain", action="store_true")
    p.add_argument("--counterfactuals", type=_whole(0), default=0)
    _solve_args(p)
    p.set_defaults(func=cmd_solve)

    p = sub.add_parser("check", help="независимая проверка плана (и ручных правок)")
    p.add_argument("program", type=Path)
    p.add_argument("plan", type=Path)
    p.add_argument("--moves", type=Path, help="JSON правок из отчёта: {moves: {task_id: дата}}")
    p.add_argument(
        "--prove",
        action="store_true",
        help="доказать заново, без ядра, что плана лучше нет, или найти его",
    )
    p.add_argument(
        "--time-limit", type=_whole(1), default=60, help="предел работы --prove, с (по умолчанию 60)"
    )
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("replan", help="закрепить ручные правки и пересчитать остальной план")
    p.add_argument("program", type=Path)
    p.add_argument("plan", type=Path)
    p.add_argument("--moves", type=Path, required=True)
    p.add_argument("--scenario-id", default="R1")
    p.add_argument(
        "--mode",
        choices=["stable", "optimise"],
        default="stable",
        help="stable — минимум перестановок относительно исходного плана; optimise — пересчитать сроки",
    )
    p.add_argument("--out", type=Path, required=True)
    _solve_args(p)
    p.set_defaults(func=cmd_replan)

    p = sub.add_parser("serve", help="рабочее место планировщика: отчёт с правкой, решения, журнал")
    p.add_argument("program", type=Path)
    p.add_argument("plans", type=Path, nargs="+")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=_whole(1, 65535), default=8765)
    p.add_argument("--journal", type=Path, default=Path("decisions.jsonl"))
    p.add_argument("--save-dir", type=Path, help="куда сохранять принятые варианты с правками")
    p.add_argument("--tls-cert", type=Path, help="сертификат TLS; обязателен, если --host не локальный")
    p.add_argument("--tls-key", type=Path, help="закрытый ключ TLS")
    p.add_argument("--witness", type=Path)
    p.add_argument("--risk-runs", type=_whole(0), default=0, help=_RISK_RUNS_HELP)
    _solve_args(p)
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("explain", help="объяснить сдвиги принятого плана")
    p.add_argument("program", type=Path)
    p.add_argument("plan", type=Path)
    p.add_argument("--limit", type=_whole(1))
    p.add_argument("--counterfactuals", type=_whole(0), default=3)
    p.add_argument("--out", type=Path)
    p.set_defaults(func=cmd_explain)

    p = sub.add_parser(
        "ask",
        help="записка по фактам принятого плана; модель Яндекса выключена, пока не заданы ключ и каталог",
    )
    p.add_argument("program", type=Path)
    p.add_argument("plan", type=Path)
    p.add_argument("--question", required=True)
    p.set_defaults(func=cmd_ask)

    p = sub.add_parser("witness", help="почему программа невыполнима")
    p.add_argument("program", type=Path)
    p.add_argument("--time-limit", type=_whole(1), default=8)
    p.set_defaults(func=cmd_witness)

    p = sub.add_parser("scenarios", help="варианты A, B, C, D и P; с --what-if и E")
    p.add_argument("program", type=Path)
    p.add_argument("--out-dir", type=Path, required=True)
    p.add_argument("--what-if", help="JSON со списком сценариев «что если»")
    p.add_argument("--explain", action="store_true")
    _solve_args(p)
    p.set_defaults(func=cmd_scenarios)

    p = sub.add_parser("report", help="HTML-отчёт: Гант, загрузка, сценарии, объяснения")
    p.add_argument("program", type=Path)
    p.add_argument("plans", type=Path, nargs="+")
    p.add_argument("--witness", type=Path)
    p.add_argument("--risk-runs", type=_whole(0), default=0, help=_RISK_RUNS_HELP)
    p.add_argument("--risk-scenario", help="вариант для раздела риска (по умолчанию первый принятый)")
    p.add_argument("--seed", type=_seed, default=42)
    p.add_argument("--out", type=Path, required=True)
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("export", help="принятый план в MS Project XML (.xml) или в Excel (.xlsx)")
    p.add_argument("program", type=Path)
    p.add_argument("plan", type=Path)
    p.add_argument("--out", type=Path, required=True, help="формат по расширению: .xml или .xlsx")
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("repair", help="перепланирование на новую дату статуса")
    p.add_argument("program", type=Path)
    p.add_argument("plan", type=Path)
    p.add_argument("--status-date", type=date.fromisoformat, required=True)
    p.add_argument("--freeze-wd", type=_whole(0), default=10)
    p.add_argument("--delay", action="append", default=[], help="task_id=+рабочих дней")
    p.add_argument("--unavailable", action="append", default=[], help="resource_id:YYYY-MM-DD:YYYY-MM-DD")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--out-program", type=Path, required=True)
    _solve_args(p)
    p.set_defaults(func=cmd_repair)

    p = sub.add_parser("risk", help="P50/P80/P90 по принятому плану")
    p.add_argument("program", type=Path)
    p.add_argument("plan", type=Path)
    p.add_argument(
        "--runs", type=_whole(1), default=DEFAULT_RUNS, help=f"число выборок (по умолчанию {DEFAULT_RUNS})"
    )
    p.add_argument("--seed", type=_seed, default=42)
    p.add_argument("--out", type=Path, help="сохранить результат в JSON")
    p.add_argument("--brief", action="store_true", help="без индекса критичности по каждой работе")
    p.set_defaults(func=cmd_risk)

    p = sub.add_parser("demo", help="демонстрация одной командой")
    p.add_argument("--out-dir", type=Path, default=Path("out/demo"))
    p.add_argument("--projects", type=_whole(1), default=4)
    p.add_argument("--seed", type=_seed, default=7)
    p.add_argument("--time-limit", type=_whole(1), default=10)
    p.add_argument("--counterfactuals", type=_whole(0), default=3)
    p.add_argument(
        "--risk-runs",
        type=_whole(0),
        default=DEFAULT_RUNS,
        help=f"число выборок риска варианта A (по умолчанию {DEFAULT_RUNS})",
    )
    p.set_defaults(func=cmd_demo)

    p = sub.add_parser("journal", help="журнал решений: записи и проверка целостности цепочки")
    p.add_argument("journal", type=Path)
    p.add_argument("--tail", type=_whole(0), default=0)
    p.add_argument("--anchor", help="хеш последней записи, сохранённый вне журнала")
    keys = p.add_mutually_exclusive_group()
    keys.add_argument(
        "--key-file", type=Path, help="файл с ключом подписи; иначе переменная SYNAPS_PROGRAMPLAN_JOURNAL_KEY"
    )
    keys.add_argument("--key", help="ключ подписи в командной строке: его видно в списке процессов")
    p.add_argument("--seal", action="store_true", help="записать печать головной записи, если её ещё нет")
    p.set_defaults(func=cmd_journal)

    p = sub.add_parser("doctor", help="проверка стенда: сборка, языковая модель, файлы показа")
    p.add_argument("--demo", type=Path, help="каталог показа, например out/demo")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("version")
    p.set_defaults(func=cmd_version)
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8")
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING)
    if not args.verbose:
        logging.getLogger("synaps").setLevel(logging.WARNING)
    try:
        code: int = args.func(args)
    except (
        ValidationError,
        ValueError,
        json.JSONDecodeError,
        FileNotFoundError,
        IsADirectoryError,
        NotADirectoryError,
        PermissionError,
    ) as exc:
        sys.stderr.write(f"SynAPS-ProgramPlan: input error: {exc}\n")
        return 2
    return code
