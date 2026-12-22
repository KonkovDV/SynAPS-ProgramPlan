"""Self-contained interactive HTML report (requirement F5).

One file, no CDN, no network: embedded JSON + vanilla JS/SVG. Only plans with
``outcome.ok`` get a Gantt chart; rejected or infeasible scenarios appear in
the comparison table with their verdict and no dates.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import re
from datetime import date
from importlib import resources
from typing import Any

from synaps_programplan.calendar import DayCounter, is_provisional, reference_anchor
from synaps_programplan.compiler import Compiled, compile_program, program_calendar
from synaps_programplan.conflicts import Analysis
from synaps_programplan.kpi import resource_profiles
from synaps_programplan.model import (
    OKRProgram,
    TaskStatus,
    counted_links,
    okr_finishes,
    own_dates,
    required_changeover,
)
from synaps_programplan.montecarlo import RiskResult
from synaps_programplan.publish import attestation_error
from synaps_programplan.readiness import readiness_map
from synaps_programplan.result import PlanResult
from synaps_programplan.scenarios import compare
from synaps_programplan.versions import CLAIM_LEVEL, ISO16290_TRL, NAME, SYNAPS_COMMIT, VERSION
from synaps_programplan.wording import described, said_amount


def report_data(
    program: OKRProgram,
    plans: list[PlanResult],
    analysis: Analysis | None = None,
    witness: dict[str, Any] | None = None,
    risk: RiskResult | None = None,
) -> dict[str, Any]:
    compiled = compile_program(program)
    axis_days = [d.isoformat() for d in compiled.axis.days]
    ends = {okr.project_id: list(okr.tasks) for okr in okr_finishes(program)}
    projects = [
        {
            "id": p.id,
            "code": p.code,
            "name": p.name,
            "enterprise": p.enterprise,
            "deadline": _iso(p.deadline),
            "due": _iso(p.due_date),
            # The work the OKR can end with: its planned date is held against the last of them.
            "ends": ends.get(p.id, []),
        }
        for p in program.projects
    ]
    tasks = {task.id: task for task in program.tasks}
    own = own_dates(program)
    rules = _edit_rules(program, compiled)
    resources = [
        {
            "id": r.id,
            "code": r.code,
            "name": r.name,
            "kind": r.kind.value,
            "capacity": r.capacity_units,
            "said": said_amount(r, r.capacity_units),
        }
        for r in program.resources
    ]
    scenarios: list[dict[str, Any]] = []
    comparison = compare(program, plans)
    for result, compared in zip(plans, comparison, strict=True):
        refused = attestation_error(program, result)
        entry: dict[str, Any] = {
            "id": result.scenario_id,
            "label": result.label,
            "ok": refused is None,
            "claim": result.outcome.claim.value,
            "says": compared["says"],
            "detail": result.outcome.detail,
            "evidence": result.evidence,
        }
        if compared["ok"] and refused is not None:
            entry["what_if"] = True  # solved on a changed program: its figures are in the comparison
        elif refused is not None and result.outcome.ok:
            entry["detail"] = refused
        if refused is None:
            explanations = {e.task_id: e.model_dump(mode="json") for e in result.explanations}
            entry["tasks"] = [
                {
                    "id": row.task_id,
                    "project": row.project_id,
                    "wbs": tasks[row.task_id].wbs_id,
                    "name": row.name,
                    "article": _article_code(program, tasks[row.task_id].test_article_id),
                    "start": row.start.isoformat(),
                    "finish": row.finish.isoformat(),
                    "duration": row.duration_wd,
                    "milestone": row.is_milestone,
                    **({"opens": True} if tasks[row.task_id].opens_day else {}),
                    "status": row.status.value,
                    "critical": row.critical,
                    "float": row.total_float_wd,
                    "shift": row.shift_wd,
                    "ref_start": row.reference_start.isoformat() if row.reference_start else None,
                    "ref_finish": row.reference_finish.isoformat() if row.reference_finish else None,
                    **_progress(program, compiled.axis, tasks[row.task_id], row),
                    "deadline": _iso(tasks[row.task_id].hard_finish),
                    "due": _iso(own.get(row.task_id)),
                    # Working days from the status date to its start and end, the past below zero.
                    "at": [
                        (compiled.fixed_anchor.get(row.task_id) or (row.start_index, None))[0],
                        row.end_index,
                    ],
                    **rules[row.task_id],
                    "bound": row.bound,
                    "mode": row.mode_code,
                    "demands": [
                        {
                            "resource": d.resource_id or row.bound.get(d.skill_id or ""),
                            "skill": d.skill_id,
                            "units": d.units,
                        }
                        for d in tasks[row.task_id].demands_for(row.mode_code)
                    ],
                    "why": explanations.get(row.task_id),
                    **_setup_field(program, compiled, row, result.tasks),
                }
                for row in result.tasks
            ]
            last = max((row.end_index for row in result.tasks), default=0) + 5
            load = resource_profiles(program, compiled, result.tasks)
            entry["load"] = {rid: values[:last] for rid, values in load.items()}
            entry["kpi"] = result.kpi.model_dump(mode="json") if result.kpi else None
            entry["violations"] = described(result.violations, program)
            entry["readiness"] = [step.as_dict() for step in readiness_map(program, result)]
        scenarios.append(entry)
    edges = [
        {
            "src": e.src_task_id,
            "dst": e.dst_task_id,
            "type": e.type.value,
            "lag": e.lag_wd,
            "max_lag": e.max_lag_wd,
        }
        for e in counted_links(program)  # the page compares boundaries of days, as the plan does
        if e.hard
    ]
    years = sorted({d.year for d in compiled.axis.days})
    return {
        "program": {
            "id": program.program.id,
            "name": program.program.name,
            "status_date": program.program.planning_start.isoformat(),
            "provenance": program.provenance.kind.value,
        },
        "axis": axis_days,
        "availability": {rid: values for rid, values in compiled.availability.items()},
        "projects": projects,
        "wbs": [
            {"id": node.id, "project": node.project_id, "code": node.code, "name": node.name}
            for node in program.wbs
        ],
        "resources": resources,
        "edges": edges,
        "changeovers": [
            [row.resource_id, row.from_state_id, row.to_state_id, row.duration_wd]
            for row in program.changeovers
        ],
        "scenarios": scenarios,
        "comparison": comparison,
        "conflicts": [c.as_dict() for c in analysis.conflicts] if analysis else [],
        "quality": [q.as_dict() for q in analysis.quality] if analysis else [],
        "witness": witness,
        "versions": {
            "name": NAME,
            "version": VERSION,
            "synaps": SYNAPS_COMMIT,
            "trl": ISO16290_TRL,
            "claim_level": CLAIM_LEVEL,
        },
        "provisional_years": [y for y in years if is_provisional(y)],
        "done_ids": [t.id for t in program.tasks if t.status is TaskStatus.DONE],
        "risk": _risk(risk, tasks) if risk else None,
    }


def _edit_rules(program: OKRProgram, compiled: Compiled) -> dict[str, dict[str, Any]]:
    """What the page needs to judge a moved task the way ``check_plan`` does: its own rules
    (not earlier than, a fixed date, a shift limit) and its place on a stand with changeovers."""
    counter = DayCounter(program_calendar(program))
    approved = program.reference_dates()
    freeze = program.freeze
    out: dict[str, dict[str, Any]] = {}
    for task in program.tasks:
        rules: dict[str, Any] = {}
        if task.id in compiled.stand_task:
            rules["stand"] = list(compiled.stand_task[task.id])
        if task.status is TaskStatus.PLANNED:
            if task.earliest_start is not None:
                rules["earliest"] = task.earliest_start.isoformat()
            if task.id in approved:
                start, finish = approved[task.id]
                frozen = freeze.freeze_until is not None and start < freeze.freeze_until
                held = frozen or (task.pinned and freeze.freeze_pinned)
                if held or task.shift_limit_wd is not None:
                    anchor = reference_anchor(counter, start, finish, task.closes_day)
                    rules["ref_at"] = anchor - compiled.base_ordinal
                    if held:
                        rules["held"] = "PINNED_MOVED" if task.pinned else "FROZEN_MOVED"
                    else:
                        rules["shift_limit"] = task.shift_limit_wd
        out[task.id] = rules
    return out


def _risk(risk: RiskResult, tasks: dict[str, Any]) -> dict[str, Any]:
    payload = risk.as_dict()
    critical = sorted(risk.criticality.items(), key=lambda item: (-item[1], item[0]))
    payload["criticality_top"] = [
        {
            "task_id": task_id,
            "name": tasks[task_id].name,
            "project": tasks[task_id].project_id,
            "index": share,
        }
        for task_id, share in critical[:15]
        if share > 0 and task_id in tasks
    ]
    payload.pop("criticality")
    payload["milestone_risk"] = [
        {**item.as_dict(), "project": tasks[item.task_id].project_id if item.task_id in tasks else ""}
        for item in risk.milestone_risk
    ]
    return payload


def _article_code(program: OKRProgram, article_id: str | None) -> str | None:
    if article_id is None:
        return None
    for article in program.articles:
        if article.id == article_id:
            return article.code
    return article_id


def _slip(axis: Any, left: date | None, right: date | None) -> int | None:
    if left is None or right is None:
        return None
    return int(axis.boundary_after(right) - axis.boundary_after(left))


def _progress(program: OKRProgram, axis: Any, source: Any, row: Any) -> dict[str, Any]:
    """Baseline, actual and forecast dates, plus the slip of the finish against each."""
    status_date = program.program.planning_start
    baseline_start = source.baseline_start or row.reference_start
    baseline_finish = source.baseline_finish or row.reference_finish
    if source.status is TaskStatus.DONE:
        forecast_start = forecast_finish = None
    elif source.status is TaskStatus.IN_PROGRESS:
        forecast_start, forecast_finish = status_date, row.finish
    else:
        forecast_start, forecast_finish = row.start, row.finish
    anchor = source.planned_finish or baseline_finish
    fact_slip = None
    if source.status is TaskStatus.DONE and source.actual_finish is not None:
        fact_slip = _slip(axis, anchor, source.actual_finish)
    elif source.status is TaskStatus.IN_PROGRESS:
        fact_slip = _slip(axis, anchor, row.finish)
    return {
        "percent": source.progress_percent(),
        "baseline_start": _iso(baseline_start),
        "baseline_finish": _iso(baseline_finish),
        "actual_start": _iso(source.actual_start),
        "actual_finish": _iso(source.actual_finish),
        "forecast_start": _iso(forecast_start),
        "forecast_finish": _iso(forecast_finish),
        "baseline_slip_wd": _slip(axis, baseline_finish, row.finish),
        "fact_slip_wd": fact_slip,
    }


def _iso(value: date | None) -> str | None:
    return value.isoformat() if value else None


def _json_for_script(data: dict[str, Any]) -> str:
    """JSON that cannot close the surrounding script block.

    The replacement is case-blind: every ``<``, ``>`` and ``&`` becomes a
    Unicode escape, as do the line separators U+2028 and U+2029.
    """
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return (
        payload.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


_SCRIPT_BLOCK = re.compile(r"<script\b([^>]*)>(.*?)</script>", re.DOTALL | re.IGNORECASE)
_SLOT = re.compile(r"__(TITLE|DATA|SCRIPT_SRC)__")


def _script_hash(body: str) -> str:
    digest = hashlib.sha256(body.encode("utf-8")).digest()
    return "sha256-" + base64.b64encode(digest).decode("ascii")


def _script_src(page: str, nonce: str | None) -> str:
    """CSP source for the inline scripts of the page.

    A hash is of the exact script text. A hash and ``'unsafe-inline'`` together
    make the browser ignore ``'unsafe-inline'``, so styles stay on
    ``'unsafe-inline'`` alone: the page sets colours from script.
    """
    if nonce is not None:
        if re.fullmatch(r"[0-9a-f]+", nonce) is None:
            raise ValueError("CSP nonce must be hexadecimal")
        return f"'nonce-{nonce}'"
    bodies = _SCRIPT_BLOCK.findall(page)
    if not bodies:
        raise RuntimeError("report has no script to pin")
    return " ".join(f"'{_script_hash(body)}'" for _attrs, body in bodies)


def _stamp_nonce(page: str, nonce: str) -> str:
    return _SCRIPT_BLOCK.sub(
        lambda match: f'<script nonce="{nonce}"{match.group(1)}>{match.group(2)}</script>',
        page,
    )


def _fill(parts: list[str], values: dict[str, str]) -> str:
    """Template text at even positions, slot names at odd ones, filled in one pass."""
    return "".join(values[part] if index % 2 else part for index, part in enumerate(parts))


def _setup_field(program: OKRProgram, compiled: Any, row: Any, rows: list[Any]) -> dict[str, Any]:
    """The changeover right before this task: from the job before it on the stand, as the check books it."""
    place = compiled.stand_task.get(row.task_id)
    if place is None:
        return {}
    before = [
        other
        for other in rows
        if other.task_id != row.task_id
        and other.start_index < other.end_index <= row.start_index
        and compiled.stand_task.get(other.task_id, ("", ""))[0] == place[0]
    ]
    if not before:
        return {}
    previous = max(before, key=lambda other: (other.end_index, other.task_id))
    states = {item.id: item for item in program.stand_states}
    from_state = states[compiled.stand_task[previous.task_id][1]]
    required = required_changeover(program, place[0], from_state.id, place[1])
    if required <= 0:
        return {}
    from_code, named = from_state.code, states[place[1]]
    start = compiled.axis.start_date(row.start_index - required)
    finish = compiled.axis.finish_date(row.start_index - required, row.start_index)
    return {
        "setup": {
            "start": start.isoformat(),
            "finish": finish.isoformat(),
            "days": required,
            "from_code": from_code,
            "to_code": named.code,
        }
    }


def render_html(data: dict[str, Any], title: str | None = None, *, nonce: str | None = None) -> str:
    """The report page. The template is cut at its slots once, before anything is put in them,
    so a name that spells a slot (``__DATA__``) stays text and fills nothing."""
    payload = _json_for_script(data)
    heading = html.escape(title or f"Сводный план программы ОКР — {data['program']['name']}")
    template = resources.files("synaps_programplan").joinpath("report_template.html").read_text("utf-8")
    parts = _SLOT.split(template)
    slots = parts[1::2]
    if slots.count("DATA") != 1:
        raise RuntimeError("report template must have exactly one data placeholder")
    if "SCRIPT_SRC" not in slots:
        raise RuntimeError("report template has no script policy placeholder")
    values = {"TITLE": heading, "DATA": payload, "SCRIPT_SRC": ""}
    # The policy sits in the head, outside every script, so the scripts hash the same before and after.
    values["SCRIPT_SRC"] = _script_src(_fill(parts, values), nonce)
    page = _fill(parts, values)
    return page if nonce is None else _stamp_nonce(page, nonce)


def build_report(
    program: OKRProgram,
    plans: list[PlanResult],
    analysis: Analysis | None = None,
    witness: dict[str, Any] | None = None,
    title: str | None = None,
    risk: RiskResult | None = None,
) -> str:
    return render_html(report_data(program, plans, analysis, witness, risk), title)
