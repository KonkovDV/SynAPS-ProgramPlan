"""Alternative plans with their impact (requirement F4).

Until the kernel returns solution sets, alternatives are produced by an outer
loop over scenario profiles (each one a different SynAPS solve):

A "Сроки"        - minimise completion of every OKR and milestone lateness.
B "Ресурсы"      - same, but shared people/stands keep a capacity reserve.
C "Стабильность" - minimum total delay against the approved plan, nothing
                   earlier than approved (fallback: smallest uniform shift limit).
D "Баланс"       - program finish within (1+eps) of A, then minimum delay.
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

from synaps_programplan.compiler import compile_program, reference_index
from synaps_programplan.model import OKRProgram, TaskStatus, okr_ends
from synaps_programplan.planner import (
    Adjustments,
    NothingToPlan,
    SolveConfig,
    _stability_targets,
    plan,
    without_plan,
)
from synaps_programplan.publish import attestation_error
from synaps_programplan.result import Claim, PlanResult

SHIFT_LADDER = (0, 2, 5, 10, 20, 40, 80, 160)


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
    users: dict[str, set[str]] = defaultdict(set)
    holders: dict[str, list[str]] = defaultdict(list)
    for resource in program.resources:
        for skill in set(resource.skills):
            holders[skill].append(resource.id)
    for task in program.tasks:
        for demand in task.all_demands():
            if demand.resource_id is not None:
                users[demand.resource_id].add(task.project_id)
            elif demand.skill_id is not None:
                for rid in holders.get(demand.skill_id, []):
                    users[rid].add(task.project_id)
    return sorted(rid for rid, projects in users.items() if len(projects) > 1)


def _windows_for_shift(program: OKRProgram, delta: int, cap: int | None) -> Adjustments:
    compiled = compile_program(program)
    refs = reference_index(compiled, program)
    adjustments = Adjustments()
    for task_id, window in compiled.windows.items():
        if cap is not None:
            adjustments.extra_hi[task_id] = cap
        if task_id not in refs or window.fixed:
            continue
        ref = refs[task_id]
        adjustments.extra_lo[task_id] = ref - delta
        hi = ref + delta + window.duration
        adjustments.extra_hi[task_id] = min(hi, cap) if cap is not None else hi
    return adjustments


def _smallest_shift(
    program: OKRProgram,
    config: SolveConfig,
    *,
    scenario_id: str,
    label: str,
    cap: int | None,
    warm: PlanResult | None,
) -> PlanResult | None:
    probe = SolveConfig(**{**config.__dict__, "time_limit_s": max(3, config.time_limit_s // 2)})
    for delta in SHIFT_LADDER:
        result = plan(
            program,
            probe,
            scenario_id=scenario_id,
            label=label,
            adjustments=_windows_for_shift(program, delta, cap),
            warm_start=warm,
        )
        if result.outcome.ok:
            result.metadata["shift_limit_wd"] = delta
            return result
    return None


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
    resources = {resource.id: resource.name for resource in program.resources}
    tasks = {task.id: task.name for task in program.tasks}
    projects = {project.id: project.code or project.name for project in program.projects}
    out = []
    for resource_id, units in sorted(what_if.add_capacity.items()):
        out.append(f"{units:+d} ед. ресурса «{resources.get(resource_id, resource_id)}»")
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
    capacity = {resource.id: resource.capacity_units for resource in program.resources}
    resource_plan: PlanResult | None = None
    for scale in (reserve, (1 + reserve) / 2):
        # The compiler keeps max(1, floor(capacity x scale)) units: a resource of two units or more
        # loses at least the share asked for, a resource of one unit keeps its unit.
        withheld = {rid: capacity[rid] - max(1, int(capacity[rid] * scale)) for rid in shared}
        resource_plan = plan(
            program,
            config,
            scenario_id="B",
            label=f"B · Ресурсы (резерв от {round(100 * (1 - scale))}% на общих ресурсах от 2 ед.)",
            adjustments=Adjustments(capacity_scale=dict.fromkeys(shared, scale)),
            warm_start=base,
        )
        resource_plan.metadata["capacity_reserve"] = round(1 - scale, 3)
        resource_plan.metadata["capacity_reserve_units"] = withheld
        resource_plan.metadata["capacity_reserve_share"] = round(
            sum(withheld.values()) / max(1, sum(capacity[rid] for rid in shared)), 3
        )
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
            label="C · Стабильность (мин. отклонений)",
            warm_start=base,
        )
        if not stable.outcome.ok:
            fallback = _smallest_shift(
                program, config, scenario_id="C", label="C · Стабильность", cap=None, warm=base
            )
            if fallback is not None:
                fallback.label = f"C · Стабильность (сдвиг ≤ {fallback.metadata['shift_limit_wd']} раб. дн.)"
                stable = fallback
        plans.append(stable)
        if base.outcome.ok and base.tasks:
            finish = max(row.end_index for row in base.tasks if row.task_id in _active(program))
            cap = int(finish * (1 + epsilon)) + 1
            caps = dict.fromkeys(_active(program), cap)
            balanced = plan(
                program,
                stable_config,
                scenario_id="D",
                label=f"D · Баланс (срок ≤ A+{round(100 * epsilon)}%, мин. отклонений)",
                adjustments=Adjustments(extra_hi=caps),
                warm_start=base,
            )
            if not balanced.outcome.ok:
                # The stability objective also keeps every task no earlier than its approved start.
                # With the finish cap that has no plan when approved dates run past A + eps, though
                # A itself meets the cap: D then minimises the delay against the approved finishes only.
                first = balanced.outcome.claim.value
                balanced = plan(
                    program,
                    stable_config,
                    scenario_id="D",
                    label=(
                        f"D · Баланс (срок ≤ A+{round(100 * epsilon)}%, мин. опозданий; "
                        "раньше утверждённого — можно)"
                    ),
                    adjustments=Adjustments(extra_hi=caps, due_override=_stability_targets(program, {})),
                    warm_start=base,
                )
                balanced.metadata["balance_fallback"] = {"approved_starts_held": False, "first_claim": first}
            balanced.metadata["finish_cap_index"] = cap
            plans.append(balanced)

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


def priority_plan(
    program: OKRProgram, config: SolveConfig, *, warm: PlanResult | None = None
) -> PlanResult | None:
    """Scenario P: higher-priority OKRs never lose time to lower-priority ones.

    Level by level (highest ``Project.priority`` first) the kernel optimises
    only the OKRs planned so far - lower levels are scheduled, but their soft
    due dates are ignored. The milestones and the last work of those OKRs
    then get the dates they reached as upper bounds, and the next level is
    added. Each step starts from the previous plan, which already meets every
    bound, so the bounds never make the next step infeasible. ``None`` when the
    program has a single priority level.
    """
    levels = sorted({p.priority for p in program.projects if _project_active(program, p.id)}, reverse=True)
    if len(levels) < 2:
        return None
    targets = _targets(program)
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
        planned = {p.id for p in program.projects if p.priority >= level}
        for row in result.tasks:
            if row.task_id in targets and row.project_id in planned:
                caps[row.task_id] = min(caps.get(row.task_id, row.end_index), row.end_index)
        previous = result
    assert result is not None
    result.metadata["priority_levels"] = steps
    result.metadata["priority_bounds"] = len(caps)
    return result


def _targets(program: OKRProgram) -> set[str]:
    """Tasks whose dates carry an OKR's result: milestones, dated tasks, the work it ends with."""
    ends = okr_ends(program)
    return {
        t.id
        for t in program.tasks
        if t.status is not TaskStatus.DONE
        and (
            t.duration_wd == 0
            or t.due_date is not None
            or t.deadline is not None
            or t.latest_finish is not None
            or t.id in ends
        )
    }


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
