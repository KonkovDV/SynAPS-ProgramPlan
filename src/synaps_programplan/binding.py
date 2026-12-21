"""Exact skill -> person binding for fixed task intervals.

The kernel schedules skill demands against a pooled capacity. Pool feasibility
does not imply that concrete people can be named (a vacation belongs to one
person, partial FTE fragments), so binding is solved exactly as an assignment
problem with soft overload: every skill demand gets exactly one qualified
person, per-person daily capacity holds, total overload is minimised. Zero
overload means the binding is exact; otherwise the planner re-solves the
schedule with the named people. When CP-SAT returns no assignment within its
limit (a large programme spends it in presolve), a greedy assignment takes its
place, so the planner always gets a person for every demand to re-solve with.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from ortools.sat.python import cp_model

from synaps_programplan.compiler import Compiled, changeover_leads
from synaps_programplan.model import OKRProgram


@dataclass
class Binding:
    """``bound``: clash-free part; ``full``: every choice, including clashing ones."""

    bound: dict[str, dict[str, str]]
    overload_units: int
    unbound: list[tuple[str, str]]
    status: str
    full: dict[str, dict[str, str]] = field(default_factory=dict)

    @property
    def exact(self) -> bool:
        return self.overload_units == 0 and not self.unbound


def bind_exact(
    program: OKRProgram,
    compiled: Compiled,
    positions: dict[str, tuple[int, int]],
    *,
    time_limit_s: float = 10.0,
    seed: int = 42,
) -> Binding:
    horizon = len(compiled.axis)
    tasks = {task.id: task for task in program.tasks}
    free = {rid: list(days) for rid, days in compiled.availability.items()}
    capacity = {r.id: r.capacity_units for r in program.resources}
    # A task with execution modes demands what its chosen mode demands.
    demands = {
        task_id: tasks[task_id].demands_for(compiled.selected_mode.get(task_id)) for task_id in positions
    }
    # A job on a changeover stand holds its resources over the changeover before it too.
    leads = changeover_leads(compiled, positions)
    for task_id, (start, end) in positions.items():
        for demand in demands[task_id]:
            if demand.resource_id is not None:
                for day in range(max(0, start - leads.get(task_id, 0)), min(horizon, end)):
                    free[demand.resource_id][day] -= demand.units

    items: list[tuple[str, str, int, int, int]] = []
    unbound: list[tuple[str, str]] = []
    for task_id, (start, end) in sorted(positions.items()):
        if end <= start:
            continue
        start -= leads.get(task_id, 0)
        # One person per skill and task (``TaskPlan.bound``): two demands for the same
        # skill are one item, as the checker books both on the person it names.
        needed: dict[str, int] = defaultdict(int)
        for demand in demands[task_id]:
            if demand.skill_id is not None:
                needed[demand.skill_id] += demand.units
        for skill_id, units in needed.items():
            members = [m for m in compiled.skill_members.get(skill_id, []) if capacity[m] >= units]
            if not members:
                unbound.append((task_id, skill_id))
                continue
            items.append((task_id, skill_id, units, max(0, start), min(horizon, end)))
    if not items:
        return Binding(bound={}, overload_units=0, unbound=unbound, status="EMPTY")

    candidates = [
        [m for m in compiled.skill_members[skill_id] if capacity[m] >= units]
        for _, skill_id, units, _, _ in items
    ]
    model = cp_model.CpModel()
    choice: dict[tuple[int, str], cp_model.IntVar] = {}
    by_person: dict[str, list[int]] = defaultdict(list)
    for index, members in enumerate(candidates):
        literals = []
        for member in members:
            var = model.new_bool_var(f"x{index}_{member}")
            choice[(index, member)] = var
            literals.append(var)
            by_person[member].append(index)
        model.add_exactly_one(literals)

    overload_terms: list[cp_model.IntVar] = []
    for person, indexes in by_person.items():
        points: set[int] = set()
        for index in indexes:
            start, end = items[index][3], items[index][4]
            points.add(start)
            points.update(day for day in range(start + 1, end) if free[person][day] != free[person][day - 1])
        for day in sorted(points):
            active = [i for i in indexes if items[i][3] <= day < items[i][4]]
            if not active:
                continue
            limit = max(0, free[person][day])
            demand_sum = sum(items[i][2] * choice[(i, person)] for i in active)
            if sum(items[i][2] for i in active) <= limit:
                continue
            slack = model.new_int_var(0, sum(items[i][2] for i in active), f"o_{person}_{day}")
            model.add(demand_sum <= limit + slack)
            overload_terms.append(slack)
    model.minimize(sum(overload_terms))

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit_s
    solver.parameters.random_seed = seed
    solver.parameters.num_workers = 1
    code = solver.solve(model)
    if code in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        chosen = {index: person for (index, person), var in choice.items() if solver.value(var)}
        overload = int(sum(solver.value(term) for term in overload_terms))
        status = solver.status_name(code)
    else:
        # No assignment within the limit: an empty binding would leave every demand
        # unnamed, so the planner gets the greedy one to re-solve with instead.
        chosen = _greedy_choice(items, candidates, free)
        overload = _overload_units(items, chosen, free)
        status = f"{solver.status_name(code)}+GREEDY"
    clashing = _clashing_items(items, chosen, free) if overload else set()
    bound: dict[str, dict[str, str]] = defaultdict(dict)
    full: dict[str, dict[str, str]] = defaultdict(dict)
    for index, person in chosen.items():
        full[items[index][0]][items[index][1]] = person
        if index in clashing:
            unbound.append((items[index][0], items[index][1]))
        else:
            bound[items[index][0]][items[index][1]] = person
    return Binding(
        bound=dict(bound),
        overload_units=overload,
        unbound=unbound,
        status=status,
        full=dict(full),
    )


def _greedy_choice(
    items: list[tuple[str, str, int, int, int]],
    candidates: list[list[str]],
    free: dict[str, list[int]],
) -> dict[int, str]:
    """Earliest demand first, each to the qualified person it overloads least, then the least busy."""
    load: dict[str, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    chosen: dict[int, str] = {}
    for index in sorted(range(len(items)), key=lambda i: (items[i][3], items[i][3] - items[i][4], i)):
        _, _, units, start, end = items[index]
        best: tuple[tuple[int, int], str] | None = None
        for member in candidates[index]:
            days = load[member]
            excess = sum(
                min(units, max(0, days[day] + units - max(0, free[member][day]))) for day in range(start, end)
            )
            key = (excess, sum(days[day] for day in range(start, end)))
            if best is None or key < best[0]:
                best = (key, member)
        assert best is not None  # every item has a qualified member
        for day in range(start, end):
            load[best[1]][day] += units
        chosen[index] = best[1]
    return chosen


def _overload_units(
    items: list[tuple[str, str, int, int, int]], chosen: dict[int, str], free: dict[str, list[int]]
) -> int:
    """Units above each person's free capacity, summed over person-days."""
    load: dict[str, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    for index, person in chosen.items():
        _, _, units, start, end = items[index]
        for day in range(start, end):
            load[person][day] += units
    return sum(
        max(0, used - max(0, free[person][day]))
        for person, days in load.items()
        for day, used in days.items()
    )


def _clashing_items(
    items: list[tuple[str, str, int, int, int]], chosen: dict[int, str], free: dict[str, list[int]]
) -> set[int]:
    """Items active on an overloaded person-day; dropping them leaves a clean partial binding."""
    load: dict[str, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    for index, person in chosen.items():
        _, _, units, start, end = items[index]
        for day in range(start, end):
            load[person][day] += units
    out: set[int] = set()
    for index, person in chosen.items():
        _, _, _, start, end = items[index]
        if any(load[person][day] > max(0, free[person][day]) for day in range(start, end)):
            out.add(index)
    return out
