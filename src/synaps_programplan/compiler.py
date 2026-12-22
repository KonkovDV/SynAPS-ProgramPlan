"""Compile an ``OKRProgram`` into a SynAPS ``ScheduleProblem``.

Mapping (one kernel minute = one working day of the program calendar):

* active task                      -> Operation, duration = working days
* milestone                        -> Operation of one minute that ends on its boundary
* maximal FS/0 same-project chain  -> Order + one unary WorkCenter
* any other dependency             -> native ``PrecedenceEdge`` (FS/SS/FF/SF, lags)
* units of a person, stand, group  -> AuxiliaryResource with the units of each day (``Compiled.rows``)
* demand for a skill               -> AuxiliaryResource of everyone who has the skill, until
                                      people are named (``binding``, ``staffed_ways``)
* ways to do a task                -> kernel modes (``Way``)
* vacation / maintenance / closed  -> booked beforehand and fixed (``Closures``): no decision
  resource calendar day               and no part of the program's finish
* DONE task                        -> not scheduled; its dates become bounds
* IN_PROGRESS task                 -> remaining work pinned at the status date
* pinned / frozen / shift limit    -> earliest_start / latest_finish window
* deadline / latest_finish         -> hard latest_finish
* due date of a task               -> soft: own Order with that due date
* finish of an OKR                 -> soft: the due date of its last work, or of an operation that
                                      ends with the last of them when the OKR has several ends
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from functools import cached_property
from itertools import product
from operator import add
from typing import Any, Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from synaps.model import (
    Assignment,
    AuxiliaryResource,
    Operation,
    OperationAuxRequirement,
    Order,
    ScheduleProblem,
    SetupEntry,
    State,
    WorkCenter,
)
from synaps.model import (
    ModeRequirement as KernelDemand,
)
from synaps.model import (
    OperationMode as KernelMode,
)
from synaps.precedence import PrecedenceEdge, PrecedenceType

from synaps_programplan.calendar import (
    DayCounter,
    WorkCalendar,
    WorkdayAxis,
    reference_anchor,
    started_work_left,
)
from synaps_programplan.capacity import Load, Overload, overloads
from synaps_programplan.levers import Adjustments, reserved_units
from synaps_programplan.model import (
    Demand,
    Dependency,
    DependencyType,
    ExecutionMode,
    OKRProgram,
    Task,
    TaskStatus,
    counted_links,
    okr_finishes,
    own_dates,
)

EdgeMode = Literal["native", "windows"]

_NS = uuid5(NAMESPACE_URL, "https://github.com/KonkovDV/SynAPS-ProgramPlan")


def sid(*parts: str) -> UUID:
    return uuid5(_NS, "\x1f".join(parts))


def program_calendar(program: OKRProgram) -> WorkCalendar:
    row = next(c for c in program.calendars if c.id == program.program.calendar_id)
    return WorkCalendar.from_model(row)


def resource_calendar(program: OKRProgram, resource_id: str) -> WorkCalendar | None:
    resource = next(r for r in program.resources if r.id == resource_id)
    if resource.calendar_id is None or resource.calendar_id == program.program.calendar_id:
        return None
    row = next(c for c in program.calendars if c.id == resource.calendar_id)
    return WorkCalendar.from_model(row)


def anchor_is_end_src(kind: DependencyType) -> bool:
    return kind in (DependencyType.FS, DependencyType.FF)


def anchor_is_end_dst(kind: DependencyType) -> bool:
    return kind in (DependencyType.FF, DependencyType.SF)


def ordinals(counter: DayCounter, task: Task, start: date, finish: date) -> tuple[int, int]:
    """Where a task with these dates starts and ends: working days before each, by ``counter``.

    A milestone is one moment: the evening of its day or, when it opens the day, the morning.
    """
    first = counter.ordinal_on_or_after(max(start, counter.origin))
    after = counter.boundary_after(max(finish, counter.origin))
    return (first, first) if task.opens_day else (after, after) if task.closes_day else (first, after)


@dataclass(frozen=True)
class Way:
    """One way to do a task: its execution mode, the people named for its skills, what that books.

    ``books``: key of a capacity row (``Compiled.rows``) -> units. ``people`` is empty while the
    skill demands stand against their group as a whole.
    """

    code: str
    mode_code: str | None
    duration: int
    people: dict[str, str]
    books: dict[str, int]


@dataclass
class TaskWindow:
    """Bounds on the axis: start >= ``lo``; end boundary <= ``hi``.

    ``duration`` is the shortest way to do the task and ``longest`` the longest
    one, so ``lo`` and ``hi`` hold for every execution mode. A bound on the start
    (a pin, a shift limit) or on the end (a link from finished work) that the
    modes turn into different windows is kept beside them, as ``latest_start``
    and ``earliest_end``; both are None for a task with one duration.
    """

    lo: int
    hi: int
    duration: int
    reasons_lo: list[str] = field(default_factory=list)
    reasons_hi: list[str] = field(default_factory=list)
    fixed: bool = False
    longest: int = 0
    latest_start: int | None = None
    earliest_end: int | None = None
    # A milestone that opens its day: its date is the day after its boundary, not the one before.
    opens: bool = False

    def __post_init__(self) -> None:
        self.longest = max(self.longest, self.duration)

    def minute(self, boundary: int) -> tuple[int, int]:
        """The kernel gives every operation at least one minute. That of a milestone lies in its day."""
        return (boundary, boundary + 1) if self.opens else (boundary - 1, boundary)

    def cap_start(self, start: int, reason: str) -> bool:
        """Start no later than ``start``, whatever the mode; False when the window already says so."""
        if start >= self.last_end(self.duration) - self.duration:
            return False
        if self.longest > self.duration:
            self.latest_start = start
        self.hi = min(self.hi, start + self.longest)
        self.reasons_hi.append(reason)
        return True

    def raise_end(self, end: int, reason: str) -> None:
        """End no earlier than ``end``, whatever the mode."""
        if end - self.duration <= self.first_start(self.duration):
            return
        if self.longest > self.duration:
            self.earliest_end = end
        self.lo = max(self.lo, end - self.longest)
        self.reasons_lo.append(reason)

    def first_start(self, duration: int) -> int:
        """The earliest start of the task done in ``duration`` working days."""
        return self.lo if self.earliest_end is None else max(self.lo, self.earliest_end - duration)

    def last_end(self, duration: int) -> int:
        """The latest end of the task done in ``duration`` working days."""
        return self.hi if self.latest_start is None else min(self.hi, self.latest_start + duration)

    def holds(self, duration: int) -> bool:
        return self.first_start(duration) + duration <= self.last_end(duration)


@dataclass(frozen=True)
class Closures:
    """Units the calendars take from the capacity rows, as work booked beforehand.

    One operation per run of days ``[start, end)``, shared by every row that loses units on
    exactly those days. They are fixed, so the solver gets them as frozen work: they are not
    decisions, and a vacation after the last task is not the finish of the program.
    """

    operations: list[Operation] = field(default_factory=list)
    orders: list[Order] = field(default_factory=list)
    centers: list[WorkCenter] = field(default_factory=list)
    requirements: list[OperationAuxRequirement] = field(default_factory=list)
    assignments: list[Assignment] = field(default_factory=list)


@dataclass
class Compiled:
    """Kernel problem plus everything needed to decode and explain it."""

    problem: ScheduleProblem
    closures: Closures
    axis: WorkdayAxis
    origin: datetime
    base_ordinal: int
    windows: dict[str, TaskWindow]
    active: list[str]
    fixed_anchor: dict[str, tuple[int | None, int | None]]
    # Units that can be booked on each axis day: ``res:`` a resource, everything its calendars
    # leave; ``skill:`` everyone who has the skill, together; ``named:`` what a capacity reserve
    # leaves of one resource for the demands that name it. Only rows some task can book.
    rows: dict[str, list[int]]
    ways: dict[str, list[Way]]
    # The way each task is done: known at once when it has one, after the solve otherwise.
    picked: dict[str, Way]
    table: BookingTable
    edge_mode: EdgeMode
    cross_edges: list[Dependency]
    approximated: list[Dependency]
    infeasible_windows: list[str]
    op_task: dict[UUID, str]
    # Crew operation -> the job on a changeover stand it runs with (``_build_kernel``).
    crew_task: dict[UUID, str]
    # Finish operation of an OKR -> the tasks the OKR can end with.
    okr_op: dict[UUID, tuple[str, ...]]
    # Execution mode per task, for tasks that have them.
    selected_mode: dict[str, str]
    # task -> (stand resource, stand state). Empty when the program has no changeover.
    stand_task: dict[str, tuple[str, str]]
    changeover_wd: dict[tuple[str, str, str], int]

    @property
    def skill_members(self) -> dict[str, list[str]]:
        return self.table.members

    @property
    def availability(self) -> dict[str, list[int]]:
        """Resource -> the units its calendars leave on each axis day."""
        return self.table.availability

    def offset(self, index: int) -> datetime:
        return self.origin + timedelta(minutes=index)

    def index_of(self, moment: datetime) -> int:
        return round((moment - self.origin).total_seconds() / 60.0)

    def pick(self, task_id: str, way: Way) -> None:
        self.picked[task_id] = way
        if way.mode_code is not None:
            self.selected_mode[task_id] = way.mode_code

    @cached_property
    def whole(self) -> ScheduleProblem:
        """``problem`` with the closures among its operations: the greedy solver and the checker
        of the kernel know no frozen work."""
        if not self.closures.operations:
            return self.problem
        problem, closed = self.problem, self.closures
        return ScheduleProblem(
            states=problem.states,
            orders=[*problem.orders, *closed.orders],
            operations=[*problem.operations, *closed.operations],
            work_centers=[*problem.work_centers, *closed.centers],
            setup_matrix=problem.setup_matrix,
            auxiliary_resources=problem.auxiliary_resources,
            aux_requirements=[*problem.aux_requirements, *closed.requirements],
            precedence_edges=problem.precedence_edges,
            planning_horizon_start=problem.planning_horizon_start,
            planning_horizon_end=problem.planning_horizon_end,
        )


@dataclass(frozen=True)
class BookingTable:
    """The rows of capacity: what a demand books in them, and the units each has on each day."""

    availability: dict[str, list[int]]  # resource -> the units its calendars leave on each axis day
    members: dict[str, list[str]]  # demanded skill -> the resources that have it
    skills: dict[str, list[str]]  # resource -> the demanded skills it has
    reserved: dict[str, int]  # resource -> units a capacity reserve leaves of its nominal capacity
    spared: dict[str, list[int]] = field(
        default_factory=dict
    )  # row -> units no reserve touches (``_spared``)

    def books(self, demands: list[Demand], people: dict[str, str] | None = None) -> dict[str, int]:
        """Row -> units a task books on each of its days.

        A demand by name also books the groups its person belongs to: that much less of the group
        is left for the demands that name only the skill, whoever carries them.
        """
        out: dict[str, int] = defaultdict(int)
        for demand in demands:
            if demand.resource_id is not None:
                out[f"res:{demand.resource_id}"] += demand.units
                if demand.resource_id in self.reserved:
                    out[f"named:{demand.resource_id}"] += demand.units
                for skill_id in self.skills.get(demand.resource_id, ()):
                    out[f"skill:{skill_id}"] += demand.units
            elif demand.skill_id is not None and self.members.get(demand.skill_id):
                out[f"skill:{demand.skill_id}"] += demand.units
                person = (people or {}).get(demand.skill_id)
                if person is not None:
                    out[f"res:{person}"] += demand.units
        return dict(out)

    def units(self, key: str) -> list[int]:
        """Units of the row ``key`` on each axis day (``Compiled.rows``).

        A reserve of the people of a group is one of the group: together they keep it, and any
        one of them can still be booked in full.
        """
        kind, _, ref = key.partition(":")
        if kind == "res":
            return self.availability[ref]
        whole = kept = [0] * len(next(iter(self.availability.values())))
        for resource_id in [ref] if kind == "named" else self.members[ref]:
            days, cap = self.availability[resource_id], self.reserved.get(resource_id)
            whole = [*map(add, whole, days)]
            kept = [*map(add, kept, days if cap is None else [min(cap, units) for units in days])]
        spared = self.spared.get(key, kept)
        return [min(most, max(some, least)) for most, some, least in zip(whole, kept, spared, strict=True)]


def _origin(day: date) -> datetime:
    return datetime.combine(day, time(0, 0), tzinfo=UTC)


def compile_program(
    program: OKRProgram,
    levers: Adjustments | None = None,
    *,
    edge_mode: EdgeMode = "native",
    finish: bool = False,
    ways: dict[str, list[Way]] | None = None,
) -> Compiled:
    """Build the kernel problem of ``program`` under ``levers`` (scenarios, replans).

    The objective is the kernel's: total lateness first, the finish of the program second.
    Lateness counts from the planned dates of tasks (``model.own_dates``) and of OKRs
    (``model.okr_finishes``, once per OKR). ``finish`` adds the OKRs without a planned date:
    each is due at the status date, so its lateness is the time it takes to finish.
    ``levers.due_override`` gives a task a due boundary of its own instead of all that.

    ``ways`` replaces the ways to do the tasks it names, for a solve that chooses people
    (``staffed_ways``) or holds the ones chosen (``named_ways``). Other tasks have one way per
    execution mode, with skill demands booked on the group of everyone who has the skill.
    """
    levers = levers or Adjustments()
    calendar = program_calendar(program)
    planning_start = program.program.planning_start
    axis = WorkdayAxis.build(calendar, planning_start, program.program.horizon_end)
    counter = DayCounter(calendar)
    base = counter.ordinal_on_or_after(planning_start)
    tasks = {task.id: task for task in program.tasks}

    fixed_anchor: dict[str, tuple[int | None, int | None]] = {}
    active: list[str] = []
    for task in program.tasks:
        if task.status is TaskStatus.DONE:
            assert task.actual_start is not None and task.actual_finish is not None
            start, end = ordinals(counter, task, task.actual_start, task.actual_finish)
            fixed_anchor[task.id] = (start - base, end - base)
        elif task.status is TaskStatus.IN_PROGRESS:
            assert task.actual_start is not None
            fixed_anchor[task.id] = (counter.ordinal_on_or_after(task.actual_start) - base, None)
            active.append(task.id)
        else:
            active.append(task.id)

    refs = program.reference_dates()
    projects = {project.id: project for project in program.projects}
    largest = largest_member_capacity(program)
    windows = {
        task_id: _base_window(
            program,
            tasks[task_id],
            axis,
            base,
            counter,
            refs.get(task_id),
            projects[tasks[task_id].project_id].deadline,
            largest,
        )
        for task_id in active
    }
    _apply_levers(windows, levers)

    native: list[Dependency] = []
    cross: list[Dependency] = []
    approximated: list[Dependency] = []
    for edge in counted_links(program):
        if not edge.hard:
            continue
        src_fixed = fixed_anchor.get(edge.src_task_id)
        dst_fixed = fixed_anchor.get(edge.dst_task_id)
        if edge.dst_task_id not in windows:
            continue  # destination already DONE: history
        dst_start_fixed = dst_fixed is not None and not anchor_is_end_dst(edge.type)
        if dst_start_fixed:
            continue  # destination already started: the start anchor is history
        src_value = _fixed_src_value(edge, src_fixed)
        if src_value is not None:
            _apply_fixed_bound(windows[edge.dst_task_id], edge, src_value)
            continue
        native.append(edge)

    table = booking_table(program, levers.capacity_scale, daily_availability(program, axis, counter, base))
    if table.reserved:
        table = replace(table, spared=_spared(program, table, windows, len(axis)))
    options = {
        task_id: (ways or {}).get(task_id) or _pooled_ways(tasks[task_id], windows[task_id], table, largest)
        for task_id in active
    }
    infeasible: list[str] = []
    for task_id, window in windows.items():
        fitting = [way for way in options[task_id] if window.holds(way.duration)]
        if fitting:
            options[task_id] = fitting
        else:
            infeasible.append(
                f"{task_id}: window [{window.lo}, {window.hi}) cannot hold {window.duration} working days "
                f"(start bound: {window.reasons_lo[-1]}, end bound: {window.reasons_hi[-1]})"
            )
    infeasible.extend(_unstaffed_tasks(tasks, active, largest))
    left = {
        task_id: windows[task_id].duration
        for task_id in active
        if tasks[task_id].status is TaskStatus.IN_PROGRESS
    }
    for key, over in overfilled_by_started_work(tasks, left, table):
        first, last = axis.start_date(over.start), axis.finish_date(over.start, over.end)
        infeasible.append(
            f"{key}: work under way takes {over.peak_units} units, {over.available} available, "
            f"{first} to {last}, {over.end - over.start} wd ({', '.join(over.refs)})"
        )

    due, finishes = _due_boundaries(program, axis, windows, levers, finish=finish)
    segments, rest = _segments(program, active, native, set(due))
    if edge_mode == "windows":
        cross, rest = rest, []
        approximated = [e for e in cross if e.max_lag_wd is not None]
    return Compiled(
        axis=axis,
        origin=_origin(planning_start),
        base_ordinal=base,
        windows=windows,
        active=active,
        fixed_anchor=fixed_anchor,
        ways=options,
        picked={task_id: ways[0] for task_id, ways in options.items() if len(ways) == 1},
        selected_mode={
            task_id: ways[0].mode_code
            for task_id, ways in options.items()
            if len(ways) == 1 and ways[0].mode_code is not None
        },
        table=table,
        edge_mode=edge_mode,
        cross_edges=cross,
        approximated=approximated,
        infeasible_windows=infeasible,
        **_build_kernel(
            program,
            axis=axis,
            windows=windows,
            options=options,
            segments=segments,
            kernel_edges=rest,
            due=due,
            finishes=finishes,
            rows={
                key: table.units(key)
                for key in sorted({key for choice in options.values() for way in choice for key in way.books})
            },
        ),
    )


def _apply_levers(windows: dict[str, TaskWindow], levers: Adjustments) -> None:
    def label(task_id: str) -> str:
        return "edit" if task_id in levers.last_start else "scenario"

    for starts in (levers.extra_lo, levers.hold):
        for task_id, lo in starts.items():
            if task_id in windows and lo > windows[task_id].lo:
                windows[task_id].lo = lo
                windows[task_id].reasons_lo.append(label(task_id))
    for task_id, hi in levers.extra_hi.items():
        if task_id in windows and hi < windows[task_id].hi:
            windows[task_id].hi = hi
            windows[task_id].reasons_hi.append(label(task_id))
    for task_id, start in levers.last_start.items():
        if task_id in windows:
            windows[task_id].cap_start(start, "edit")


def _due_boundaries(
    program: OKRProgram,
    axis: WorkdayAxis,
    windows: dict[str, TaskWindow],
    levers: Adjustments,
    *,
    finish: bool,
) -> tuple[dict[str, int], dict[str, tuple[int, tuple[str, ...]]]]:
    """What lateness counts from: a boundary per task, and per OKR with several last works.

    The finish of an OKR that can end with one task only is a boundary of that task.
    """
    override = levers.due_override or {}
    project_of = {task.id: task.project_id for task in program.tasks}
    due = {task_id: axis.boundary_after(day) for task_id, day in own_dates(program).items()}
    due.update({key: max(0, end) + windows[key].opens for key, end in override.items() if key in windows})
    finishes: dict[str, tuple[int, tuple[str, ...]]] = {}
    for okr in okr_finishes(program):
        if okr.due is None and not finish:
            continue
        boundary = 0 if okr.due is None else axis.boundary_after(okr.due)
        ends = tuple(task_id for task_id in okr.tasks if task_id in windows and task_id not in override)
        if len(ends) == 1:
            due[ends[0]] = boundary
        elif ends:
            finishes[okr.project_id] = (boundary, ends)
    ignored = levers.ignore_due_projects
    return (
        {k: v for k, v in due.items() if k in windows and project_of[k] not in ignored},
        {k: v for k, v in finishes.items() if k not in ignored},
    )


def overfilled_by_started_work(
    tasks: dict[str, Task], left: dict[str, int], table: BookingTable
) -> list[tuple[str, Overload]]:
    """The rows of capacity that the work under way overfills by itself, and on which days.

    ``left`` is the rest of each started task in working days. It goes on from the status date and
    is not interrupted, so with one such day no plan is possible. A capacity reserve is no reason
    for it (``_spared``), and the rows of a reserve only repeat what the resource says.
    """
    loads: dict[str, list[Load]] = defaultdict(list)
    for task_id, days in left.items():
        for key, units in table.books(tasks[task_id].demands).items():
            if not key.startswith("named:"):
                loads[key].append(Load(start=0, end=days, units=units, ref=task_id))
    days = max(left.values(), default=0)
    return [
        (key, over) for key in sorted(loads) for over in overloads(loads[key], table.units(key)[:days], 0)
    ]


def _spared(
    program: OKRProgram, table: BookingTable, windows: dict[str, TaskWindow], size: int
) -> dict[str, list[int]]:
    """Row -> units on each day that a capacity reserve leaves in any case.

    It limits how much work goes on at once. It bans no task on its own, so what one task takes is
    always left; and it moves nothing that cannot move, so neither is the work under way and the
    work with a pinned or a frozen start. Such a task counts in its largest and its longest mode.
    """
    largest: dict[str, int] = defaultdict(int)
    held: dict[str, list[int]] = defaultdict(lambda: [0] * size)
    for task in program.tasks:
        window = windows.get(task.id)
        if window is None or window.duration == 0:
            continue
        days = max((mode.duration_wd for mode in task.modes), default=window.duration)
        takes: dict[str, int] = {}
        for demands in [mode.demands for mode in task.modes] or [task.demands]:
            for key, units in table.books(demands).items():
                if not key.startswith("res:"):
                    takes[key] = max(units, takes.get(key, 0))
        for key, units in takes.items():
            largest[key] = max(units, largest[key])
            for day in range(window.lo, min(size, window.lo + days)) if window.fixed else ():
                held[key][day] += units
    return {key: [max(units, day) for day in held[key]] for key, units in largest.items()}


def booking_table(
    program: OKRProgram, scale: dict[str, float], availability: dict[str, list[int]]
) -> BookingTable:
    demanded = {
        demand.skill_id
        for task in program.tasks
        if task.status is not TaskStatus.DONE
        for demand in task.all_demands()
        if demand.skill_id is not None
    }
    members: dict[str, list[str]] = {skill_id: [] for skill_id in sorted(demanded)}
    skills: dict[str, list[str]] = {}
    # One pass over the resources: looking every skill up in every resource's list costs
    # skills x resources x skills per resource, minutes on a program of thousands of skills.
    for resource in sorted(program.resources, key=lambda item: item.id):
        held = sorted(demanded.intersection(resource.skills))
        if held:
            skills[resource.id] = held
        for skill_id in held:
            members[skill_id].append(resource.id)
    reserved = {
        resource.id: reserved_units(resource.capacity_units, scale[resource.id])
        for resource in program.resources
        if scale.get(resource.id, 1.0) != 1.0
    }
    return BookingTable(availability=availability, members=members, skills=skills, reserved=reserved)


def _pooled_ways(task: Task, window: TaskWindow, table: BookingTable, largest: dict[str, int]) -> list[Way]:
    """One way per execution mode, the skill demands on their groups."""
    if window.duration == 0:
        return [Way("", None, 0, {}, {})]
    if not task.modes:
        return [Way("", None, window.duration, {}, table.books(task.demands))]
    return [
        Way(mode.code, mode.code, mode.duration_wd, {}, table.books(mode.demands))
        for mode in staffable_modes(task, largest) or task.modes
    ]


def _chainable(edge: Dependency) -> bool:
    return edge.type is DependencyType.FS and edge.lag_wd == 0 and edge.max_lag_wd is None


def _kernel_relation(edge: Dependency, windows: dict[str, TaskWindow]) -> DependencyType:
    """Map a domain link onto kernel anchors.

    A milestone (domain duration 0) is one minute of the kernel beside its boundary
    (``TaskWindow.minute``). The boundary is the END of that minute, and the START of it
    when the milestone opens its day, whichever side of it the link is drawn from.
    """

    def at_end(task_id: str, drawn_at_end: bool) -> bool:
        window = windows[task_id]
        return drawn_at_end if window.duration else not window.opens

    src_end = at_end(edge.src_task_id, anchor_is_end_src(edge.type))
    dst_end = at_end(edge.dst_task_id, anchor_is_end_dst(edge.type))
    return {
        (True, False): DependencyType.FS,
        (False, False): DependencyType.SS,
        (True, True): DependencyType.FF,
        (False, True): DependencyType.SF,
    }[(src_end, dst_end)]


def _fixed_src_value(edge: Dependency, src_fixed: tuple[int | None, int | None] | None) -> int | None:
    if src_fixed is None:
        return None
    start, end = src_fixed
    return end if anchor_is_end_src(edge.type) else start


def _apply_fixed_bound(window: TaskWindow, edge: Dependency, src_value: int) -> None:
    lower = src_value + edge.lag_wd
    if anchor_is_end_dst(edge.type):
        window.raise_end(lower, f"dep:{edge.src_task_id}")
    elif lower > window.lo:
        window.lo = lower
        window.reasons_lo.append(f"dep:{edge.src_task_id}")
    if edge.max_lag_wd is not None:
        upper = src_value + edge.max_lag_wd
        if not anchor_is_end_dst(edge.type):
            window.cap_start(upper, f"maxlag:{edge.src_task_id}")
        elif upper < window.hi:
            window.hi = upper
            window.reasons_hi.append(f"maxlag:{edge.src_task_id}")


def _base_window(
    program: OKRProgram,
    task: Task,
    axis: WorkdayAxis,
    base: int,
    counter: DayCounter,
    reference: tuple[date, date] | None,
    project_deadline: date | None,
    largest: dict[str, int],
) -> TaskWindow:
    modes = staffable_modes(task, largest) or task.modes
    duration = min(mode.duration_wd for mode in modes) if modes else task.duration_wd
    longest = max(mode.duration_wd for mode in modes) if modes else duration
    if task.status is TaskStatus.IN_PROGRESS:
        actual_start = task.actual_start or axis.days[0]
        duration = started_work_left(counter, base, actual_start, duration, task.remaining_wd)
        window = TaskWindow(
            lo=0,
            hi=duration,
            duration=duration,
            reasons_lo=["in_progress"],
            reasons_hi=["in_progress"],
            fixed=True,
        )
        if len(axis) < window.hi:
            window.hi = len(axis)
            window.reasons_hi.append("horizon")
        # Started work keeps its hard bounds: remaining work past a deadline
        # leaves the window empty, and the precheck reports it, instead of a
        # plan that the checker then rejects for the missed deadline.
        _apply_hard_finish(window, axis, task, project_deadline)
        return window
    window = TaskWindow(
        lo=int(task.closes_day),
        hi=len(axis) - task.opens_day,
        duration=duration,
        reasons_lo=["status_date"],
        reasons_hi=["horizon"],
        longest=longest,
        opens=task.opens_day,
    )
    if task.earliest_start is not None:
        bound = axis.index_on_or_after(task.earliest_start) + task.closes_day
        if bound > window.lo:
            window.lo = bound
            window.reasons_lo.append("earliest_start")
    _apply_hard_finish(window, axis, task, project_deadline)
    if reference is not None:
        # Approved dates are read the way the checker reads them, and beyond
        # the axis as well: a pin before the status date cannot be kept.
        ref_start = reference_anchor(counter, reference[0], reference[1], task.closes_day) - base
        frozen = program.freeze.freeze_until is not None and reference[0] < program.freeze.freeze_until
        if (task.pinned and program.freeze.freeze_pinned) or frozen:
            # The fixed window is the approved position inside every other
            # bound; a pin past a deadline leaves it empty (precheck).
            # The last reason of a side is the one that binds: the position itself or what it breaks.
            label = "pinned" if task.pinned else "frozen"
            window.reasons_lo.insert(len(window.reasons_lo) if ref_start >= window.lo else -1, label)
            window.lo = max(window.lo, ref_start)
            if not window.cap_start(ref_start, label):
                window.reasons_hi.insert(-1, label)
            window.fixed = True
        elif task.shift_limit_wd is not None:
            delta = task.shift_limit_wd
            if ref_start - delta > window.lo:
                window.lo = ref_start - delta
                window.reasons_lo.append("shift_limit")
            window.cap_start(ref_start + delta, "shift_limit")
    return window


def _apply_hard_finish(
    window: TaskWindow, axis: WorkdayAxis, task: Task, project_deadline: date | None
) -> None:
    for label, bound_date in (("deadline", task.hard_finish), ("project_deadline", project_deadline)):
        if bound_date is not None:
            bound = axis.boundary_after(bound_date) - window.opens
            if bound < window.hi:
                window.hi = bound
                window.reasons_hi.append(label)


def _ref_start_index(axis: WorkdayAxis, start: date, finish: date, closes_day: bool) -> int:
    """``reference_anchor`` on the axis, cut to it: the figure for shifts and stability targets.

    Inside the axis it is the anchor the windows and the checker use. Outside
    it is clamped, so started work that began on its approved date has not
    moved, and a past approved date counts as the status date.
    """
    if closes_day:
        return max(1, axis.boundary_after(finish))
    return axis.index_on_or_after(start)


def reference_index(compiled: Compiled, program: OKRProgram) -> dict[str, int]:
    """Reference start index per active task (baseline / source plan)."""
    closing = {task.id for task in program.tasks if task.closes_day}
    out: dict[str, int] = {}
    for task_id, (start, finish) in program.reference_dates().items():
        if task_id not in compiled.windows:
            continue
        out[task_id] = _ref_start_index(compiled.axis, start, finish, task_id in closing)
    return out


def largest_member_capacity(program: OKRProgram) -> dict[str, int]:
    """Skill -> the largest nominal capacity among the resources that have it."""
    out: dict[str, int] = {}
    for resource in program.resources:
        for skill in resource.skills:
            out[skill] = max(out.get(skill, 0), resource.capacity_units)
    return out


def unstaffed_demand(demands: list[Demand], largest: dict[str, int]) -> str | None:
    """Why the skill demands of one task (or mode) can never get their named person, or None.

    A task names one person per skill (``TaskPlan.bound``; the checker books
    every demand for that skill on that person), so the units it asks of a
    skill must fit the capacity of a single member: the pool total does not help.
    """
    units: dict[str, int] = defaultdict(int)
    for demand in demands:
        if demand.skill_id is not None:
            units[demand.skill_id] += demand.units
    for skill_id, needed in units.items():
        best = largest.get(skill_id, 0)
        if needed > best:
            held = f"no one with it has more than {best}" if best else "no resource has it"
            return f"skill {skill_id} needs {needed} units from one person, {held}"
    return None


def staffable_modes(task: Task, largest: dict[str, int]) -> list[ExecutionMode]:
    """Modes whose skill demands one person each can cover. The kernel chooses among these only."""
    return [mode for mode in task.modes if unstaffed_demand(mode.demands, largest) is None]


def _unstaffed_tasks(tasks: dict[str, Task], active: list[str], largest: dict[str, int]) -> list[str]:
    out: list[str] = []
    for task_id in active:
        task = tasks[task_id]
        if task.duration_wd == 0:
            continue  # no working day, so no one is bound (binding, checker)
        if task.modes:
            if not staffable_modes(task, largest):
                reasons = [unstaffed_demand(mode.demands, largest) for mode in task.modes]
                out.append(f"{task_id}: no mode can be staffed ({reasons[0]})")
            continue
        reason = unstaffed_demand(task.demands, largest)
        if reason is not None:
            out.append(f"{task_id}: {reason}")
    return out


def _segments(
    program: OKRProgram, active: list[str], native: list[Dependency], dated: set[str]
) -> tuple[list[list[str]], list[Dependency]]:
    """Maximal FS/0 same-project chains; every other active edge stays native.

    An Order has one due date, that of its last operation, so a task with a due date of its
    own (``dated``) ends its chain.
    """
    tasks = {task.id: task for task in program.tasks}
    succ: dict[str, list[Dependency]] = defaultdict(list)
    pred: dict[str, list[Dependency]] = defaultdict(list)
    for edge in native:
        succ[edge.src_task_id].append(edge)
        pred[edge.dst_task_id].append(edge)
    chain_next: dict[str, str] = {}
    chain_edges: set[int] = set()
    for edge in native:
        src, dst = edge.src_task_id, edge.dst_task_id
        if (
            _chainable(edge)
            and tasks[src].duration_wd > 0
            and tasks[dst].duration_wd > 0
            and tasks[src].project_id == tasks[dst].project_id
            and len(succ[src]) == 1
            and len(pred[dst]) == 1
            and src not in dated
        ):
            chain_next[src] = dst
            chain_edges.add(id(edge))
    chained = set(chain_next.values())
    heads = [task_id for task_id in active if task_id not in chained]
    segments: list[list[str]] = []
    for head in heads:
        chain = [head]
        while chain[-1] in chain_next:
            chain.append(chain_next[chain[-1]])
        segments.append(chain)
    covered = sum(len(chain) for chain in segments)
    if covered != len(active):
        raise ValueError("segmentation lost tasks (cyclic chain?)")
    rest = [edge for edge in native if id(edge) not in chain_edges]
    return segments, rest


def _build_kernel(
    program: OKRProgram,
    *,
    axis: WorkdayAxis,
    windows: dict[str, TaskWindow],
    options: dict[str, list[Way]],
    segments: list[list[str]],
    kernel_edges: list[Dependency],
    due: dict[str, int],
    finishes: dict[str, tuple[int, tuple[str, ...]]],
    rows: dict[str, list[int]],
) -> dict[str, Any]:
    """Operations, orders, links, resources and closures, and the maps that read them back.

    The kernel takes no modes on a machine with changeovers. A job on such a stand that can be
    done in several ways of one duration therefore sits on its stand with what all the ways
    book, and the choice between them is on a crew operation that starts and ends with it. The
    kernel books the crew for the job but not for the changeover before it: the problem is a
    relaxation there, and the caller checks the changeovers of the plan it gets.
    """
    tasks = {task.id: task for task in program.tasks}
    priority = {project.id: project.priority for project in program.projects}
    horizon = len(axis)
    origin = _origin(program.program.planning_start)
    horizon_end = origin + timedelta(minutes=horizon)
    state = State(id=sid("state", "work"), code="work")
    placement, matrix = _stand_layout(program, tasks, list(windows))
    task_op = {task_id: sid("op", task_id) for task_id in windows}
    orders: list[Order] = []
    operations: list[Operation] = []
    centers: list[WorkCenter] = []
    requirements: list[OperationAuxRequirement] = []
    crew_task: dict[UUID, str] = {}
    crew_edges: list[PrecedenceEdge] = []

    def at(index: int) -> datetime:
        return origin + timedelta(minutes=min(max(0, index), horizon))

    def lane(kind: str, key: str, group: str, due_at: datetime, weight: int = 500) -> tuple[UUID, UUID]:
        """An Order and a machine of its own for work that queues for nothing but its resources."""
        order_id, wc_id = sid("order", kind, key), sid("wc", kind, key)
        orders.append(Order(id=order_id, external_ref=f"{kind}:{key}", due_date=due_at, priority=weight))
        centers.append(WorkCenter(id=wc_id, code=f"{kind}:{key}", capability_group=group))
        return order_id, wc_id

    for chain in segments:
        last = chain[-1]
        order_id, wc_id = lane(
            "seg",
            chain[0],
            "okr",
            at(due[last]) if last in due else horizon_end,
            priority[tasks[chain[0]].project_id],
        )
        previous: UUID | None = None
        for seq, task_id in enumerate(chain):
            window, ways, op_id = windows[task_id], options[task_id], task_op[task_id]
            place = placement.get(task_id)
            durations = {way.duration for way in ways}
            shared = _shared_books(ways) if len(ways) == 1 or (place and len(durations) == 1) else {}
            start, end = window.lo, window.hi
            if window.duration == 0:
                start, end = window.minute(window.lo)[0], window.minute(window.hi)[1]
            elif len(durations) == 1:
                start, end = window.first_start(ways[0].duration), window.last_end(ways[0].duration)
            choice = [] if len(ways) == 1 else ways
            if choice and place and len(durations) == 1:
                crew_order, crew_center = lane("crew", task_id, "crew", horizon_end)
                crew_id = sid("op", "crew", task_id)
                crew_task[crew_id] = task_id
                operations.append(
                    Operation(
                        id=crew_id,
                        order_id=crew_order,
                        seq_in_order=0,
                        state_id=state.id,
                        base_duration_min=window.duration,
                        eligible_wc_ids=[crew_center],
                        earliest_start=at(start),
                        latest_finish=at(end),
                        modes=[_kernel_mode(way, shared) for way in choice],
                        domain_attributes={"crew_of": task_id},
                    )
                )
                crew_edges.append(
                    PrecedenceEdge(
                        src_op_id=op_id, dst_op_id=crew_id, type=PrecedenceType.SS, min_lag=0, max_lag=0
                    )
                )
                choice = []
            operations.append(
                Operation(
                    id=op_id,
                    order_id=order_id,
                    seq_in_order=seq,
                    state_id=sid("state", place[1]) if place else state.id,
                    base_duration_min=max(1, min(durations)),
                    eligible_wc_ids=[sid("wc", "stand", place[0]) if place else wc_id],
                    predecessor_op_id=previous,
                    earliest_start=at(start),
                    latest_finish=at(end),
                    modes=[_kernel_mode(way, {}) for way in choice],
                    domain_attributes={"task_id": task_id},
                )
            )
            requirements.extend(
                OperationAuxRequirement(
                    operation_id=op_id, aux_resource_id=sid("row", key), quantity_needed=units
                )
                for key, units in shared.items()
            )
            previous = op_id

    edges = [
        PrecedenceEdge(
            src_op_id=task_op[edge.src_task_id],
            dst_op_id=task_op[edge.dst_task_id],
            type=PrecedenceType(edge.type.value),
            min_lag=edge.lag_wd,
            max_lag=edge.max_lag_wd,
        )
        for edge in _dedupe_edges(
            [edge.model_copy(update={"type": _kernel_relation(edge, windows)}) for edge in kernel_edges]
        )
    ]
    edges.extend(crew_edges)
    okr_op: dict[UUID, tuple[str, ...]] = {}
    for project_id, (boundary, ends) in finishes.items():
        order_id, wc_id = lane("okr", project_id, "okr", at(boundary), priority[project_id])
        op_id = sid("op", "okr", project_id)
        okr_op[op_id] = ends
        operations.append(
            Operation(
                id=op_id,
                order_id=order_id,
                seq_in_order=0,
                state_id=state.id,
                base_duration_min=1,
                eligible_wc_ids=[wc_id],
                latest_finish=horizon_end,
                domain_attributes={"okr": project_id},
            )
        )
        edges.extend(
            PrecedenceEdge(src_op_id=task_op[task_id], dst_op_id=op_id, type=PrecedenceType.FF, min_lag=0)
            for task_id in ends
        )
    bounded = [
        task_id
        for task_id, window in windows.items()
        if len({way.duration for way in options[task_id]}) > 1
        and (window.latest_start is not None or window.earliest_end is not None)
    ]
    if bounded:
        order_id, wc_id = lane("bound", "status_date", "bound", at(1))
        anchor = sid("op", "status_date")
        operations.append(
            Operation(
                id=anchor,
                order_id=order_id,
                seq_in_order=0,
                state_id=state.id,
                base_duration_min=1,
                eligible_wc_ids=[wc_id],
                earliest_start=origin,
                latest_finish=at(1),
                domain_attributes={"bound": "status_date"},
            )
        )
        edges.extend(_mode_window_edges(windows, bounded, task_op, anchor))
    stand_states, setup_entries = _stand_kernel(placement, matrix)
    pools = {key: max(1, *days) for key, days in rows.items()}
    kinds = {resource.id: resource.kind.value.lower() for resource in program.resources}
    problem = ScheduleProblem(
        states=[state, *stand_states],
        orders=orders,
        operations=operations,
        work_centers=[*centers, *_stand_centers(placement)],
        setup_matrix=setup_entries,
        auxiliary_resources=[
            AuxiliaryResource(
                id=sid("row", key),
                code=key,
                resource_type=kinds.get(key.partition(":")[2], "group")
                if not key.startswith("skill:")
                else "skill_pool",
                pool_size=pool,
            )
            for key, pool in pools.items()
        ],
        aux_requirements=requirements,
        precedence_edges=edges,
        planning_horizon_start=origin,
        planning_horizon_end=horizon_end,
    )
    return {
        "problem": problem,
        "closures": _closures(rows, pools, origin, horizon_end, state.id),
        "rows": rows,
        "op_task": {op: task for task, op in task_op.items()},
        "crew_task": crew_task,
        "okr_op": okr_op,
        "stand_task": placement,
        "changeover_wd": matrix,
    }


def _shared_books(ways: list[Way]) -> dict[str, int]:
    """What the task books whichever of its ways is picked."""
    first, *others = ways
    return {
        key: units
        for key in first.books
        if (units := min([first.books[key], *(way.books.get(key, 0) for way in others)])) > 0
    }


def _kernel_mode(way: Way, shared: dict[str, int]) -> KernelMode:
    """The way as a kernel mode, less what the operation of the task books already (``shared``)."""
    return KernelMode(
        code=way.code,
        duration_min=way.duration,
        requirements=[
            KernelDemand(aux_resource_id=sid("row", key), quantity_needed=units - shared.get(key, 0))
            for key, units in way.books.items()
            if units > shared.get(key, 0)
        ],
    )


def _closures(
    rows: dict[str, list[int]],
    pools: dict[str, int],
    origin: datetime,
    horizon_end: datetime,
    state_id: UUID,
) -> Closures:
    """The units each row lacks of its pool, day by day, as fixed bookings."""
    lost: dict[tuple[int, int], list[tuple[str, int]]] = defaultdict(list)
    for key, days in rows.items():
        for start, end, units in _runs([pools[key] - free for free in days]):
            lost[(start, end)].append((key, units))
    closed = Closures()
    for (start, end), taken in sorted(lost.items()):
        name = f"closed:{start}-{end}"
        order_id, wc_id, op_id = (sid(kind, name) for kind in ("order", "wc", "op"))
        first, after = origin + timedelta(minutes=start), origin + timedelta(minutes=end)
        closed.orders.append(Order(id=order_id, external_ref=name, due_date=horizon_end))
        closed.centers.append(WorkCenter(id=wc_id, code=name, capability_group="closed"))
        closed.operations.append(
            Operation(
                id=op_id,
                order_id=order_id,
                seq_in_order=0,
                state_id=state_id,
                base_duration_min=end - start,
                eligible_wc_ids=[wc_id],
                earliest_start=first,
                latest_finish=after,
                domain_attributes={"closed": name},
            )
        )
        closed.requirements.extend(
            OperationAuxRequirement(
                operation_id=op_id, aux_resource_id=sid("row", key), quantity_needed=units
            )
            for key, units in taken
        )
        closed.assignments.append(
            Assignment(operation_id=op_id, work_center_id=wc_id, start_time=first, end_time=after)
        )
    return closed


def _mode_window_edges(
    windows: dict[str, TaskWindow], bounded: list[str], task_op: dict[str, UUID], anchor: UUID
) -> list[PrecedenceEdge]:
    """``latest_start`` and ``earliest_end`` as links from a fixed operation at the status date.

    The kernel bounds the start from below and the end from above; the other two
    bounds follow from those only when a task has one duration.
    """
    edges: list[PrecedenceEdge] = []
    for task_id in bounded:
        window = windows[task_id]
        if window.latest_start is not None:
            edges.append(
                PrecedenceEdge(
                    src_op_id=anchor,
                    dst_op_id=task_op[task_id],
                    type=PrecedenceType.SS,
                    min_lag=0,
                    max_lag=max(0, window.latest_start),
                )
            )
        if window.earliest_end is not None:
            edges.append(
                PrecedenceEdge(
                    src_op_id=anchor,
                    dst_op_id=task_op[task_id],
                    type=PrecedenceType.SF,
                    min_lag=max(0, window.earliest_end),
                )
            )
    return edges


def _dedupe_edges(edges: list[Dependency]) -> list[Dependency]:
    """The kernel forbids duplicate (src, dst, type); keep the tightest bounds."""
    merged: dict[tuple[str, str, DependencyType], Dependency] = {}
    for edge in edges:
        key = (edge.src_task_id, edge.dst_task_id, edge.type)
        current = merged.get(key)
        if current is None:
            merged[key] = edge
            continue
        max_lags = [lag for lag in (current.max_lag_wd, edge.max_lag_wd) if lag is not None]
        merged[key] = current.model_copy(
            update={
                "lag_wd": max(current.lag_wd, edge.lag_wd),
                "max_lag_wd": min(max_lags) if max_lags else None,
            }
        )
    return list(merged.values())


def daily_availability(
    program: OKRProgram, axis: WorkdayAxis, counter: DayCounter, base: int
) -> dict[str, list[int]]:
    """Available units per resource and axis day (exceptions + own calendar)."""
    out: dict[str, list[int]] = {}
    for resource in program.resources:
        days = [resource.capacity_units] * len(axis)
        own = resource_calendar(program, resource.id)
        if own is not None:
            for index, day in enumerate(axis.days):
                if not own.is_workday(day):
                    days[index] = 0
        out[resource.id] = days
    for row in program.capacity_exceptions:
        days = out[row.resource_id]
        first = axis.index_on_or_after(row.start)
        last = axis.boundary_after(row.end)
        for index in range(first, last):
            days[index] = min(days[index], row.units_available)
    return out


def _stand_layout(
    program: OKRProgram, tasks: dict[str, Task], active: list[str]
) -> tuple[dict[str, tuple[str, str]], dict[tuple[str, str, str], int]]:
    """Tasks that sit on a stand with a changeover matrix, and that matrix in working days."""
    if not program.changeovers:
        return {}, {}
    stands = {row.resource_id for row in program.changeovers}
    named = {row.id: row for row in program.stand_states}
    placement: dict[str, tuple[str, str]] = {}
    for task_id in active:
        task = tasks[task_id]
        if task.stand_state_id is None or task.duration_wd == 0:
            continue  # a task of zero duration takes no stand
        state = named.get(task.stand_state_id)
        if state is None or state.resource_id not in stands:
            continue
        placement[task_id] = (state.resource_id, state.id)
    matrix = {
        (row.resource_id, row.from_state_id, row.to_state_id): row.duration_wd for row in program.changeovers
    }
    return placement, matrix


def changeover_leads(compiled: Compiled, positions: dict[str, tuple[int, int]]) -> dict[str, int]:
    """Working days of changeover right before each job on a changeover stand.

    The kernel runs such a stand as one machine and books every resource of a
    job over ``[start - changeover, end)``: the changeover from the state of the
    job before it on that stand. A job with no job before it, or after one that
    needs no changeover, has none and is left out.
    """
    jobs: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for task_id, (resource_id, _state) in compiled.stand_task.items():
        span = positions.get(task_id)
        if span is not None and span[1] > span[0]:
            jobs[resource_id].append((span[0], task_id))
    leads: dict[str, int] = {}
    for resource_id, sequence in jobs.items():
        sequence.sort()
        for (_start, previous), (_next, task_id) in zip(sequence, sequence[1:], strict=False):
            states = (compiled.stand_task[previous][1], compiled.stand_task[task_id][1])
            gap = compiled.changeover_wd.get((resource_id, *states), 0)
            if gap > 0:
                leads[task_id] = gap
    return leads


def _stand_centers(placement: dict[str, tuple[str, str]]) -> list[WorkCenter]:
    return [
        WorkCenter(id=sid("wc", "stand", resource_id), code=f"stand:{resource_id}", capability_group="stand")
        for resource_id in sorted({resource_id for resource_id, _state in placement.values()})
    ]


def _stand_kernel(
    placement: dict[str, tuple[str, str]], matrix: dict[tuple[str, str, str], int]
) -> tuple[list[State], list[SetupEntry]]:
    keys = {state for _resource, state in placement.values()}
    for _resource, src, dst in matrix:
        keys.add(src)
        keys.add(dst)
    states = [State(id=sid("state", key), code=key) for key in sorted(keys)]
    stands = {resource_id for resource_id, _state in placement.values()}
    entries = [
        SetupEntry(
            work_center_id=sid("wc", "stand", resource_id),
            from_state_id=sid("state", src),
            to_state_id=sid("state", dst),
            setup_minutes=minutes,
        )
        for (resource_id, src, dst), minutes in sorted(matrix.items())
        if resource_id in stands
    ]
    return states, entries


# Ways to staff one task, and all tasks together, past which the choice of people is not put in
# the kernel problem: each way is an optional interval on every resource it books.
MAX_WAYS_PER_TASK = 200
MAX_WAYS = 20_000


def staffed_ways(program: OKRProgram, compiled: Compiled) -> dict[str, list[Way]] | None:
    """Every way to staff the open tasks that ask for skills, or None when there are too many.

    A way is an execution mode of the task (when it has them) with one qualified
    person per skill, all demands of the task on one person together within that
    person's capacity: the rule of ``binding`` and of the checker. An empty list
    is a task that no choice of people covers.
    """
    capacity = {resource.id: resource.capacity_units for resource in program.resources}
    tasks = {task.id: task for task in program.tasks}
    out: dict[str, list[Way]] = {}
    total = 0
    for task_id in compiled.active:
        task, window = tasks[task_id], compiled.windows[task_id]
        if window.duration == 0 or not any(demand.skill_id for demand in task.all_demands()):
            continue
        done_as: list[tuple[str | None, int, list[Demand]]] = (
            [(mode.code, mode.duration_wd, list(mode.demands)) for mode in task.modes]
            if task.modes
            else [(None, window.duration, list(task.demands))]
        )
        ways: list[Way] = []
        for mode_code, duration, demands in done_as:
            skills = sorted({demand.skill_id for demand in demands if demand.skill_id is not None})
            pools = [compiled.table.members.get(skill, []) for skill in skills]
            size = 1
            for pool in pools:
                size *= len(pool)
            if size > MAX_WAYS_PER_TASK:
                return None
            for picked in product(*pools):
                people = dict(zip(skills, picked, strict=True))
                books = compiled.table.books(demands, people)
                if all(books.get(f"res:{person}", 0) <= capacity[person] for person in picked):
                    ways.append(Way(f"staff.{len(ways)}", mode_code, duration, people, books))
        total += len(ways)
        if len(ways) > MAX_WAYS_PER_TASK or total > MAX_WAYS:
            return None
        out[task_id] = ways
    return out


def named_ways(
    program: OKRProgram,
    compiled: Compiled,
    people: dict[str, dict[str, str]],
    modes: dict[str, str],
) -> dict[str, list[Way]]:
    """One way per task that has a choice: the people named for its skills, the mode picked for it."""
    out: dict[str, list[Way]] = {}
    for task in program.tasks:
        window = compiled.windows.get(task.id)
        named = people.get(task.id, {})
        if window is None or window.duration == 0 or not (task.modes or named):
            continue
        mode = next((item for item in task.modes if item.code == modes.get(task.id)), None)
        if task.modes and mode is None:
            continue
        demands = list(mode.demands) if mode is not None else list(task.demands)
        out[task.id] = [
            Way(
                "named",
                mode.code if mode is not None else None,
                mode.duration_wd if mode is not None else window.duration,
                {skill: person for skill, person in named.items() if skill in {d.skill_id for d in demands}},
                compiled.table.books(demands, named),
            )
        ]
    return out


def _runs(lost: list[int]) -> list[tuple[int, int, int]]:
    """Maximal runs of equal positive lost units: ``(start, end, units)``."""
    out: list[tuple[int, int, int]] = []
    index = 0
    while index < len(lost):
        units = lost[index]
        if units <= 0:
            index += 1
            continue
        end = index
        while end < len(lost) and lost[end] == units:
            end += 1
        out.append((index, end, units))
        index = end
    return out
