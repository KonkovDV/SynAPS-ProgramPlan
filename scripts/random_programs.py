"""Random small R&D programmes that use every feature of the model at once.

A programme written by hand tests what its author thought of. These mix the features the way
no author does: people and stands with outages and calendars of their own, skills, execution
modes, stands with changeovers, started and finished work, approved, fixed and limited dates,
links of all four kinds with lags and maximum lags. The same seed gives the same programme.

Used by ``build_page_edits.py`` and by the tests that compare the parts of the product that must
agree on one plan: the solver, the independent check, the reasons, the risk run and the page.
"""

from __future__ import annotations

import random
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from synaps_programplan.calendar import WorkCalendar
from synaps_programplan.model import (
    Calendar,
    CalendarBase,
    CapacityException,
    Changeover,
    Demand,
    Dependency,
    DependencyType,
    ExceptionReason,
    ExecutionMode,
    OKRProgram,
    Program,
    Project,
    Resource,
    ResourceKind,
    Skill,
    StandState,
    Task,
    TaskKind,
    TaskStatus,
)

START = date(2026, 10, 5)  # Monday
HISTORY_DAYS = 30


def _day(days: int) -> date:
    return START + timedelta(days=days)


def _workday(calendar: Calendar, start: date, steps: int) -> date:
    """The working day ``steps`` working days after (before, when negative) ``start``."""
    work = WorkCalendar.from_model(calendar)
    step = 1 if steps >= 0 else -1
    day, left = start, abs(steps)
    while True:
        if work.is_workday(day):
            if left == 0:
                return day
            left -= 1
        day += timedelta(days=step)


@dataclass
class _Draw:
    """One programme being drawn. ``force`` fixes a feature on or off; every draw is still made,
    so forcing one feature leaves the others of that seed as they were."""

    rng: random.Random
    force: dict[str, Any]
    calendar: Calendar
    calendars: list[Calendar] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)
    stands: list[str] = field(default_factory=list)
    people: list[str] = field(default_factory=list)
    resources: list[Resource] = field(default_factory=list)
    states: list[StandState] = field(default_factory=list)
    changeovers: list[Changeover] = field(default_factory=list)

    def on(self, name: str, share: float) -> bool:
        drawn = self.rng.random() < share
        return bool(self.force.get(name, drawn))


def random_program(seed: int, *, horizon_days: int = 330, events: bool = False, **force: Any) -> OKRProgram:
    """The programme of ``seed``. Raises ``ValueError`` when the draw breaks a rule of the model.

    ``events``: more milestones, on the morning of their day as well as at its end, and finished ones.
    """
    # The order of the draws is part of the contract: a seed named in a test must keep its programme.
    rng = random.Random(seed)
    five = CalendarBase.FIVE_DAY
    base = rng.choice([five, five, CalendarBase.RU_PRODUCTION, CalendarBase.SEVEN_DAY])
    draw = _Draw(rng, force, Calendar(id="cal", base=base))
    draw.calendars.append(draw.calendar)
    if draw.on("own_calendar", 0.15):
        holidays = [_day(1), _day(2), _day(8)]
        draw.calendars.append(Calendar(id="own", base=five, extra_holidays=holidays))
    projects = _projects(draw)
    _resources(draw)
    _changeovers(draw)
    count = rng.randint(3, 8)
    count = int(force.get("tasks", count))
    exceptions = _outages(draw)
    tasks = _tasks(draw, projects, count)
    if events:
        # Drawn apart from the rest, so the other features of the seed stay as they were.
        tasks = [_event(random.Random(f"{seed}:{task.id}"), draw.calendar, task) for task in tasks]
    return OKRProgram(
        program=Program(
            id="random",
            name=f"Случайная программа {seed}",
            calendar_id="cal",
            horizon_start=START - timedelta(days=HISTORY_DAYS),
            horizon_end=_day(horizon_days),
            status_date=START,
        ),
        calendars=draw.calendars,
        projects=projects,
        tasks=tasks,
        dependencies=_links(draw, count),
        resources=draw.resources,
        skills=[Skill(id=s, code=s, name=s) for s in draw.skills],
        stand_states=draw.states,
        changeovers=draw.changeovers,
        capacity_exceptions=exceptions,
    )


def _projects(draw: _Draw) -> list[Project]:
    rng = draw.rng
    out: list[Project] = []
    for index in range(rng.randint(1, 3)):
        priority = rng.choice([500, 500, 700])
        due = _day(rng.randint(5, 60)) if draw.on("project_due", 0.3) else None
        deadline = _day(rng.randint(60, 200)) if draw.on("project_deadline", 0.15) else None
        out.append(
            Project(
                id=f"p{index}",
                code=f"P{index}",
                name=f"P{index}",
                priority=priority,
                due_date=due,
                deadline=deadline,
            )
        )
    return out


def _resources(draw: _Draw) -> None:
    rng = draw.rng
    draw.skills = [f"s{i}" for i in range(rng.randint(1, 3))]
    for index in range(rng.randint(1, 2)):
        draw.stands.append(f"st{index}")
        draw.resources.append(
            Resource(
                id=f"st{index}",
                kind=ResourceKind.STAND,
                code=f"ST{index}",
                name=f"st{index}",
                capacity_units=rng.choice([1, 1, 2]),
            )
        )
    crew = rng.randint(2, 4)
    for index in range(int(draw.force.get("people", crew))):
        draw.people.append(f"h{index}")
        units = rng.choice([10, 10, 8])
        skills = sorted(rng.sample(draw.skills, rng.randint(1, len(draw.skills))))
        own = "own" if len(draw.calendars) > 1 and rng.random() < 0.4 else None
        draw.resources.append(
            Resource(
                id=f"h{index}",
                kind=ResourceKind.PERSON,
                code=f"H{index}",
                name=f"h{index}",
                capacity_units=units,
                skills=skills,
                calendar_id=own,
            )
        )


def _changeovers(draw: _Draw) -> None:
    """States and changeovers of the stand ``st0``. A draw without a single changeover has no states."""
    rng = draw.rng
    if not draw.on("changeover", 0.35):
        return
    states = [StandState(id=f"q{i}", resource_id="st0", code=f"q{i}") for i in range(rng.randint(2, 3))]
    for left in states:
        for right in states:
            if left.id != right.id and rng.random() < 0.85:
                draw.changeovers.append(
                    Changeover(
                        resource_id="st0",
                        from_state_id=left.id,
                        to_state_id=right.id,
                        duration_wd=rng.randint(0, 3),
                    )
                )
    if draw.changeovers:
        draw.states = states


def _outages(draw: _Draw) -> list[CapacityException]:
    rng = draw.rng
    out: list[CapacityException] = []
    if not draw.on("exceptions", 0.5):
        return out
    for _ in range(rng.randint(1, 3)):
        resource = rng.choice(draw.resources)
        start = _day(rng.randint(0, 30))
        out.append(
            CapacityException(
                resource_id=resource.id,
                start=start,
                end=start + timedelta(days=rng.randint(0, 9)),
                units_available=rng.choice([0, 0, resource.capacity_units // 2]),
                reason=rng.choice(list(ExceptionReason)),
            )
        )
    return out


def _demands(draw: _Draw) -> list[Demand]:
    """A stand half of the time, and up to two needs of people: a named person or a skill.

    A need is dropped when no single resource could hold it together with the ones before it.
    """
    rng = draw.rng
    units = {resource.id: resource.capacity_units for resource in draw.resources}
    held = {
        skill: max([r.capacity_units for r in draw.resources if skill in r.skills], default=0)
        for skill in draw.skills
    }
    drawn: list[Demand] = []
    if rng.random() < 0.5:
        free = [s for s in draw.stands if not (draw.changeovers and s == "st0")]
        drawn.append(Demand(resource_id=rng.choice(free or draw.stands), units=1))
    for _ in range(rng.randint(0, 2)):
        if rng.random() < 0.5:
            person = rng.choice(draw.people)
            drawn.append(Demand(resource_id=person, units=rng.randint(2, min(10, units[person]))))
        else:
            skill = rng.choice(draw.skills)
            if held[skill]:
                drawn.append(Demand(skill_id=skill, units=rng.randint(2, held[skill])))
    taken: Counter[str] = Counter()
    out: list[Demand] = []
    for demand in drawn:
        key = demand.resource_id or f"~{demand.skill_id}"
        most = units[demand.resource_id] if demand.resource_id else held[demand.skill_id or ""]
        if taken[key] + demand.units <= most:
            taken[key] += demand.units
            out.append(demand)
    return out


def _tasks(draw: _Draw, projects: list[Project], count: int) -> list[Task]:
    started = draw.on("statuses", 0.35)
    approved = draw.on("refs", 0.5)
    return [_task(draw, index, projects, started, approved) for index in range(count)]


def _task(draw: _Draw, index: int, projects: list[Project], started: bool, approved: bool) -> Task:
    rng = draw.rng
    fields: dict[str, Any] = {}
    duration = rng.choice([0, 1, 1, 2, 3, 4, 5, 6])
    project = rng.choice(projects).id
    kind = TaskKind.MILESTONE if duration == 0 else TaskKind.WORK
    demands = _demands(draw) if duration else []
    if draw.states and duration > 0 and rng.random() < 0.6:
        demands = [d for d in demands if d.resource_id not in draw.stands]
        demands.append(Demand(resource_id="st0", units=1))
        fields["stand_state_id"] = rng.choice(draw.states).id
    elif draw.states:
        demands = [d for d in demands if d.resource_id != "st0"]
    status = TaskStatus.PLANNED
    if started and duration > 0 and rng.random() < 0.35:
        status = _history(draw, duration, fields)
    elif duration > 0 and "stand_state_id" not in fields and draw.on("modes", 0.12):
        fields["modes"] = _modes(draw, duration)
        demands, duration = [], fields["modes"][0].duration_wd
    if status is TaskStatus.PLANNED:
        if rng.random() < 0.12:
            fields["earliest_start"] = _day(rng.randint(0, 20))
        if rng.random() < 0.2:
            fields["due_date"] = _day(rng.randint(1, 40))
        if draw.on("deadlines", 0.1):
            fields["deadline"] = _day(rng.randint(20, 90))
    if approved and rng.random() < 0.7:
        _approved_dates(draw, status, duration, fields)
    return Task(
        id=f"t{index}",
        project_id=project,
        name=f"t{index}",
        duration_wd=duration,
        kind=kind,
        demands=demands,
        status=status,
        **fields,
    )


def _event(rng: random.Random, calendar: Calendar, task: Task) -> Task:
    """The task, now and then a milestone instead of the work; half of the milestones open their day."""
    fields = task.model_dump()
    simple = task.status is TaskStatus.PLANNED and not task.modes and task.stand_state_id is None
    if task.duration_wd and not (simple and rng.random() < 0.3):
        return task
    kind = rng.choice([TaskKind.MILESTONE, TaskKind.START_MILESTONE])
    fields.update(duration_wd=0, kind=kind, demands=[], planned_finish=task.planned_start)
    if rng.random() < 0.15:
        day = _workday(calendar, START, -rng.randint(1, 12))
        fields.update(status=TaskStatus.DONE, actual_start=day, actual_finish=day)
        fields.update(pinned=False, shift_limit_wd=None)
    return Task(**fields)


def _history(draw: _Draw, duration: int, fields: dict[str, Any]) -> TaskStatus:
    rng = draw.rng
    if rng.random() < 0.5:
        start = _workday(draw.calendar, START, -rng.randint(4, 12))
        finish = _workday(draw.calendar, start, duration - 1)
        if finish >= START:
            return TaskStatus.PLANNED
        fields.update(actual_start=start, actual_finish=finish)
        return TaskStatus.DONE
    fields["actual_start"] = _workday(draw.calendar, START, -rng.randint(0, 5))
    if rng.random() < 0.5:
        fields["remaining_wd"] = rng.randint(1, 5)
    return TaskStatus.IN_PROGRESS


def _modes(draw: _Draw, duration: int) -> list[ExecutionMode]:
    """A faster and a slower way of the same work, each with needs of its own."""
    out: list[ExecutionMode] = []
    for code, days in (("fast", max(1, duration - 1)), ("slow", duration + 1)):
        demands = [d for d in _demands(draw) if not (draw.states and d.resource_id == "st0")]
        out.append(ExecutionMode(code=code, duration_wd=days, demands=demands))
    return out


def _approved_dates(draw: _Draw, status: TaskStatus, duration: int, fields: dict[str, Any]) -> None:
    rng = draw.rng
    if status is TaskStatus.PLANNED:
        start = _workday(draw.calendar, START, rng.randint(0, 20))
    else:
        start = fields["actual_start"]
    finish = _workday(draw.calendar, start, max(0, duration - 1))
    fields.update(planned_start=start, planned_finish=finish)
    if status is TaskStatus.PLANNED:
        held = rng.random()
        if held < 0.08:
            fields["pinned"] = True
        elif held < 0.2:
            fields["shift_limit_wd"] = rng.randint(3, 30)


def _links(draw: _Draw, count: int) -> list[Dependency]:
    """Links only from an earlier task to a later one, so they never form a cycle."""
    rng = draw.rng
    out: list[Dependency] = []
    for right in range(1, count):
        for left in rng.sample(range(right), min(right, rng.choice([0, 1, 1, 2]))):
            kind = rng.choice(["FS"] * 6 + ["SS", "FF", "SF"])
            lag = rng.choice([0, 0, 0, 1, 2, -1])
            most = lag + rng.randint(0, 6) if draw.on("max_lag", 0.08) else None
            out.append(
                Dependency(
                    src_task_id=f"t{left}",
                    dst_task_id=f"t{right}",
                    type=DependencyType(kind),
                    lag_wd=lag,
                    max_lag_wd=most,
                    hard=rng.random() > 0.05,
                )
            )
    return out
