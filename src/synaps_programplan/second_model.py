"""A second model of the program: it bounds the plan from below and looks for a better one.

A verdict is as good as the model that was solved and the solver that solved it. ``check_plan``
judges the plan that was found; this module asks about the plans that were not. It writes the
program down again, from the rules the checker holds (working days of the calendar, links, one job
at a time on a stand with changeovers, the units of every person and stand on every day, one person
per skill) and not from the compiler's problem, and takes up to three looks at it (``_LOOKS``):

- from below, people counted by their groups: which values of the objective can be ruled out;
- around the plan in hand, people one by one: better plans in its neighbourhood;
- beyond it: is there any plan strictly better? When there is none, the plan is proven.

Under it is CP-SAT again, but with another model and other search settings than the kernel's: to
pass, a mistake has to be made twice and alike. The module imports neither the compiler nor the
kernel (tested).
"""

from __future__ import annotations

import math
import time
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any

from ortools.sat.python import cp_model

from synaps_programplan.calendar import DayCounter, WorkCalendar, reference_anchor, started_work_left
from synaps_programplan.levers import Adjustments, adjustments_of, reserved_units
from synaps_programplan.model import (
    Demand,
    DependencyType,
    OKRProgram,
    Task,
    TaskStatus,
    event_day,
    okr_finishes,
    own_dates,
)
from synaps_programplan.result import PlanResult

# The clock limit of all looks together, in time limits. They take one or two on four cores and up
# to four on one core; only a much slower machine meets it, and then the answer depends on the
# machine (``SecondLook.on_clock``).
LOOKS_CLOCK = 6.0
# Past this many pairs "task, person who could do it" people are not placed one by one.
_MOST_CHOICES = 100_000


@dataclass(frozen=True)
class Schedule:
    """A plan as this module reads and writes it."""

    dates: dict[str, tuple[int, int]]  # open task -> start and end in working days from the status date
    modes: dict[str, str]
    people: dict[str, dict[str, str]]  # task -> skill -> person


@dataclass(frozen=True)
class SecondLook:
    """What the second model says about a plan, or about a program without one."""

    # Proven: no plan of the program has a value below it (``_Rules.score``). 0 says nothing.
    bound: int = 0
    # Proven: the program has no plan at all.
    no_plan: bool = False
    # A plan better than the one in hand, or a plan where there was none.
    found: Schedule | None = None
    # Deterministic time spent, in the solver's units.
    work: float = 0.0
    # The clock stopped a look before its deterministic time was out.
    on_clock: bool = False


@dataclass(frozen=True)
class _Look:
    """One solve of the model."""

    by_name: bool  # people one by one, not by their groups
    share: float  # deterministic time as a share of the time limit; one solve of the kernel has 0.5
    search: dict[str, Any]
    strategies: tuple[str, ...] = ()
    from_plan: bool = False  # it starts from the plan in hand, so that plan is among its answers
    nearer: float = math.inf  # taken only when the plan can still improve by no more than this share


_LOOKS = (
    # From below. The search assumes that nothing is late and gives way one contradiction at a time.
    _Look(by_name=False, share=0.25, search={"linearization_level": 0, "optimize_with_core": True}),
    # Around the plan. Three strategies and a search of neighbourhoods take turns. The answer
    # depends on the numbers here and not on the cores of the machine: more cores only take the
    # turns at the same time.
    _Look(
        by_name=True,
        share=0.75,
        search={"interleave_search": True, "interleave_batch_size": 8, "num_workers": 4},
        strategies=("no_lp", "max_lp", "core"),
        from_plan=True,
    ),
    # Beyond the plan. One strategy over the whole program: on programs of the study size it closed
    # the last few per cent and nothing more, so it is not asked to close a wide gap.
    _Look(by_name=True, share=0.5, search={"linearization_level": 0}, nearer=0.1),
)


@dataclass(frozen=True)
class _Score:
    """Total lateness first, the finish of the program second (0 when it does not count)."""

    late: int
    value: int


@dataclass(frozen=True)
class PlanProof:
    """A saved plan as the second model sees it, with nothing of the kernel in between."""

    value: int  # what the plan minimises
    bound: int  # no plan is below it; when it is above ``value`` the model refuses the plan itself
    better: int | None = None  # the value of a better plan, when one was found

    @property
    def gap(self) -> float:
        """The largest share of ``value`` a better plan can save, as in ``Outcome.gap``."""
        return max(0, math.ceil(10_000 * (self.value - self.bound) / max(1, self.value))) / 10_000


@dataclass(frozen=True)
class _Way:
    code: str | None
    days: int
    named: dict[str, int]  # resource -> units
    skilled: dict[str, int]  # skill -> units, all of them on one person


@dataclass
class _Job:
    """Open work: it starts in [lo, last_start], ends no later than hi and is done in one of ``ways``."""

    id: str
    lo: int
    hi: int
    ways: list[_Way]
    last_start: int
    started: bool = False
    fixed: bool = False  # it cannot move: under way, or with a pinned or a frozen start
    # Where links from its start count from; for started work a day before the status date.
    begun: int | None = None
    # A milestone on the morning of its day: that day ends one boundary after it.
    opens: bool = False
    stand: tuple[str, str] | None = None


@dataclass(frozen=True)
class _Due:
    """Lateness of the last of ``tasks`` against ``boundary``."""

    tasks: tuple[str, ...]
    boundary: int


class _Rules:
    """The program in working days from the status date, read the way the checker reads it."""

    def __init__(self, program: OKRProgram, levers: Adjustments, objective: str) -> None:
        self.program, self.levers = program, levers
        self.calendars = {row.id: WorkCalendar.from_model(row) for row in program.calendars}
        self.counter = DayCounter(self.calendars[program.program.calendar_id])
        self.base = self.counter.ordinal_on_or_after(program.program.planning_start)
        self.size = self._after(program.program.horizon_end)
        self.finish_counts = objective != "stability"
        self.capacity = {row.id: row.capacity_units for row in program.resources}
        self.setup = {
            (row.resource_id, row.from_state_id, row.to_state_id): row.duration_wd
            for row in program.changeovers
        }
        stands = {row.resource_id for row in program.changeovers}
        self._place_of = {
            row.id: row.resource_id for row in program.stand_states if row.resource_id in stands
        }
        self.done: dict[str, tuple[int, int]] = {}
        self.jobs: dict[str, _Job] = {}
        refs = program.reference_dates()
        deadlines = {row.id: row.deadline for row in program.projects}
        for task in program.tasks:
            if task.status is TaskStatus.DONE:
                assert task.actual_start is not None and task.actual_finish is not None
                start, end = self._on(task.actual_start), self._after(task.actual_finish)
                self.done[task.id] = (end if task.closes_day else start, start if task.opens_day else end)
            else:
                self.jobs[task.id] = self._job(task, deadlines[task.project_id], refs.get(task.id))
        self.dues = self._dues(objective == "finish")
        self._read_people()

    # ---------- days ----------

    def _on(self, day: date) -> int:
        return self.counter.ordinal_on_or_after(day) - self.base

    def _after(self, day: date) -> int:
        return self.counter.boundary_after(day) - self.base

    # ---------- work ----------

    def _job(self, task: Task, deadline: date | None, reference: tuple[date, date] | None) -> _Job:
        hi = min([self.size, *(self._after(day) for day in (task.hard_finish, deadline) if day is not None)])
        if task.status is TaskStatus.IN_PROGRESS:
            assert task.actual_start is not None
            left = started_work_left(
                self.counter, self.base, task.actual_start, task.duration_wd, task.remaining_wd
            )
            ways = [_way(None, left, task.demands)]
            job = _Job(task.id, 0, hi, ways, 0, True, True, begun=self._on(task.actual_start))
        elif task.opens_day:
            job = _Job(task.id, 0, hi - 1, [_Way(None, 0, {}, {})], hi - 1, opens=True)
        elif task.closes_day:
            job = _Job(task.id, 1, hi, [_Way(None, 0, {}, {})], hi)
        else:
            ways = [_way(mode.code, mode.duration_wd, mode.demands) for mode in task.modes]
            job = _Job(task.id, 0, hi, ways or [_way(None, task.duration_wd, task.demands)], hi)
        if not job.started:
            if task.earliest_start is not None:
                job.lo = max(job.lo, self._on(task.earliest_start) + task.closes_day)
            if reference is not None:
                self._keep_to_reference(job, task, reference)
        levers = self.levers
        job.lo = max(job.lo, levers.extra_lo.get(task.id, 0), levers.hold.get(task.id, 0))
        job.hi = min(job.hi, levers.extra_hi.get(task.id, job.hi))
        job.last_start = min(job.last_start, levers.last_start.get(task.id, job.last_start))
        place = self._place_of.get(task.stand_state_id or "")
        if place is not None and task.stand_state_id is not None and task.duration_wd > 0:
            job.stand = (place, task.stand_state_id)
        return job

    def _keep_to_reference(self, job: _Job, task: Task, reference: tuple[date, date]) -> None:
        freeze = self.program.freeze
        anchor = reference_anchor(self.counter, *reference, task.closes_day) - self.base
        frozen = freeze.freeze_until is not None and reference[0] < freeze.freeze_until
        if (task.pinned and freeze.freeze_pinned) or frozen:
            job.lo, job.last_start, job.fixed = max(job.lo, anchor), min(job.last_start, anchor), True
        elif task.shift_limit_wd is not None:
            job.lo = max(job.lo, anchor - task.shift_limit_wd)
            job.last_start = min(job.last_start, anchor + task.shift_limit_wd)

    # ---------- objective ----------

    def _dues(self, finish: bool) -> list[_Due]:
        ignored = self.levers.ignore_due_projects
        project_of = {task.id: task.project_id for task in self.program.tasks}
        override = self.levers.due_override or {}
        own = own_dates(self.program)
        out = [
            _Due(
                (task_id,),
                max(0, override[task_id]) + job.opens if task_id in override else self._after(own[task_id]),
            )
            for task_id, job in self.jobs.items()
            if (task_id in override or task_id in own) and project_of[task_id] not in ignored
        ]
        for okr in okr_finishes(self.program):
            tasks = tuple(t for t in okr.tasks if t in self.jobs and t not in override)
            if tasks and okr.project_id not in ignored and (okr.due is not None or finish):
                out.append(_Due(tasks, 0 if okr.due is None else self._after(okr.due)))
        return out

    def score(self, plan: Schedule) -> _Score:
        ends = {task_id: plan.dates[task_id][1] + job.opens for task_id, job in self.jobs.items()}
        late = sum(max(0, max(ends[t] for t in due.tasks) - due.boundary) for due in self.dues)
        finish = max(ends[t] for t in self.jobs) if self.finish_counts else 0
        return _Score(late, late * (self.size + 1) + finish)

    # ---------- people and stands ----------

    def _read_people(self) -> None:
        asked = {skill for job in self.jobs.values() for way in job.ways for skill in way.skilled}
        used = {name for job in self.jobs.values() for way in job.ways for name in way.named}
        self.skills_of = {row.id: sorted(asked.intersection(row.skills)) for row in self.program.resources}
        self.members: dict[str, list[str]] = {skill: [] for skill in asked}
        for resource_id, skills in self.skills_of.items():
            for skill in skills:
                self.members[skill].append(resource_id)
        days = [self.counter.date_of(self.base + k) for k in range(self.size)]
        losses = defaultdict(list)
        for row in self.program.capacity_exceptions:
            losses[row.resource_id].append(row)
        # Units of each resource some work can use, on each working day.
        self.free: dict[str, list[int]] = {}
        for resource in self.program.resources:
            if resource.id not in used and not self.skills_of[resource.id]:
                continue
            own = self.calendars.get(resource.calendar_id or "")
            units = [resource.capacity_units if own is None or own.is_workday(day) else 0 for day in days]
            for row in losses[resource.id]:
                first, last = max(0, self._on(row.start)), min(self.size, self._after(row.end))
                units[first:last] = [min(row.units_available, left) for left in units[first:last]]
            self.free[resource.id] = units
        self.best_day = {name: max(units, default=0) for name, units in self.free.items()}
        self._read_reserve()

    def _read_reserve(self) -> None:
        """What is left on each day whatever the reserve: enough for any one job, and for the fixed ones."""
        self.largest: dict[tuple[str, str], int] = defaultdict(int)
        self.fixed: dict[tuple[str, str], list[int]] = {}
        if not self.levers.capacity_scale:
            return
        for job in self.jobs.values():
            taken = [(row, units) for way in job.ways if way.days for row, units in self.rows(way).items()]
            for row in {row for row, _units in taken}:
                most = max(units for other, units in taken if other == row)
                self.largest[row] = max(self.largest[row], most)
                if job.fixed:
                    units_of_day = self.fixed.setdefault(row, [0] * self.size)
                    for day in range(job.lo, min(self.size, job.lo + max(way.days for way in job.ways))):
                        units_of_day[day] += most

    def rows(self, way: _Way) -> dict[tuple[str, str], int]:
        """The units a way takes of the groups of people, and of what keeps a reserve by name.

        A demand by name takes from the groups of its person too, whoever does the rest.
        """
        out: dict[tuple[str, str], int] = defaultdict(int)
        for skill, units in way.skilled.items():
            out["group", skill] += units
        for resource_id, units in way.named.items():
            if resource_id in self.levers.capacity_scale:
                out["kept", resource_id] += units
            for skill in self.skills_of[resource_id]:
                out["group", skill] += units
        return dict(out)

    def units(self, row: tuple[str, str]) -> list[int]:
        """The units of a row that work can take on each day: all of them, less a capacity reserve."""
        kind, name = row
        if kind == "whole":
            return self.free[name]
        people = [name] if kind == "kept" else self.members[name]
        whole = [sum(day) for day in zip(*(self.free[person] for person in people), strict=True)]
        if not self.levers.capacity_scale:
            return whole
        left = [0] * self.size
        for person in people:
            most = reserved_units(self.capacity[person], self.levers.capacity_scale.get(person, 1.0))
            left = [some + min(units, most) for some, units in zip(left, self.free[person], strict=True)]
        one, fixed = self.largest[row], self.fixed.get(row, left)
        return [min(top, max(some, one, held)) for top, some, held in zip(whole, left, fixed, strict=True)]

    def able(self, skill: str, units: int) -> list[str]:
        """Who can give ``units`` of the skill on some day."""
        return [person for person in self.members[skill] if self.best_day[person] >= units]

    @property
    def choices(self) -> int:
        return sum(
            len(self.able(skill, units))
            for job in self.jobs.values()
            for way in job.ways
            for skill, units in way.skilled.items()
        )


def _way(code: str | None, days: int, demands: Iterable[Demand]) -> _Way:
    named: dict[str, int] = defaultdict(int)
    skilled: dict[str, int] = defaultdict(int)
    for demand in demands:
        if demand.resource_id is not None:
            named[demand.resource_id] += demand.units
        elif demand.skill_id is not None:
            skilled[demand.skill_id] += demand.units
    return _Way(code, days, dict(named), dict(skilled))


@dataclass
class _Placed:
    """The variables of one job."""

    start: Any
    end: Any
    ways: list[tuple[_Way, Any]]  # each with the literal that it is the one taken
    lead: Any = 0  # days of changeover before it, booked on everything the job uses
    booked: Any = None  # start less lead
    # Per way: skill -> person -> the literal that this person does it.
    who: list[dict[str, dict[str, Any]]] = field(default_factory=list)


class _Model:
    """The rules as a CP-SAT model, people by their groups or one by one."""

    def __init__(self, rules: _Rules, *, by_name: bool) -> None:
        self.rules, self.by_name = rules, by_name
        self.m = cp_model.CpModel()
        self.true = self.m.new_constant(1)
        self.placed: dict[str, _Placed] = {}
        self.queues: list[dict[tuple[str, str], Any]] = []  # per stand: job -> the job right after it
        self.loads: dict[tuple[str, str], list[tuple[Any, int]]] = defaultdict(list)
        # False when some work fits no window or has nobody to do it: no solve is needed.
        self.possible = all([self._place(job) for job in rules.jobs.values()])
        if self.possible:
            self._links()
            self._stands()
            for job in rules.jobs.values():
                self._book(job)
            self._capacity()

    def _place(self, job: _Job) -> bool:
        m = self.m
        ways = [
            way
            for way in job.ways
            if job.lo + way.days <= job.hi
            and all(self.rules.able(skill, units) for skill, units in way.skilled.items() if way.days)
        ]
        if not ways:
            return False
        shortest = min(way.days for way in ways)
        latest = min(job.hi - shortest, job.last_start)
        if latest < job.lo:
            return False
        start = m.new_int_var(job.lo, latest, f"start:{job.id}")
        if len(ways) == 1:
            self.placed[job.id] = _Placed(start, start + ways[0].days, [(ways[0], self.true)])
            return True
        end = m.new_int_var(job.lo + shortest, job.hi, f"end:{job.id}")
        taken = [(way, m.new_bool_var(f"way:{job.id}:{way.code}")) for way in ways]
        m.add_exactly_one(literal for _way, literal in taken)
        for way, literal in taken:
            m.add(end == start + way.days).only_enforce_if(literal)
        self.placed[job.id] = _Placed(start, end, taken)
        return True

    def _anchor(self, task_id: str, end: bool) -> Any:
        if task_id in self.rules.done:
            return self.rules.done[task_id][1 if end else 0]
        job, placed = self.rules.jobs[task_id], self.placed[task_id]
        if end:
            return placed.end
        return placed.start if job.begun is None else job.begun

    def _last_day(self, task_id: str) -> Any:
        """The end of the day the task ends on: lateness and the finish of the program count days."""
        return self.placed[task_id].end + self.rules.jobs[task_id].opens

    def _links(self) -> None:
        tasks = {task.id: task for task in self.rules.program.tasks}
        for edge in self.rules.program.dependencies:
            into_end = edge.type in (DependencyType.FF, DependencyType.SF)
            dst = self.rules.jobs.get(edge.dst_task_id)
            if not edge.hard or dst is None or (dst.started and not into_end):
                continue
            from_end = edge.type in (DependencyType.FS, DependencyType.FF)
            gap = self._anchor(edge.dst_task_id, into_end) - self._anchor(edge.src_task_id, from_end)
            gap -= event_day(edge, tasks[edge.src_task_id], tasks[edge.dst_task_id])
            self.m.add(gap >= edge.lag_wd)
            if edge.max_lag_wd is not None:
                self.m.add(gap <= edge.max_lag_wd)

    def _stands(self) -> None:
        """One job at a time, and between two of them the changeover from the state of the first."""
        m = self.m
        shared: dict[str, list[tuple[_Job, str]]] = defaultdict(list)
        for job in self.rules.jobs.values():
            if job.stand is not None:
                shared[job.stand[0]].append((job, job.stand[1]))
        for stand, jobs in shared.items():
            # The queue of the stand: "" stands for both of its ends.
            follows = {("", job.id): m.new_bool_var(f"first:{job.id}") for job, _state in jobs}
            follows.update({(job.id, ""): m.new_bool_var(f"last:{job.id}") for job, _state in jobs})
            before: dict[str, list[tuple[Any, int]]] = defaultdict(list)
            for first, left in jobs:
                for second, right in jobs:
                    if first is second or second.started:
                        continue
                    gap = self.rules.setup.get((stand, left, right), 0)
                    next_to = follows[first.id, second.id] = m.new_bool_var(f"{first.id}>{second.id}")
                    after = self.placed[second.id].start >= self.placed[first.id].end + gap
                    m.add(after).only_enforce_if(next_to)
                    before[second.id].append((next_to, gap))
            place = {"": 0, **{job.id: k for k, (job, _state) in enumerate(jobs, start=1)}}
            m.add_circuit([(place[src], place[dst], next_to) for (src, dst), next_to in follows.items()])
            self.queues.append(follows)
            for job, _state in jobs:
                longest = max((gap for _next_to, gap in before[job.id]), default=0)
                if longest:
                    placed = self.placed[job.id]
                    placed.lead = m.new_int_var(0, longest, f"lead:{job.id}")
                    placed.booked = m.new_int_var(0, self.rules.size, f"booked:{job.id}")
                    m.add(placed.lead == sum(next_to * gap for next_to, gap in before[job.id]))
                    m.add(placed.booked == placed.start - placed.lead)

    def _book(self, job: _Job) -> None:
        """The units the job takes of every row of capacity, over the changeover before it as well."""
        rules, m, placed = self.rules, self.m, self.placed[job.id]

        def take(row: tuple[str, str], units: int, way: _Way, literal: Any) -> None:
            name = f"{row[0]}:{row[1]}:{job.id}:{way.code}"
            if placed.booked is None:
                span = m.new_optional_fixed_size_interval_var(placed.start, way.days, literal, name)
            else:
                size, end = placed.lead + way.days, placed.start + way.days
                span = m.new_optional_interval_var(placed.booked, size, end, literal, name)
            self.loads[row].append((span, units))

        for way, literal in placed.ways:
            who: dict[str, dict[str, Any]] = {}
            placed.who.append(who)
            if way.days == 0:
                continue
            for resource_id, units in way.named.items():
                take(("whole", resource_id), units, way, literal)
            for row, units in rules.rows(way).items():
                take(row, units, way, literal)
            for skill, units in way.skilled.items() if self.by_name else ():
                who[skill] = {
                    person: m.new_bool_var(f"{job.id}:{way.code}:{skill}:{person}")
                    for person in rules.able(skill, units)
                }
                m.add(sum(who[skill].values()) == literal)
                for person, picked in who[skill].items():
                    take(("whole", person), units, way, picked)

    def _capacity(self) -> None:
        for row, taken in self.loads.items():
            units = self.rules.units(row)
            most = max(units, default=0)
            spans, sizes = [span for span, _units in taken], [size for _span, size in taken]
            for start, end, lost in _runs([most - left for left in units]):
                closed = f"closed:{row[0]}:{row[1]}:{start}"
                spans.append(self.m.new_fixed_size_interval_var(start, end - start, closed))
                sizes.append(lost)
            self.m.add_cumulative(spans, sizes, most)

    def aim(self, most: _Score | None, least: int) -> None:
        """Minimise the objective between what is ruled out already and ``most``."""
        if not self.possible:
            return
        rules, m = self.rules, self.m
        late = []
        for index, due in enumerate(rules.dues):
            days = m.new_int_var(0, rules.size if most is None else most.late, f"late:{index}")
            for task_id in due.tasks:
                m.add(days >= self._last_day(task_id) - due.boundary)
            late.append(days)
        terms = [days * (rules.size + 1) for days in late]
        if rules.finish_counts:
            finish = m.new_int_var(0, rules.size, "finish")
            for task_id in self.placed:
                m.add(finish >= self._last_day(task_id))
            terms.append(finish)
        if not terms:
            return
        value = sum(terms)
        if most is not None:
            m.add(sum(late) <= most.late)
            m.add(value <= most.value)
        m.add(value >= least)
        m.minimize(value)

    def start_from(self, plan: Schedule) -> None:
        """Hint ``plan`` to the search, which then improves on it from the first moment."""
        if not self.possible:
            return
        for task_id, placed in self.placed.items():
            self.m.add_hint(placed.start, plan.dates[task_id][0])
            for (way, taken), who in zip(placed.ways, placed.who, strict=True):
                this = len(placed.ways) == 1 or way.code == plan.modes.get(task_id)
                if len(placed.ways) > 1:
                    self.m.add_hint(taken, this)
                for skill, options in who.items():
                    for person, picked in options.items():
                        self.m.add_hint(picked, this and person == plan.people[task_id][skill])
        for follows in self.queues:
            jobs = {task_id for pair in follows for task_id in pair if task_id}
            queue = ["", *sorted(jobs, key=lambda task_id: plan.dates[task_id]), ""]
            taken_pairs = set(zip(queue, queue[1:], strict=False))
            for pair, next_to in follows.items():
                self.m.add_hint(next_to, pair in taken_pairs)

    def read(self, solver: cp_model.CpSolver) -> Schedule:
        dates: dict[str, tuple[int, int]] = {}
        modes: dict[str, str] = {}
        people: dict[str, dict[str, str]] = {}
        for task_id, placed in self.placed.items():
            index = next(k for k, (_way, taken) in enumerate(placed.ways) if solver.boolean_value(taken))
            way, start = placed.ways[index][0], solver.value(placed.start)
            dates[task_id] = (start, start + way.days)
            if way.code is not None:
                modes[task_id] = way.code
            if placed.who[index]:
                people[task_id] = {
                    skill: next(person for person, picked in options.items() if solver.boolean_value(picked))
                    for skill, options in placed.who[index].items()
                }
        return Schedule(dates, modes, people)


def _runs(values: list[int]) -> list[tuple[int, int, int]]:
    """Maximal stretches [start, end) of one value above zero."""
    out: list[tuple[int, int, int]] = []
    start = 0
    for k in range(1, len(values) + 1):
        if k == len(values) or values[k] != values[start]:
            if values[start] > 0:
                out.append((start, k, values[start]))
            start = k
    return out


def second_look(
    program: OKRProgram,
    levers: Adjustments,
    objective: str,
    plan: Schedule | None,
    *,
    limit_s: float,
    seed: int,
    any_plan: bool = False,
) -> SecondLook:
    """What the second model says about ``plan``, or about a program nobody found a plan of (None).

    ``any_plan`` settles for the first plan found: the caller asks whether there is one, not how
    good it can be. The looks stop on the solver's deterministic time, so the answer does not
    depend on the speed of the machine.
    """
    rules = _Rules(program, levers, objective)
    stop_at = time.monotonic() + LOOKS_CLOCK * limit_s
    out, best = SecondLook(), plan
    for look in _LOOKS:
        worth = None if best is None else rules.score(best)
        if worth is not None and worth.value - out.bound <= 0:
            break
        # Without demands by skill nobody has to be chosen: the groups are the whole program.
        by_name = look.by_name or not rules.members
        if by_name and rules.choices > _MOST_CHOICES:
            break
        if worth is not None and worth.value - out.bound > look.nearer * worth.value:
            continue
        model = _Model(rules, by_name=by_name)
        if worth is not None:
            model.aim(worth if look.from_plan else replace(worth, value=worth.value - 1), out.bound)
        elif look.by_name and not any_plan:
            model.aim(None, out.bound)
        if best is not None and look.from_plan:
            model.start_from(best)
        solver = cp_model.CpSolver()
        solver.parameters.random_seed = seed
        solver.parameters.num_workers = 1
        for name, value in look.search.items():
            setattr(solver.parameters, name, value)
        solver.parameters.subsolvers.extend(look.strategies)
        solver.parameters.max_deterministic_time = look.share * limit_s
        solver.parameters.max_time_in_seconds = max(0.1, stop_at - time.monotonic())
        status = solver.solve(model.m) if model.possible else cp_model.INFEASIBLE
        work = solver.response_proto.deterministic_time if model.possible else 0.0
        out = replace(out, work=out.work + work)
        if status == cp_model.INFEASIBLE:
            if worth is None:
                return replace(out, no_plan=True)
            # Not even the plan in hand, when it was among the answers: a contradiction, which the
            # planner reads off a bound above the plan.
            return replace(out, bound=worth.value + (1 if look.from_plan else 0))
        if model.m.has_objective():
            out = replace(out, bound=max(out.bound, math.ceil(solver.best_objective_bound - 1e-6)))
        if by_name and status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            found = model.read(solver)
            if worth is None or rules.score(found).value < worth.value:
                out, best = replace(out, found=found), found
            if any_plan:
                break
        if status != cp_model.OPTIMAL and work < look.share * limit_s:
            out = replace(out, on_clock=True)
    return out


def prove(program: OKRProgram, saved: PlanResult, *, limit_s: float) -> PlanProof:
    """Is a saved plan the best one? Asked again from its file: the program, the dates, the settings.

    The proof stored in the file is not read. The caller has the plan checked first (``publish``).
    """
    stored = saved.evidence["config"]
    levers, settings = adjustments_of(saved), stored["solve"]
    rows = [row for row in saved.tasks if row.status is not TaskStatus.DONE]
    plan = Schedule(
        {row.task_id: (row.start_index, row.end_index) for row in rows},
        {row.task_id: row.mode_code for row in rows if row.mode_code is not None},
        {row.task_id: row.bound for row in rows},
    )
    look = second_look(program, levers, settings["objective"], plan, limit_s=limit_s, seed=settings["seed"])
    score = _Rules(program, levers, settings["objective"]).score
    return PlanProof(score(plan).value, look.bound, None if look.found is None else score(look.found).value)
