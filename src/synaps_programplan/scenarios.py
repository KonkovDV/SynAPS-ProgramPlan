"""Alternative plans with their impact (requirement F4).

Until the kernel returns solution sets, alternatives are produced by an outer
loop over scenario profiles (each one a different SynAPS solve):

A "Сроки"        - minimise lateness: of every OKR against its planned date, or its
                   finish when it has none, and of every task with a date of its own.
B "Ресурсы"      - same, with a capacity reserve on the resources that OKRs share: the people of
                   a group keep it together, a stand or a person that work asks for by name keeps
                   its own. Only when there is something to keep (``reserve_of``).
C "Стабильность" - minimum total delay against the approved plan, nothing earlier than
                   approved unless there is no such plan.
D "Баланс"       - program finish within (1+eps) of A, then as C.
P "Приоритет"    - lexicographic by OKR priority: OKRs of the top level are
                   planned first, their finish and milestone dates become
                   upper bounds, then the next level is added (only when the
                   projects carry at least two priority levels).
E "Что если"     - A on a modified program (extra capacity, moved milestone,
                   dropped OKR, delayed task).

A plan with the dates of an earlier one is marked with its id (``duplicate_of``).
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date

from synaps_programplan.compiler import compile_program
from synaps_programplan.levers import Adjustments, on_terms_of_its_own
from synaps_programplan.model import OKRProgram, TaskStatus, okr_finishes
from synaps_programplan.planner import NothingToPlan, SolveConfig, plan, without_plan
from synaps_programplan.publish import attestation_error
from synaps_programplan.result import Claim, PlanResult
from synaps_programplan.wording import said_amount, verdict


@dataclass
class WhatIf:
    label: str = "Что если"
    add_capacity: dict[str, int] = field(default_factory=dict)
    move_deadline: dict[str, date] = field(default_factory=dict)
    drop_projects: list[str] = field(default_factory=list)
    delay_task_wd: dict[str, int] = field(default_factory=dict)


@dataclass
class ScenarioSet:
    plans: list[PlanResult]
    duplicates: dict[str, str]

    def by_id(self, scenario_id: str) -> PlanResult:
        return next(p for p in self.plans if p.scenario_id == scenario_id)


def shared_resources(program: OKRProgram) -> list[str]:
    """Resources that the open work of two OKRs or more asks for, by name or by a skill."""
    users: dict[str, set[str]] = defaultdict(set)
    holders: dict[str, list[str]] = defaultdict(list)
    for resource in program.resources:
        for skill in set(resource.skills):
            holders[skill].append(resource.id)
    for task in program.tasks:
        for demand in task.all_demands() if task.status is not TaskStatus.DONE else ():
            if demand.resource_id is not None:
                users[demand.resource_id].add(task.project_id)
            elif demand.skill_id is not None:
                for rid in holders.get(demand.skill_id, []):
                    users[rid].add(task.project_id)
    return sorted(rid for rid, projects in users.items() if len(projects) > 1)


def reserve_of(program: OKRProgram, levers: Adjustments) -> dict[str, dict[str, int]]:
    """Units that a plan under ``levers.capacity_scale`` keeps free on a day without absences.

    By resource for the work that asks for it by name, by skill for the work that asks for a group.
    A resource that one of its tasks takes whole, a stand of one unit or a person on full time, has
    nothing to keep.
    """
    compiled = compile_program(program, levers)
    whole = replace(compiled.table, reserved={}, spared={})
    kept: dict[str, dict[str, int]] = {"resources": {}, "skills": {}}
    for key in compiled.rows:
        kind, _, ref = key.partition(":")
        if kind != "res":
            days = zip(whole.units(key), compiled.table.units(key), strict=True)
            kept["skills" if kind == "skill" else "resources"][ref] = max(all_ - left for all_, left in days)
    return kept


def what_if_of(result: PlanResult) -> WhatIf | None:
    """The change a what-if plan was solved with, as its file states it; None for other plans.

    The file is not trusted: the caller validates the change against the base
    program (``apply_what_if`` does) and shows it next to the figures, because
    a change written into a file can make any dates look feasible.
    """
    raw = result.metadata.get("what_if")
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("metadata.what_if must be an object")
    added = raw.get("add_capacity") or {}
    moved = raw.get("move_deadline") or {}
    delayed = raw.get("delay_task_wd") or {}
    dropped = raw.get("drop_projects") or []
    if not isinstance(added, dict) or not isinstance(moved, dict) or not isinstance(delayed, dict):
        raise ValueError("metadata.what_if: add_capacity, move_deadline and delay_task_wd must be objects")
    if not isinstance(dropped, list):
        raise ValueError("metadata.what_if: drop_projects must be a list")
    try:
        return WhatIf(
            label=str(raw.get("label") or "Что если"),
            add_capacity={str(key): _integer(value) for key, value in added.items()},
            move_deadline={str(key): date.fromisoformat(str(value)) for key, value in moved.items()},
            drop_projects=[str(item) for item in dropped],
            delay_task_wd={str(key): _integer(value) for key, value in delayed.items()},
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(f"metadata.what_if: {exc}") from exc


def _integer(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{value!r} is not an integer")
    return value


def program_for_plan(program: OKRProgram, result: PlanResult) -> OKRProgram:
    """Program this plan was solved on.

    What-if plans store the change in ``metadata['what_if']`` and were solved
    on that changed program. The argument must be the base program: applying
    the change twice will not match the plan hash, and the caller should refuse.
    Use it to read and compare a what-if plan, never to publish one: export and
    acceptance attest a plan against the base program only (``workbench``).
    """
    what_if = what_if_of(result)
    return program if what_if is None else apply_what_if(program, what_if)


def check_what_if(program: OKRProgram, what_if: WhatIf) -> None:
    """Refuse a change that names what the program lacks or that is not a delay.

    A delay shortens nothing and adds no capacity it does not name; an unknown
    resource, task or project would otherwise be ignored without a word.
    """
    resources = {resource.id for resource in program.resources}
    tasks = {task.id for task in program.tasks}
    projects = {project.id for project in program.projects}
    unknown = sorted(set(what_if.add_capacity) - resources)
    if unknown:
        raise ValueError(f"what-if add_capacity: unknown resources {unknown[:5]}")
    if any(units == 0 for units in what_if.add_capacity.values()):
        raise ValueError("what-if add_capacity: a change of 0 units changes nothing")
    unknown = sorted((set(what_if.move_deadline) | set(what_if.delay_task_wd)) - tasks)
    if unknown:
        raise ValueError(f"what-if: unknown tasks {unknown[:5]}")
    unknown = sorted(set(what_if.drop_projects) - projects)
    if unknown:
        raise ValueError(f"what-if drop_projects: unknown projects {unknown[:5]}")
    negative = sorted(task for task, days in what_if.delay_task_wd.items() if days < 0)
    if negative:
        raise ValueError(f"what-if delay_task_wd: a delay cannot be negative {negative[:5]}")


def describe_what_if(program: OKRProgram, what_if: WhatIf) -> list[str]:
    """The change in words, with names from the base program, for the comparison table."""
    resources = {resource.id: resource for resource in program.resources}
    tasks = {task.id: task.name for task in program.tasks}
    projects = {project.id: project.code or project.name for project in program.projects}
    out = []
    for resource_id, units in sorted(what_if.add_capacity.items()):
        resource, sign = resources.get(resource_id), "+" if units > 0 else "−"
        said = said_amount(resource, abs(units)) if resource else f"{abs(units)} ед."
        out.append(f"«{resource.name if resource else resource_id}»: {sign}{said}")
    for task_id, day in sorted(what_if.move_deadline.items()):
        out.append(f"срок «{tasks.get(task_id, task_id)}» — {day.strftime('%d.%m.%Y')}")
    for project_id in what_if.drop_projects:
        out.append(f"без {projects.get(project_id, project_id)}")
    for task_id, days in sorted(what_if.delay_task_wd.items()):
        out.append(f"«{tasks.get(task_id, task_id)}» длиннее на {days} р.д.")
    return out


def apply_what_if(program: OKRProgram, what_if: WhatIf) -> OKRProgram:
    check_what_if(program, what_if)
    data = program.model_dump()
    dropped = set(what_if.drop_projects)
    if dropped:
        keep = {t["id"] for t in data["tasks"] if t["project_id"] not in dropped}
        data["projects"] = [p for p in data["projects"] if p["id"] not in dropped]
        data["wbs"] = [w for w in data["wbs"] if w["project_id"] not in dropped]
        data["tasks"] = [t for t in data["tasks"] if t["id"] in keep]
        data["dependencies"] = [
            d for d in data["dependencies"] if d["src_task_id"] in keep and d["dst_task_id"] in keep
        ]
        if data.get("baseline"):
            data["baseline"]["task_dates"] = {
                k: v for k, v in data["baseline"]["task_dates"].items() if k in keep
            }
        drivers = []
        for driver in data.get("risk_drivers", []):
            driver["task_ids"] = [t for t in driver["task_ids"] if t in keep]
            if driver["task_ids"]:
                drivers.append(driver)
        data["risk_drivers"] = drivers
    for resource in data["resources"]:
        resource["capacity_units"] += what_if.add_capacity.get(resource["id"], 0)
    for task in data["tasks"]:
        if task["id"] in what_if.move_deadline:
            task["deadline"] = what_if.move_deadline[task["id"]]
            task["latest_finish"] = None
        if task["id"] in what_if.delay_task_wd and task["status"] == TaskStatus.PLANNED:
            extra = what_if.delay_task_wd[task["id"]]
            task["duration_wd"] += extra
            # Every mode takes the delay, so the task stays as long as its shortest mode.
            for mode in task.get("modes") or []:
                mode["duration_wd"] += extra
    return OKRProgram.model_validate(data)


def run_scenarios(
    program: OKRProgram,
    config: SolveConfig | None = None,
    *,
    what_ifs: list[WhatIf] | None = None,
    epsilon: float = 0.05,
    reserve: float = 0.8,
) -> ScenarioSet:
    config = config or SolveConfig()
    # A change that names what the program lacks is refused here, before the minutes of solving.
    changed = [(what_if, apply_what_if(program, what_if)) for what_if in what_ifs or []]
    plans: list[PlanResult] = []
    base = plan(program, config, scenario_id="A", label="A · Сроки")
    plans.append(base)

    shared = shared_resources(program)
    resource_plan: PlanResult | None = None
    for scale in (reserve, (1 + reserve) / 2):
        levers = Adjustments(capacity_scale=dict.fromkeys(shared, scale))
        kept = reserve_of(program, levers)
        if not any(units for rows in kept.values() for units in rows.values()):
            break  # nothing to keep: the plan would be A under another name
        resource_plan = plan(
            program,
            config,
            scenario_id="B",
            label=f"B · Ресурсы (резерв {round(100 * (1 - scale))}% общих ресурсов, где он возможен)",
            adjustments=levers,
            warm_start=base,
        )
        resource_plan.metadata["capacity_reserve"] = round(1 - scale, 3)
        resource_plan.metadata["capacity_reserve_units"] = kept
        if resource_plan.outcome.ok:
            break
    if resource_plan is not None:
        plans.append(resource_plan)

    if program.reference_dates():
        stable_config = replace(config, objective="stability")
        stable = plan(
            program,
            stable_config,
            scenario_id="C",
            label=f"C · Стабильность ({_FEWEST_CHANGES})",
            warm_start=base,
        )
        plans.append(_named_for_what_it_holds(stable))
        if base.outcome.ok and base.tasks:
            # Working days from the status date to the end of the last day of A, and what the share adds.
            opens = {task.id: int(task.opens_day) for task in program.tasks if task.id in _active(program)}
            finish = max(row.end_index + opens[row.task_id] for row in base.tasks if row.task_id in opens)
            cap = finish + int(finish * epsilon + 1e-9)
            caps = {task_id: cap - day for task_id, day in opens.items()}
            balanced = plan(
                program,
                stable_config,
                scenario_id="D",
                label=f"D · Баланс (срок ≤ A+{round(100 * epsilon)}%, {_FEWEST_CHANGES})",
                adjustments=Adjustments(extra_hi=caps),
                warm_start=base,
            )
            balanced.metadata["finish_cap_index"] = cap
            plans.append(_named_for_what_it_holds(balanced))

    prioritised = priority_plan(program, config, warm=base)
    if prioritised is not None:
        plans.append(prioritised)

    for index, (what_if, modified) in enumerate(changed, start=1):
        scenario_id, label = f"E{index}", f"E{index} · {what_if.label}"
        try:
            result = plan(modified, config, scenario_id=scenario_id, label=label, warm_start=base)
        except NothingToPlan as exc:
            # The change drops all the work that is left. The other variants stand.
            result = without_plan(modified, config, scenario_id=scenario_id, label=label, reason=str(exc))
        result.metadata["what_if"] = {
            "add_capacity": what_if.add_capacity,
            "move_deadline": {k: v.isoformat() for k, v in what_if.move_deadline.items()},
            "drop_projects": what_if.drop_projects,
            "delay_task_wd": what_if.delay_task_wd,
        }
        plans.append(result)
    return ScenarioSet(plans=plans, duplicates=_dedupe(plans))


_FEWEST_CHANGES = "мин. отклонений"
_LEAST_DELAY = "мин. опозданий; раньше утверждённого — можно"


def _named_for_what_it_holds(result: PlanResult) -> PlanResult:
    """A stable plan that could not hold the approved starts promises only the least delay."""
    if "starts_held" in result.metadata:
        result.label = result.label.replace(_FEWEST_CHANGES, _LEAST_DELAY)
    return result


def priority_plan(
    program: OKRProgram, config: SolveConfig, *, warm: PlanResult | None = None
) -> PlanResult | None:
    """Scenario P: higher-priority OKRs never lose time to lower-priority ones.

    Level by level (highest ``Project.priority`` first) the kernel optimises
    only the OKRs planned so far - lower levels are scheduled, but their soft
    due dates are ignored. What those OKRs reached then becomes an upper bound
    (``_reached``), and the next level is added. Each step starts from the
    previous plan, which already meets every bound, so the bounds never make
    the next step infeasible. ``None`` when the program has a single priority
    level.
    """
    levels = sorted({p.priority for p in program.projects if _project_active(program, p.id)}, reverse=True)
    if len(levels) < 2:
        return None
    caps: dict[str, int] = {}
    steps: list[dict[str, object]] = []
    previous = warm if warm is not None and warm.outcome.ok else None
    result: PlanResult | None = None
    unproven = ""
    for level in levels:
        ignored = frozenset(p.id for p in program.projects if p.priority < level)
        result = plan(
            program,
            config,
            scenario_id="P",
            label="P · Приоритет ОКР",
            adjustments=Adjustments(extra_hi=dict(caps), ignore_due_projects=ignored),
            warm_start=previous,
            unproven=unproven,
        )
        steps.append(
            {
                "priority": level,
                "claim": result.outcome.claim.value,
                "ok": result.outcome.ok,
                "bounds": len(caps),
            }
        )
        if not result.outcome.ok:
            break
        if result.outcome.claim is not Claim.OPTIMAL:
            unproven = (
                f"the dates of the OKRs of priority {level}, held as upper bounds here, "
                "are not proven the best they can get"
            )
        caps = _reached(program, result, {p.id for p in program.projects if p.priority >= level})
        previous = result
    assert result is not None
    result.metadata["priority_levels"] = steps
    result.metadata["priority_bounds"] = len(caps)
    return result


def _reached(program: OKRProgram, result: PlanResult, projects: set[str]) -> dict[str, int]:
    """The end boundaries that carry the results of these OKRs in ``result``.

    A milestone and a task with a date of its own keep the end they have; every work an OKR
    can end with keeps to the finish of its OKR, whichever of them is the last.
    """
    ends = {row.task_id: row.end_index for row in result.tasks if row.status is not TaskStatus.DONE}
    # A milestone on the morning of its day: an OKR that ends with it lasts to the end of that day.
    opens = {task.id: task.opens_day for task in program.tasks}
    out = {
        task.id: ends[task.id]
        for task in program.tasks
        if task.id in ends
        and task.project_id in projects
        and (task.duration_wd == 0 or task.due_date is not None or task.hard_finish is not None)
    }
    for okr in okr_finishes(program):
        last = [ends[task_id] + opens[task_id] for task_id in okr.tasks if task_id in ends]
        if okr.project_id in projects and last:
            for task_id in okr.tasks:
                if task_id in ends:
                    out.setdefault(task_id, max(last) - opens[task_id])
    return out


def _project_active(program: OKRProgram, project_id: str) -> bool:
    return any(t.project_id == project_id and t.status is not TaskStatus.DONE for t in program.tasks)


def _active(program: OKRProgram) -> set[str]:
    return {t.id for t in program.tasks if t.status is not TaskStatus.DONE}


def _dedupe(plans: list[PlanResult]) -> dict[str, str]:
    seen: dict[tuple[tuple[str, int], ...], str] = {}
    duplicates: dict[str, str] = {}
    for result in plans:
        if not result.outcome.ok:
            continue
        key = tuple(sorted((row.task_id, row.start_index) for row in result.tasks))
        if key in seen:
            duplicates[result.scenario_id] = seen[key]
            result.metadata["duplicate_of"] = seen[key]
        else:
            seen[key] = result.scenario_id
    return duplicates


def compare(program: OKRProgram, plans: list[PlanResult]) -> list[dict[str, object]]:
    """One KPI row per scenario (input of the comparison table and the UI).

    A row carries figures only when the plan passes the publish gate on the
    program it was solved on, so a rewritten KPI is not shown as a result.
    """
    rows: list[dict[str, object]] = []
    for result in plans:
        kpi = result.kpi
        try:
            what_if = what_if_of(result)
            verified = attestation_error(program_for_plan(program, result), result) is None
        except ValueError:
            what_if, verified = None, False
        row: dict[str, object] = {
            "scenario": result.scenario_id,
            "label": result.label,
            "ok": verified,
            "claim": result.outcome.claim.value,
            "proofs": result.outcome.proofs if verified else 0,
            "says": verdict(result.outcome, program, published=verified, variant=on_terms_of_its_own(result)),
            "duplicate_of": result.metadata.get("duplicate_of"),
        }
        if what_if is not None or result.metadata.get("what_if") is not None:
            # The change is shown with the figures: they hold only under it.
            row["what_if"] = describe_what_if(program, what_if) if what_if else ["изменение не читается"]
        if kpi is not None and verified:
            peak = max((r.peak_pct for r in kpi.resources), default=0.0)
            row.update(
                {
                    "gap": result.outcome.gap,
                    "program_finish": kpi.program_finish.isoformat() if kpi.program_finish else None,
                    "late_milestones": kpi.late_count,
                    "tardiness_wd": kpi.tardiness_wd,
                    "moved_tasks": kpi.moved_count,
                    "shift_sum_wd": kpi.shift_sum_wd,
                    "shift_max_wd": kpi.shift_max_wd,
                    "peak_load_pct": peak,
                    "pool_peak_pct": kpi.pool_peak_pct,
                    "pool_limit_days": kpi.pool_limit_days,
                    "project_finish": {k: v.isoformat() for k, v in kpi.project_finish.items()},
                }
            )
        rows.append(row)
    return rows
