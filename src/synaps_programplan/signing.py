"""Plan signatures: the planner's desk vouches for the plan files it writes.

The hashes stored in a plan can be recomputed by anyone who edits the file, so
the publish gate rebuilds what it can from the program: dates, rows, findings,
KPI and reasons. Some content cannot be rebuilt without solving again: the
levers a scenario was solved under (they set float and criticality), a verdict
relabelled together with its settings, counterfactual sentences, labels and
metadata.

With ``SYNAPS_PROGRAMPLAN_PLAN_KEY`` set, a plan made in this process is signed
(HMAC-SHA256 over the whole plan) where it leaves the process: written to a
file, returned over HTTP, or passed back from the isolated solver process. A
plan that comes in from outside must carry a valid signature, or the gate
refuses it. Without the key nothing changes. Whoever holds the key can sign any
file, so it stays with the planner's desk and never goes into a plan or a log.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os

from synaps_programplan.result import PlanResult

PLAN_KEY_VARIABLE = "SYNAPS_PROGRAMPLAN_PLAN_KEY"
SIGNATURE = "signature"


def plan_key() -> bytes | None:
    """The signing key from ``SYNAPS_PROGRAMPLAN_PLAN_KEY``, or None when plans are not signed."""
    value = os.environ.get(PLAN_KEY_VARIABLE, "").strip()
    return value.encode("utf-8") if value else None


def made_here(plan: PlanResult) -> PlanResult:
    """Mark ``plan`` as made by this process, or as checked by the gate; return it."""
    plan._made_here = True
    return plan


def _signed_bytes(plan: PlanResult) -> bytes:
    body = plan.model_dump(mode="json")
    body["evidence"] = {key: value for key, value in body["evidence"].items() if key != SIGNATURE}
    return json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _signature(plan: PlanResult, key: bytes) -> str:
    return hmac.new(key, _signed_bytes(plan), hashlib.sha256).hexdigest()


def seal(plan: PlanResult) -> PlanResult:
    """Sign a plan made here before it leaves the process; a plan read from outside keeps its signature.

    A plan read from a file is never signed here: signing it would vouch for an
    edit. A command that changes such a plan checks it with the gate first and
    marks it with ``made_here``.
    """
    key = plan_key()
    if key is not None and plan._made_here:
        plan.evidence[SIGNATURE] = _signature(plan, key)
    return plan


def sealed_json(plan: PlanResult, *, indent: int | None = None) -> str:
    """The plan as JSON for leaving the process, signed when a key is set."""
    return seal(plan).model_dump_json(indent=indent)


def signature_error(plan: PlanResult) -> str | None:
    """None when plans are not signed here, the plan was made here, or its signature holds."""
    key = plan_key()
    if key is None or plan._made_here:
        return None
    stored = plan.evidence.get(SIGNATURE)
    if not isinstance(stored, str):
        return f"plan is not signed, and plans are signed here ({PLAN_KEY_VARIABLE} is set)"
    if not hmac.compare_digest(stored, _signature(plan, key)):
        return "plan signature does not match: the plan was changed after signing, or signed with another key"
    return None
