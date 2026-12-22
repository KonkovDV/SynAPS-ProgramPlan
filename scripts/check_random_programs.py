"""Random programs on which everything that judges one plan must agree (docs/formal-model.md).

    python scripts/check_random_programs.py            # rewrites benchmarks/random_programs.json

A plan passes through parts written apart from each other: the kernel and the second model that
solve it, the checks that judge it, the reasons, the risk run, the export to MS Project. This
script gives them the same random programs and records where they differ. For each program:

- the verdict is OPTIMAL or INFEASIBLE, proven, and no proof is refuted by a plan;
- an accepted plan passes the publish gate, and its objective is the one written out here;
- **no solver is trusted alone**: on small programs ``EveryPlan`` goes through all the dates, modes
  and people, with the independent check as the only judge, and must find nothing better than an
  OPTIMAL plan and nothing at all in an INFEASIBLE program;
- a reason holds: the task it explains cannot start a day earlier, or it can, and the reason says
  that the choice was free;
- every variant of the plan (reserve, stability, balance, priority) is the best one under its own
  conditions, and the OKRs of the highest priority are as little late as they can be;
- with no spread the risk run gives the plan back, or says that it does not;
- the plan written for MS Project and read by the import has the same dates.

The seeds are fixed, so the record is the same on every machine.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from datetime import date
from itertools import product
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.random_programs import random_program  # noqa: E402

from synaps_programplan.calendar import DayCounter, WorkCalendar  # noqa: E402
from synaps_programplan.checker import check_plan  # noqa: E402
from synaps_programplan.edits import apply_moves  # noqa: E402
from synaps_programplan.explanations import explain  # noqa: E402
from synaps_programplan.io.imported import ImportReport  # noqa: E402
from synaps_programplan.io.mspdi import read_mspdi  # noqa: E402
from synaps_programplan.io.plan_mspdi import write_plan_mspdi  # noqa: E402
from synaps_programplan.levers import Adjustments, adjustments_of  # noqa: E402
from synaps_programplan.merge import merge_projects  # noqa: E402
from synaps_programplan.model import (  # noqa: E402
    ExecutionMode,
    OKRProgram,
    Task,
    TaskStatus,
    okr_finishes,
    own_dates,
)
from synaps_programplan.montecarlo import simulate  # noqa: E402
from synaps_programplan.planner import NothingToPlan, Objective, SolveConfig, plan  # noqa: E402
from synaps_programplan.publish import attestation_error  # noqa: E402
from synaps_programplan.result import (  # noqa: E402
    REFUTED_PROOF,
    CauseKind,
    Claim,
    PlanResult,
    Severity,
    TaskPlan,
)
from synaps_programplan.scenarios import run_scenarios  # noqa: E402
from synaps_programplan.versions import SYNAPS_COMMIT  # noqa: E402

RECORD = ROOT / "benchmarks" / "random_programs.json"
# Programs of this horizon and number of tasks have few enough plans to go through all of them.
SMALL_HORIZON_DAYS = 21
MOST_STEPS = 150_000


@dataclass(frozen=True)
class Group:
    name: str
    first_seed: int
    seeds: int
    objective: Objective = "finish"
    force: dict[str, Any] = field(default_factory=dict)
    small: bool = False
    reserve: float | None = None  # the share of every person and stand that a plan may use
    variants: bool = False  # all the variants of the plan and not only the first one


GROUPS = (
    Group("все возможности вперемешку", 2_000_000, 300, "finish", {"tasks": 3}, small=True),
    Group("четыре работы", 2_010_000, 50, "finish", {"tasks": 4}, small=True),
    Group("вехи", 2_020_000, 150, "due", {"tasks": 4, "events": True}, small=True),
    Group("переналадка стенда", 2_030_000, 100, "finish", {"tasks": 4, "changeover": True}, small=True),
    Group("режимы", 2_040_000, 100, "finish", {"tasks": 4, "modes": True}, small=True),
    Group("утверждённые даты", 2_050_000, 300, "stability", {"tasks": 4, "refs": True}, small=True),
    Group("варианты плана", 2_060_000, 200, force={"tasks": 3, "refs": True}, small=True, variants=True),
    Group(
        "варианты с переналадкой, режимами и вехами",
        2_070_000,
        100,
        force={"tasks": 3, "refs": True, "changeover": True, "modes": True, "events": True},
        small=True,
        variants=True,
    ),
    Group("все возможности вперемешку", 2_100_000, 250),
    Group("вехи и режимы", 2_110_000, 150, "due", {"events": True, "modes": True}),
    Group("переналадка стенда", 2_120_000, 150, "finish", {"changeover": True}),
    Group("утверждённые даты и режимы", 2_130_000, 150, "stability", {"refs": True, "modes": True}),
    Group("резерв ресурсов", 2_140_000, 150, reserve=0.8),
)
# The record keeps the counts of the first seeds of every group apart: the test runs these again.
FIRST_SEEDS = 5


class EveryPlan:
    """Every plan of a small program, one by one, with the independent check as the only judge.

    Nothing here knows how plans are found. A part of a plan is dropped when the check already
    finds a hard violation in it, or when it is already no better than the plan in hand; what is
    left to decide (tasks without dates, skills without people) is not held against it.
    """

    _UNDECIDED = frozenset({"MISSING_TASK", "SKILL_UNBOUND"})

    def __init__(self, program: OKRProgram, objective: Objective, levers: Adjustments) -> None:
        self.program, self.objective, self.levers = program, objective, levers
        calendar = next(row for row in program.calendars if row.id == program.program.calendar_id)
        self.counter = DayCounter(WorkCalendar.from_model(calendar))
        self.base = self.counter.ordinal_on_or_after(program.program.planning_start)
        self.size = self._after(program.program.horizon_end)
        self.tasks = {task.id: task for task in program.tasks}
        # A changeover depends on the neighbours on the stand: a job put between two others can make
        # it shorter. So it is judged on complete plans only.
        self.without_changeovers = program.model_copy(update={"changeovers": []})
        self.history = [
            _row(task, task.actual_start, task.actual_finish)
            for task in program.tasks
            if task.actual_start is not None and task.actual_finish is not None
        ]
        self.steps = 0
        self._pairs: dict[tuple[str, int, str, int], bool] = {}
        self._dues = self._lateness_from()
        self._stand = {
            (row.resource_id, row.from_state_id, row.to_state_id): row.duration_wd
            for row in program.changeovers
        }
        self._limits: dict[tuple[str, str], list[int]] = {}
        if levers.capacity_scale:
            self._limits = self._reserve(levers.capacity_scale)

    def _after(self, day: date) -> int:
        return self.counter.boundary_after(day) - self.base

    # ---------- the objective, from its definition ----------

    def _lateness_from(self) -> list[tuple[tuple[str, ...], int]]:
        """Tasks and the boundary the last of them is late from."""
        approved = self.levers.due_override or {}
        opens = {task.id: int(task.opens_day) for task in self.program.tasks}
        light = self.levers.ignore_due_projects
        out = [((key,), max(0, end) + opens[key]) for key, end in approved.items()]
        out += [
            ((key,), self._after(day))
            for key, day in own_dates(self.program).items()
            if key not in approved and self.tasks[key].project_id not in light
        ]
        for okr in okr_finishes(self.program):
            ends = tuple(key for key in okr.tasks if key not in approved)
            if okr.project_id in light:
                continue
            if ends and okr.due is not None:
                out.append((ends, self._after(okr.due)))
            elif ends and self.objective == "finish":
                out.append((ends, 0))
        return out

    def value(self, rows: list[TaskPlan]) -> int:
        """Total lateness first, the finish of the program second. More tasks never lower it."""
        end = {row.task_id: self._after(row.finish) for row in rows if row.status is not TaskStatus.DONE}
        late = 0
        for tasks, due in self._dues:
            placed = [end[key] for key in tasks if key in end]
            late += max(0, max(placed) - due) if placed else 0
        finish = 0 if self.objective == "stability" else max(end.values(), default=0)
        return late * (self.size + 1) + finish

    # ---------- the reserve of variant B, from its definition (docs/methodology.md, section 7) ----------

    def _reserve(self, share: dict[str, float]) -> dict[tuple[str, str], list[int]]:
        """What work going on at once may take on each day of a resource by name and of a group."""
        skills = {demand.skill_id for task in self.tasks.values() for demand in task.all_demands()}
        groups = {("name", key): [key] for key in share}
        for skill in skills - {None}:
            groups["skill", str(skill)] = [row.id for row in self.program.resources if skill in row.skills]
        whole = {row.id: row.capacity_units for row in self.program.resources}
        days = [self.counter.date_of(self.base + index) for index in range(self.size)]
        largest: Counter[tuple[str, str]] = Counter()
        held: dict[tuple[str, str], Counter[int]] = {key: Counter() for key in groups}
        for task in self.tasks.values():
            places = self._places(task) if task.status is not TaskStatus.DONE else []
            ways = task.modes or [None]
            most: Counter[tuple[str, str]] = Counter()
            for mode in ways if places and not task.is_milestone else ():
                most |= self._takes(task, None if mode is None else mode.code)
            largest |= most
            if most and self._cannot_move(task):
                first, last = self._span(places[0])[0], max(self._span(row)[1] for row in places)
                for key, units in most.items():
                    held.setdefault(key, Counter()).update(dict.fromkeys(range(first, last), units))
        out: dict[tuple[str, str], list[int]] = {}
        for key, members in groups.items():
            out[key] = []
            for index, day in enumerate(days):
                free = {name: self._available(name, day) for name in members}
                spare = sum(min(int(whole[name] * share.get(name, 1)), units) for name, units in free.items())
                out[key].append(min(sum(free.values()), max(spare, largest[key], held[key][index])))
        return out

    def _available(self, name: str, day: date) -> int:
        resource = next(row for row in self.program.resources if row.id == name)
        own = next((row for row in self.program.calendars if row.id == resource.calendar_id), None)
        if own is not None and not WorkCalendar.from_model(own).is_workday(day):
            return 0
        lost = [
            row.units_available
            for row in self.program.capacity_exceptions
            if row.resource_id == name and row.start <= day <= row.end
        ]
        return min([resource.capacity_units, *lost])

    def _cannot_move(self, task: Task) -> bool:
        freeze, approved = self.program.freeze, self.program.reference_dates().get(task.id)
        frozen = approved and freeze.freeze_until is not None and approved[0] < freeze.freeze_until
        pinned = task.pinned and freeze.freeze_pinned and approved
        return bool(task.status is TaskStatus.IN_PROGRESS or frozen or pinned)

    def _takes(self, task: Task, mode_code: str | None) -> Counter[tuple[str, str]]:
        """Units a way of the task takes of a resource by name, and of the groups its people are in."""
        skills_of = {row.id: row.skills for row in self.program.resources}
        out: Counter[tuple[str, str]] = Counter()
        for demand in task.demands_for(mode_code):
            if demand.skill_id is not None:
                out["skill", demand.skill_id] += demand.units
            elif demand.resource_id is not None:
                out["name", demand.resource_id] += demand.units
                for skill in skills_of[demand.resource_id]:
                    out["skill", skill] += demand.units
        return out

    def _span(self, row: TaskPlan) -> tuple[int, int]:
        """The working days of a row that are not behind the status date."""
        return max(0, self.counter.ordinal_on_or_after(row.start) - self.base), self._after(row.finish)

    def _over_reserve(self, rows: list[TaskPlan], complete: bool) -> bool:
        if not self._limits:
            return False
        used: dict[tuple[str, str], Counter[int]] = {key: Counter() for key in self._limits}
        last_on: dict[str, str] = {}
        states = {row.id: row.resource_id for row in self.program.stand_states}
        for row in sorted(rows, key=lambda row: row.start):
            task = self.tasks[row.task_id]
            if row.status is TaskStatus.DONE or row.is_milestone:
                continue
            first, last = self._span(row)
            state = task.stand_state_id
            if complete and state is not None:  # a changeover holds what the job after it uses
                before = last_on.get(states[state])
                first -= self._stand.get((states[state], before or "", state), 0)
                last_on[states[state]] = state
            for key, units in self._takes(task, row.mode_code).items():
                if key in used:
                    used[key].update(dict.fromkeys(range(first, last), units))
        return any(
            units > self._limits[key][day] for key, taken in used.items() for day, units in taken.items()
        )

    def stands(self, rows: list[TaskPlan]) -> bool:
        """Whether these dates are a plan of the program under the conditions of the variant."""
        return (
            all(self._allowed(self.tasks[row.task_id], *self._bounds(row)) for row in rows)
            and not self._over_reserve(rows, complete=True)
            and not _hard(self.program, rows)
        )

    def _bounds(self, row: TaskPlan) -> tuple[int, int]:
        task, end = self.tasks[row.task_id], self._after(row.finish)
        if task.is_milestone:
            return end - task.opens_day, end - task.opens_day
        return self._span(row)[0], end

    # ---------- the search ----------

    def better_than(self, value: int | None) -> list[TaskPlan] | None:
        """A plan below ``value`` (any plan when None), or None when there is none.

        Raises ``TimeoutError`` after ``MOST_STEPS``: then nothing is known.
        """
        open_tasks = [task for task in self.program.tasks if task.status is not TaskStatus.DONE]
        choices = sorted((self._places(task) for task in open_tasks), key=len)
        return next(self._plans(choices, [], [], value), None)

    def _plans(
        self, choices: list[list[TaskPlan]], placed: list[TaskPlan], taken: list[int], value: int | None
    ) -> Iterator[list[TaskPlan]]:
        if len(placed) == len(choices):
            yield from self._staffed([*placed, *self.history])
            return
        for index, row in enumerate(choices[len(placed)]):
            self.steps += 1
            if self.steps > MOST_STEPS:
                raise TimeoutError
            if not all(
                self._together(other, at, row, index) for other, at in zip(placed, taken, strict=True)
            ):
                continue
            rows = [*placed, row]
            if value is not None and self.value(rows) >= value:
                continue
            if len(rows) > 2 and self._broken([*rows, *self.history]):
                continue
            if self._over_reserve(rows, len(rows) == len(choices)):
                continue
            yield from self._plans(choices, rows, [*taken, index], value)

    def _places(self, task: Task) -> list[TaskPlan]:
        """Every start and way of a task that the check accepts for the task alone."""
        days = [self.counter.date_of(self.base + index) for index in range(self.size)]
        out: list[TaskPlan] = []
        for mode in task.modes or [None]:
            length = task.duration_wd if mode is None else mode.duration_wd
            for index, day in enumerate(days):
                if task.status is TaskStatus.IN_PROGRESS:
                    row = _row(task, task.actual_start, day)
                elif length == 0:
                    row = _row(task, day, day)
                elif index + length <= self.size:
                    row = _row(task, day, days[index + length - 1], mode)
                else:
                    break
                end = index if task.opens_day else index + (1 if length == 0 else length)
                if task.status is TaskStatus.IN_PROGRESS:
                    end = index + 1
                if self._allowed(task, index + task.closes_day, end) and not self._broken(
                    [row, *self.history]
                ):
                    out.append(row)
        return out

    def _allowed(self, task: Task, start: int, end: int) -> bool:
        """The bounds of the variant the plan was made for."""
        levers = self.levers
        if end > levers.extra_hi.get(task.id, end):
            return False
        earliest = max(levers.extra_lo.get(task.id, 0), levers.hold.get(task.id, 0))
        planned = task.status is TaskStatus.PLANNED
        return not planned or earliest <= start <= levers.last_start.get(task.id, start)

    def _staffed(self, rows: list[TaskPlan]) -> Iterator[list[TaskPlan]]:
        """These dates with every choice of people that the check accepts for the whole program."""
        people = self.program.resources
        asks: list[tuple[int, list[dict[str, str]]]] = []
        for place, row in enumerate(rows):
            demands = self.tasks[row.task_id].demands_for(row.mode_code)
            skills = sorted({demand.skill_id for demand in demands if demand.skill_id is not None})
            if skills and row.status is not TaskStatus.DONE and not row.is_milestone:
                able = [[person.id for person in people if skill in person.skills] for skill in skills]
                asks.append((place, [dict(zip(skills, pick, strict=True)) for pick in product(*able)]))

        def named(
            chosen: list[TaskPlan], left: list[tuple[int, list[dict[str, str]]]]
        ) -> Iterator[list[TaskPlan]]:
            self.steps += 1
            if not left:
                if not _hard(self.program, chosen):
                    yield chosen
                return
            place, picks = left[0]
            for bound in picks:
                rows = list(chosen)
                rows[place] = chosen[place].model_copy(update={"bound": bound})
                if not self._broken(rows):
                    yield from named(rows, left[1:])

        yield from named(rows, asks)

    def _together(self, one: TaskPlan, at: int, other: TaskPlan, index: int) -> bool:
        key = (one.task_id, at, other.task_id, index)
        if key not in self._pairs:
            self._pairs[key] = not self._broken([one, other])
        return self._pairs[key]

    def _broken(self, rows: list[TaskPlan]) -> bool:
        return bool(_hard(self.without_changeovers, rows) - self._UNDECIDED)


def _row(task: Task, start: date | None, finish: date, mode: ExecutionMode | None = None) -> TaskPlan:
    assert start is not None
    return TaskPlan(
        task_id=task.id,
        project_id=task.project_id,
        name=task.name,
        start=start,
        finish=finish,
        duration_wd=task.duration_wd if mode is None else mode.duration_wd,
        status=task.status,
        is_milestone=task.is_milestone,
        mode_code=None if mode is None else mode.code,
        demand_ids=[] if mode is None else [row.resource_id or row.skill_id or "" for row in mode.demands],
        start_index=0,
        end_index=0,
    )


def _hard(program: OKRProgram, rows: list[TaskPlan]) -> set[str]:
    return {row.code for row in check_plan(program, rows) if row.severity is Severity.HARD}


# ---------- one program ----------


def examine(seed: int, group: Group) -> tuple[Counter[str], list[str]]:
    """What was counted on the program of ``seed`` and what did not agree."""
    count: Counter[str] = Counter()
    horizon = {"horizon_days": SMALL_HORIZON_DAYS} if group.small else {}
    try:
        program = random_program(seed, **horizon, **group.force)
    except ValueError:  # the draw breaks a rule of the model
        return count, []
    config = SolveConfig(time_limit_s=2, objective=group.objective)
    try:
        if not group.variants:
            result = plan(program, config, adjustments=_kept_free(program, group.reserve))
            count["programs"] += 1
            return count, _judged(program, result, group.objective, group, count)
        plans = run_scenarios(program, config).plans
    except NothingToPlan:
        return count, []
    count["programs"] += 1
    wrong: list[str] = []
    for result in plans:
        objective: Objective = "stability" if result.scenario_id in ("C", "D") else group.objective
        said = _judged(program, result, objective, group, count)
        wrong += [f"{result.scenario_id}: {text}" for text in said]
    return count, wrong + _promises(program, {result.scenario_id: result for result in plans}, count)


def _judged(
    program: OKRProgram, result: PlanResult, objective: Objective, group: Group, count: Counter[str]
) -> list[str]:
    outcome, wrong = result.outcome, []
    if outcome.claim not in (Claim.OPTIMAL, Claim.INFEASIBLE):
        return [f"{outcome.claim.value}: {outcome.detail}"]
    count["verdicts"] += 1
    count[outcome.claim.value.lower()] += 1
    count["proven_by_both"] += outcome.proofs == 2
    if outcome.detail == REFUTED_PROOF or result.metadata.get("second_look", {}).get("plan") == "refused":
        wrong.append(f"the models disagree: {outcome.detail or 'a plan is refused'}")
    every = EveryPlan(program, objective, adjustments_of(result))
    if outcome.ok:
        wrong += _published(program, result, every)
    if group.small:
        wrong += _searched(result, every, count)
    # A plan held to approved dates is asked why a task is not later.
    if outcome.ok and objective != "stability":
        wrong += _reasons(program, result, every, count)
    if outcome.ok:
        wrong += _risk(program, result, count)
        wrong += _round_trip(program, result, count)
    return wrong


def _promises(program: OKRProgram, plans: dict[str, PlanResult], count: Counter[str]) -> list[str]:
    """What the names of the variants say, whatever conditions the plans carry."""
    wrong: list[str] = []
    base, balance, priority = (plans.get(key) for key in "ADP")
    if base is not None and balance is not None and base.outcome.ok and balance.outcome.ok:
        every = EveryPlan(program, "finish", Adjustments())
        ends = [every.value(row.tasks) % (every.size + 1) for row in (base, balance)]
        count["balance"] += 1
        if ends[1] * 100 > ends[0] * 105:
            wrong.append(f"D: {ends[1]} days are more than 5 % over the {ends[0]} days of A")
    if priority is not None and priority.outcome.ok:
        open_okrs = {task.project_id for task in program.tasks if task.status is not TaskStatus.DONE}
        first = max(row.priority for row in program.projects if row.id in open_okrs)
        rest = frozenset(row.id for row in program.projects if row.priority < first)
        every = EveryPlan(program, "finish", Adjustments(ignore_due_projects=rest))
        late = every.value(priority.tasks) // (every.size + 1)
        try:
            better = every.better_than(late * (every.size + 1))
        except TimeoutError:
            return wrong
        count["priority"] += 1
        if better is not None:
            wrong.append("P: the OKRs of the highest priority can be less late")
    return wrong


def _kept_free(program: OKRProgram, share: float | None) -> Adjustments:
    if share is None:
        return Adjustments()
    return Adjustments(capacity_scale={row.id: share for row in program.resources if row.capacity_units > 1})


def _published(program: OKRProgram, result: PlanResult, every: EveryPlan) -> list[str]:
    error = attestation_error(program, result)
    said, mine = result.metadata["objective"]["value"], every.value(result.tasks)
    out = [] if error is None else [f"the gate: {error}"]
    return out if said == mine else [*out, f"the objective is {mine}, the plan says {said}"]


def _searched(result: PlanResult, every: EveryPlan, count: Counter[str]) -> list[str]:
    value = every.value(result.tasks) if result.outcome.ok else None
    try:
        found = every.better_than(value)
        # The search that finds nothing better does find a plan as good: it is not blind.
        blind = value is not None and every.better_than(value + 1) is None
    except TimeoutError:
        count["too_many_plans"] += 1
        return []
    count["search_steps"] += every.steps
    if found is not None:
        dates = ", ".join(f"{row.task_id} {row.start}..{row.finish} {row.bound or ''}" for row in found)
        return [f"{result.outcome.claim.value} is false, there is {dates}"]
    count["searched"] += not blind
    return ["the search does not find the plan itself"] if blind else []


def _reasons(program: OKRProgram, result: PlanResult, every: EveryPlan, count: Counter[str]) -> list[str]:
    """Move each explained task a working day earlier and ask whether the plan still stands."""
    counter = every.counter
    out: list[str] = []
    for item in explain(program, result):
        row = result.task(item.task_id)
        before = counter.date_of(counter.ordinal_on_or_after(row.start) - 1)
        if row.status is not TaskStatus.PLANNED or before < program.program.planning_start:
            continue
        count["reasons"] += 1
        free = item.cause_code == CauseKind.OPTIMIZER_CHOICE.value
        if every.stands(apply_moves(program, result, {row.task_id: before})) != free:
            out.append(f"{row.task_id} on {row.start}: the reason {item.cause_code} is false")
    return out


def _risk(program: OKRProgram, result: PlanResult, count: Counter[str]) -> list[str]:
    """One draw with the planned durations is the plan itself."""
    risk = simulate(program, result, runs=1, low_factor=1.0, high_factor=1.0, rank_drivers=False)
    if any("ставит не на даты плана" in text for text in risk.warnings):
        count["risk_says_off_plan"] += 1
        return []
    count["risk_gives_plan"] += 1
    if risk.scheduled_runs != 1:
        return [f"the risk run drops the plan itself: {risk.dropped_runs}"]
    coming = [row for row in result.tasks if row.status is not TaskStatus.DONE]
    other = {key for key, share in risk.criticality.items() if share} ^ {
        r.task_id for r in coming if r.critical
    }
    out = [f"critical in the plan or in the risk run only: {sorted(other)}"] if other else []
    finish = {row.project_id: row.p50 for row in risk.okr_risk}
    if finish != {key: max(r.finish for r in coming if r.project_id == key) for key in finish}:
        out.append(f"the risk run ends the OKRs on other days: {finish}")
    return out


def _round_trip(program: OKRProgram, result: PlanResult, count: Counter[str]) -> list[str]:
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "plan.xml"
        write_plan_mspdi(program, result, path)
        source = read_mspdi(path, code="X", report=ImportReport())
    again, _ = merge_projects([source], program_id="again", name="again")
    read = {task.name: task for task in again.tasks}
    count["read_back"] += 1
    out: list[str] = []
    for row in result.tasks:
        task = read.get(row.name)
        if task is None:
            out.append(f"{row.task_id} is lost in the file")
            continue
        if row.status is TaskStatus.DONE:
            dates = (task.actual_start, task.actual_finish)
        elif row.status is TaskStatus.IN_PROGRESS:
            dates = (task.actual_start, row.finish)  # the file has its remaining work, not a planned finish
        else:
            dates = (task.planned_start, task.planned_finish)
        if (task.status, *dates) != (row.status, row.start, row.finish):
            out.append(f"{row.task_id} is read back on {dates}, planned on {row.start}..{row.finish}")
        if row.status is TaskStatus.PLANNED:
            approved = (row.reference_start, row.reference_finish)
            if (task.baseline_start, task.baseline_finish) != approved:
                out.append(f"{row.task_id} is read back with other approved dates")
    return out


# ---------- the record ----------


def part(job: tuple[int, int, int]) -> tuple[int, Counter[str], list[dict[str, Any]]]:
    """Counts and disagreements of the seeds ``[first, last)`` of the group at ``place``."""
    place, first, last = job
    count: Counter[str] = Counter()
    wrong: list[dict[str, Any]] = []
    for seed in range(first, last):
        counted, said = examine(seed, GROUPS[place])
        count += counted
        wrong += [{"seed": seed, "group": place, "says": text} for text in said]
    return place, count, wrong


def run(jobs: int, share: int = 1) -> dict[str, Any]:
    """The record; ``share``: only every n-th part of the seeds, for a quick look."""
    parts = [
        (place, first, min(first + FIRST_SEEDS, group.first_seed + group.seeds))
        for place, group in enumerate(GROUPS)
        for first in range(group.first_seed, group.first_seed + group.seeds, FIRST_SEEDS * share)
    ]
    counts: dict[int, Counter[str]] = {place: Counter() for place in range(len(GROUPS))}
    begin: dict[int, Counter[str]] = {}
    wrong: list[dict[str, Any]] = []
    with ProcessPoolExecutor(jobs, initializer=logging.disable, initargs=(logging.WARNING,)) as pool:
        for place, count, said in pool.map(part, parts):
            begin.setdefault(place, count)
            counts[place] += count
            wrong += said
    total: Counter[str] = Counter()
    for count in counts.values():
        total += count
    return {
        "what": "Случайные программы, на которых все части системы должны сойтись. "
        "Что сверяется — в начале scripts/check_random_programs.py и в docs/formal-model.md.",
        "command": "python scripts/check_random_programs.py",
        "kernel_commit": SYNAPS_COMMIT,
        "groups": [
            {
                "name": group.name,
                "small": group.small,
                "objective": group.objective,
                "force": group.force,
                "reserve": group.reserve,
                "first_seed": group.first_seed,
                "seeds": group.seeds,
                "counts": dict(sorted(counts[place].items())),
                "first": dict(sorted(begin[place].items())),
            }
            for place, group in enumerate(GROUPS)
        ],
        "total": dict(sorted(total.items())),
        "disagreements": sorted(wrong, key=lambda row: (row["group"], row["seed"], row["says"])),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--jobs", type=int, default=os.cpu_count() or 1)
    parser.add_argument("--share", type=int, default=1, help="only every n-th part of the seeds")
    parser.add_argument("--out", type=Path, default=RECORD)
    args = parser.parse_args(argv)
    started = time.perf_counter()
    record = run(args.jobs, args.share)
    args.out.write_text(json.dumps(record, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    shown = {"total": record["total"], "disagreements": record["disagreements"][:20]}
    sys.stdout.write(json.dumps(shown, ensure_ascii=False, indent=1) + "\n")
    sys.stderr.write(f"{time.perf_counter() - started:.0f} s\n")
    return 1 if record["disagreements"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
