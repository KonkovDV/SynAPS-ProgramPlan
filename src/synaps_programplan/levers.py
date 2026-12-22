"""Levers: what a plan was solved under besides its program.

A scenario keeps a capacity reserve or caps the finish, a replan holds what a
person has moved, the stability objective holds approved dates. None of that is
in the program, so it is stored with the plan (``evidence.config.adjustments``)
and everything that reads the plan later - the reasons, the risk draws, the
independent proof - reads the same levers. This module knows neither the
compiler nor a solver.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from synaps_programplan.result import PlanResult


@dataclass
class Adjustments:
    """Scenario and what-if levers, in working-day indices of the program axis."""

    extra_lo: dict[str, int] = field(default_factory=dict)  # start no earlier than
    extra_hi: dict[str, int] = field(default_factory=dict)  # end no later than
    # Start no later than: with ``extra_lo`` it holds a task a person has moved, whatever execution
    # mode is chosen (an end bound alone lets a shorter mode start later).
    last_start: dict[str, int] = field(default_factory=dict)
    # Starts the tasks are asked to hold: no earlier than this. A wish, not a requirement: when it
    # leaves no plan, ``planner.plan`` makes one without it.
    hold: dict[str, int] = field(default_factory=dict)
    # Share of the nominal capacity that work going on at once may take of these resources; the rest
    # is the reserve. It bans no task on its own and moves nothing fixed: ``compiler._spared``.
    capacity_scale: dict[str, float] = field(default_factory=dict)
    # Lateness of these tasks counts from this end boundary, not from a planned date.
    due_override: dict[str, int] | None = None
    # Planned dates of these OKRs weigh nothing (their directive dates still hold).
    ignore_due_projects: frozenset[str] = frozenset()


def on_terms_of_its_own(result: PlanResult) -> bool:
    """Whether the verdict is about the plans of a variant and not about all plans of the program."""
    levers = adjustments_of(result)
    limits = (levers.extra_lo, levers.extra_hi, levers.last_start, levers.hold, levers.capacity_scale)
    return any(limits) or "what_if" in result.metadata


def reserved_units(capacity: int, scale: float) -> int:
    """Units of a resource a plan may book when it keeps the rest as a reserve; never none at all."""
    return capacity if scale == 1.0 else max(1, int(capacity * scale))


def adjustments_of(result: PlanResult) -> Adjustments:
    """The levers stored with the plan. Empty when it was solved on the bare program."""
    config = result.evidence.get("config")
    raw = config.get("adjustments") if isinstance(config, dict) else None
    if not isinstance(raw, dict):
        return Adjustments()
    due = raw.get("due_override")
    return Adjustments(
        extra_lo={str(key): int(value) for key, value in dict(raw.get("extra_lo") or {}).items()},
        extra_hi={str(key): int(value) for key, value in dict(raw.get("extra_hi") or {}).items()},
        last_start={str(key): int(value) for key, value in dict(raw.get("last_start") or {}).items()},
        hold={str(key): int(value) for key, value in dict(raw.get("hold") or {}).items()},
        capacity_scale={
            str(key): float(value) for key, value in dict(raw.get("capacity_scale") or {}).items()
        },
        due_override={str(key): int(value) for key, value in due.items()} if isinstance(due, dict) else None,
        ignore_due_projects=frozenset(str(item) for item in (raw.get("ignore_due_projects") or [])),
    )
