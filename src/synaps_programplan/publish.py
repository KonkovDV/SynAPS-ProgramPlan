"""The single gate before dates leave the process.

A plan is publishable only when the solver marked it accepted, it was made under
the rules of this version (``versions.PLAN_RULES``), the stored program hash is
this program, the stored plan hash still matches the
dates and the verdict, the verdict agrees with the solver settings stored
beside it, the independent checker finds no hard violation in those dates,
every stored row is the row the planner writes for those dates, modes and
named people (indices, shifts, float, critical flags), the stored findings
and KPI figures (program finish, tardiness, resource peaks) are the ones
those rows produce, and every stored explanation is what a fresh reading of
the same plan says. The KPI and the explanations are not part of the plan
hash, so they are recomputed here. Both hashes can be recomputed by anyone
who edits the file, so the dates are checked here as well. Without a key,
some edits are beyond this gate: a verdict relabelled consistently (a
heuristic plan filed as OPTIMAL, settings and hashes rewritten to match),
scenario levers rewritten with the float and criticality they set, labels,
metadata and counterfactual sentences. Refuting them needs a new solve. With
``SYNAPS_PROGRAMPLAN_PLAN_KEY`` set, a plan from outside this process must
carry the desk's signature over the whole file (``signing.py``), which stops
all of them. Checkers, reports, export and HTTP all call this instead of
trusting ``outcome.ok`` alone.
"""

from __future__ import annotations

from typing import Any

from synaps_programplan.checker import check_plan
from synaps_programplan.evidence import fingerprint
from synaps_programplan.kpi import compute_kpi
from synaps_programplan.model import OKRProgram
from synaps_programplan.planner import plan_hash, plan_violations, rebuild_rows
from synaps_programplan.result import Claim, PlanResult, Severity, TaskPlan, Violation
from synaps_programplan.signing import signature_error
from synaps_programplan.versions import PLAN_RULES

# Solver settings -> the solver configuration the planner runs for them.
_SOLVER_CONFIG = {"cpsat": "CPSAT-30", "greedy": "GREED"}
# Accepted claim -> the kernel statuses the planner gives it for. FEASIBLE also follows an
# optimal status (the best plan for people named beforehand, or for raised windows), and OPTIMAL
# a feasible one: the left shift can bring the solver's plan down to the bound it proved.
_CLAIM_STATUS = {
    Claim.OPTIMAL: ("cpsat", {"feasible", "optimal"}),
    Claim.FEASIBLE: ("cpsat", {"feasible", "optimal"}),
    Claim.HEURISTIC_FEASIBLE: ("greedy", {"feasible", "optimal"}),
}


def attestation_error(program: OKRProgram, plan: PlanResult) -> str | None:
    """None when the plan may be shown. Otherwise a stable reason string."""
    if not plan.outcome.ok:
        claim = plan.outcome.claim.value
        return f"plan is not accepted (outcome.ok = false, claim {claim})"
    unsigned = signature_error(plan)
    if unsigned is not None:
        return unsigned
    rules = plan.evidence.get("rules")
    if rules != PLAN_RULES:
        made = f"rules {rules}" if rules is not None else "an earlier version"
        return (
            f"plan was made under {made}, this version judges by rules {PLAN_RULES}: solve the program again"
        )
    stamped_input = plan.evidence.get("input_hash")
    if stamped_input != fingerprint(program):
        return "plan evidence.input_hash does not match the program"
    stamped_plan = plan.evidence.get("plan_hash")
    if stamped_plan != plan_hash(plan):
        return "plan evidence.plan_hash does not match the plan"
    verdict = _verdict_error(plan)
    if verdict is not None:
        return verdict
    try:
        checked = check_plan(program, plan.tasks)
    except (KeyError, ValueError):
        return "plan dates cannot be checked against the program"
    hard = [v for v in checked if v.severity is Severity.HARD]
    if hard:
        shown = "; ".join(f"{v.code} {v.message}" for v in hard[:3])
        more = f"; and {len(hard) - 3} more" if len(hard) > 3 else ""
        return f"plan fails the independent check ({len(hard)} hard): {shown}{more}"
    return _rows_error(program, plan, checked) or _explanation_error(program, plan)


def _verdict_error(plan: PlanResult) -> str | None:
    """The verdict must be one the planner gives for the solver settings stored with it.

    Cheap consistency only: it refuses a claim the stored settings cannot
    produce, not a claim and settings rewritten together.
    """
    outcome = plan.outcome
    config = plan.evidence.get("config")
    if plan.evidence.get("config_hash") != fingerprint(config):
        return "plan evidence.config_hash does not match the stored solver settings"
    solve = config.get("solve") if isinstance(config, dict) else None
    solver = solve.get("solver") if isinstance(solve, dict) else None
    if outcome.solver_config != _SOLVER_CONFIG.get(str(solver)):
        return f"plan verdict names solver {outcome.solver_config}, the stored settings name {solver}"
    expected = _CLAIM_STATUS.get(outcome.claim)
    if expected is None or expected[0] != solver or outcome.solver_status not in expected[1]:
        return (
            f"plan verdict {outcome.claim.value} does not follow from solver {solver} "
            f"with status {outcome.solver_status}"
        )
    if (outcome.claim is Claim.OPTIMAL) != (outcome.gap == 0.0):
        return f"plan verdict {outcome.claim.value} contradicts its gap to the proven bound ({outcome.gap})"
    if (outcome.claim is Claim.OPTIMAL) != (outcome.proofs > 0):
        return f"plan verdict {outcome.claim.value} contradicts its number of proofs ({outcome.proofs})"
    if not outcome.kernel_verified or outcome.domain_hard_violations != 0:
        return "plan verdict is accepted without the kernel check or with hard violations"
    return None


def _rows_error(program: OKRProgram, plan: PlanResult, checked: list[Violation]) -> str | None:
    """Rows, findings and KPI are what the planner writes for the stored dates, modes and people."""
    try:
        rows, compiled = rebuild_rows(program, plan)
    except (KeyError, ValueError, TypeError):
        return "plan rows cannot be rebuilt from the program"
    difference = _first_difference(plan.tasks, rows)
    if difference is not None:
        return f"plan rows do not match the program and the dates: {difference}"
    # The rows are equal, so the checker's findings on the stored rows are its findings on these.
    expected = plan_violations(program, compiled, rows, checked)
    if _dumped(plan.violations) != _dumped(expected):
        return "plan violations do not match the plan dates"
    kpi = compute_kpi(program, compiled, rows) if rows else None
    stored_kpi = plan.kpi.model_dump(mode="json") if plan.kpi is not None else None
    if stored_kpi != (kpi.model_dump(mode="json") if kpi is not None else None):
        return "plan kpi does not match the plan dates"
    return None


def _first_difference(stored: list[TaskPlan], rebuilt: list[TaskPlan]) -> str | None:
    if len(stored) != len(rebuilt):
        return f"{len(stored)} rows for {len(rebuilt)} tasks"
    for have, want in zip(stored, rebuilt, strict=True):
        for name in TaskPlan.model_fields:
            if getattr(have, name) != getattr(want, name):
                return f"task {want.task_id}, field {name}"
    return None


def _dumped(violations: list[Violation]) -> list[dict[str, Any]]:
    return [violation.model_dump(mode="json") for violation in violations]


def require_attestation(program: OKRProgram, plan: PlanResult) -> None:
    error = attestation_error(program, plan)
    if error:
        raise ValueError(error)


def _explanation_error(program: OKRProgram, plan: PlanResult) -> str | None:
    """A stored reason that a fresh reading does not repeat is an edit, not a result.

    The report shows the reasons next to the dates and the language model reads
    them as facts, so a rewritten reason must stop the plan like a rewritten date.
    """
    if not plan.explanations:
        return None
    from synaps_programplan.explanations import explanation_gaps

    try:
        gaps = explanation_gaps(program, plan)
    except (KeyError, ValueError):
        return "plan explanations cannot be checked against the program"
    if not gaps:
        return None
    more = f"; and {len(gaps) - 3} more" if len(gaps) > 3 else ""
    return f"plan explanations do not match the plan ({len(gaps)}): {'; '.join(gaps[:3])}{more}"
