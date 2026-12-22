"""Measures: what may be done to reach a date, each at its price.

A measure gives a plan more room and takes nothing away: more units of a resource for some months,
one more person, a shorter way to do some work, a later date for another OKR. So a plan that stands
under some measures stands under more of them, and the proofs of ``price`` rest on that. The prices
are the user's own; here they are only added up.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from datetime import date, timedelta
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from synaps_programplan.model import FTE_UNITS, OKRProgram, Resource, ResourceKind, Task, TaskStatus
from synaps_programplan.wording import said_amount

MEASURES_SCHEMA = "SynAPS-ProgramPlan.measures.v1"
# The mode of a task that measures speed up, done the way the program has it.
AS_IT_IS = "as-it-is"
# Every fork of a proof asks about each measure a few times (``price``).
MAX_MEASURES = 60


class _Measure(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(max_length=24, pattern=r"^[A-Za-z0-9_.-]+$")
    name: str = Field(min_length=1, max_length=200)
    cost: int = Field(ge=0, le=10**12)
    # Calendar days from the decision to the first day the measure works: a lease, a hiring, a contract.
    lead_days: int = Field(default=0, ge=0, le=3_650)


class _Window(_Measure):
    """In force on the days from ``start`` to ``end``, both included; open sides reach the horizon."""

    start: date | None = None
    end: date | None = None

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.start is not None and self.end is not None and self.end < self.start:
            raise ValueError(f"measure {self.id}: end must not precede start")
        return self

    def covers(self, day: date) -> bool:
        return (self.start is None or self.start <= day) and (self.end is None or day <= self.end)


class MoreUnits(_Window):
    """More units of a resource the program has: a second stand, a second shift of it."""

    kind: Literal["units"]
    resource_id: str
    units: int = Field(ge=1, le=100_000)
    # A second shift stops when its stand is under repair; a second stand works through that.
    same_absences: bool = False


class OneMore(_Window):
    """One more person or group with these skills. Units are tenths of a full-time rate."""

    kind: Literal["person"]
    skills: list[str] = Field(min_length=1)
    units: int = Field(default=FTE_UNITS, ge=1, le=100_000)


class Faster(_Measure):
    """Work not yet started may be done in ``percent`` fewer days, rounded up to whole days.

    The work is the tasks that fit every list given: these tasks, of these OKRs, on these stages,
    that ask for one of these skills. Two such measures on one task do not add up: one of them is used.
    """

    kind: Literal["faster"]
    percent: int = Field(ge=1, le=99)
    tasks: list[str] = Field(default_factory=list)
    projects: list[str] = Field(default_factory=list)
    stages: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _names_work(self) -> Self:
        if not (self.tasks or self.projects or self.stages or self.skills):
            raise ValueError(f"measure {self.id} names no work: give tasks, projects, stages or skills")
        return self

    def speeds_up(self, task: Task) -> bool:
        # A stand state and execution modes do not go together in the program (``model._stand_issues``).
        if task.status is not TaskStatus.PLANNED or task.duration_wd < 1 or task.stand_state_id is not None:
            return False
        asked = {demand.skill_id for demand in task.all_demands()}
        return (
            (not self.tasks or task.id in self.tasks)
            and (not self.projects or task.project_id in self.projects)
            and (not self.stages or task.okr_stage in self.stages)
            and (not self.skills or not asked.isdisjoint(self.skills))
        )

    def days(self, planned: int) -> int:
        return max(1, -(-planned * (100 - self.percent) // 100))


class Later(_Measure):
    """Another OKR may finish by this later date: agreed with its customer, at this price."""

    kind: Literal["later"]
    project_id: str
    until: date


Measure = Annotated[MoreUnits | OneMore | Faster | Later, Field(discriminator="kind")]


class MeasureList(BaseModel):
    """The file of measures a person writes."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["SynAPS-ProgramPlan.measures.v1"] = "SynAPS-ProgramPlan.measures.v1"
    currency: str = Field(default="ед.", max_length=40)
    measures: list[Measure] = Field(min_length=1, max_length=MAX_MEASURES)

    @model_validator(mode="after")
    def _unique(self) -> Self:
        seen: set[str] = set()
        for measure in self.measures:
            if measure.id in seen:
                raise ValueError(f"duplicate measure id {measure.id}")
            seen.add(measure.id)
        return self


def check_measures(program: OKRProgram, measures: Iterable[Measure]) -> None:
    """Refuse a measure that names what the program lacks or that would change nothing."""
    resources = {row.id: row for row in program.resources}
    skills = {row.id for row in program.skills}
    projects = {row.id for row in program.projects}
    tasks = {row.id for row in program.tasks}
    articles = {row.resource_id for row in program.articles}
    stands = {row.resource_id for row in program.changeovers}
    for measure in measures:
        where = f"measure {measure.id}"
        if isinstance(measure, MoreUnits):
            if measure.resource_id not in resources:
                raise ValueError(f"{where}: unknown resource {measure.resource_id}")
            if measure.resource_id in articles:
                raise ValueError(f"{where}: {measure.resource_id} is a test article, there is one of it")
            if measure.resource_id in stands:
                raise ValueError(
                    f"{where}: {measure.resource_id} has changeovers and runs one job at a time, "
                    "so a second one is a stand of its own: add it to the program"
                )
        elif isinstance(measure, OneMore):
            unknown = sorted(set(measure.skills) - skills)
            if unknown:
                raise ValueError(f"{where}: unknown skills {unknown}")
            if measure.id in resources:
                raise ValueError(f"{where}: the program has a resource with this id")
        elif isinstance(measure, Later):
            if measure.project_id not in projects:
                raise ValueError(f"{where}: unknown project {measure.project_id}")
        else:
            unknown = sorted({*(set(measure.tasks) - tasks), *(set(measure.projects) - projects)})
            unknown += sorted(set(measure.skills) - skills)
            if unknown:
                raise ValueError(f"{where}: unknown tasks, projects or skills {unknown[:5]}")
            if not any(measure.speeds_up(task) for task in program.tasks):
                raise ValueError(f"{where} speeds up no work: none that fits it is still to be started")


def with_measures(program: OKRProgram, taken: Sequence[Measure]) -> OKRProgram:
    """The program with these measures in force. Without measures it is the program itself."""
    if not taken:
        return program
    data = program.model_dump()
    for resource in data["resources"]:
        added = [row for row in taken if isinstance(row, MoreUnits) and row.resource_id == resource["id"]]
        if added:
            _add_units(data, resource, added, program)
    for measure in taken:
        if isinstance(measure, OneMore):
            _add_person(data, measure, program)
    faster = [measure for measure in taken if isinstance(measure, Faster)]
    for task, row in zip(program.tasks, data["tasks"], strict=True):
        ways = _faster_ways(task, [measure for measure in faster if measure.speeds_up(task)])
        if ways:
            row["modes"], row["demands"] = ways, []
            row["duration_wd"] = min(way["duration_wd"] for way in ways)
    for measure in taken:
        if isinstance(measure, Later):
            _move_date(data, measure)
    return OKRProgram.model_validate(data)


def _add_units(
    data: dict[str, Any], resource: dict[str, Any], added: list[MoreUnits], program: OKRProgram
) -> None:
    """The units of each day as they were, plus those of the measures in force on it."""
    first, last, day = program.program.horizon_start, program.program.horizon_end, timedelta(days=1)
    own = [row for row in data["capacity_exceptions"] if row["resource_id"] == resource["id"]]
    data["capacity_exceptions"] = [
        row for row in data["capacity_exceptions"] if row["resource_id"] != resource["id"]
    ]
    spans = [(row["start"], row["end"]) for row in own]
    spans += [(row.start or first, row.end or last) for row in added]
    edges = {first, *(start for start, _end in spans), *(end + day for _start, end in spans)}
    starts = sorted(edge for edge in edges if first <= edge <= last)
    base = resource["capacity_units"]
    resource["capacity_units"] = most = base + sum(row.units for row in added)
    for start, end in zip(starts, [*(edge - day for edge in starts[1:]), last], strict=True):
        absent = [row for row in own if row["start"] <= start <= row["end"]]
        left = min([base, *(row["units_available"] for row in absent)])
        works = [row for row in added if row.covers(start) and not (row.same_absences and left < base)]
        units = left + sum(row.units for row in works)
        if units < most:
            reason = min(absent, key=lambda row: row["units_available"])["reason"] if absent else "OTHER"
            data["capacity_exceptions"].append(
                {
                    "resource_id": resource["id"],
                    "start": start,
                    "end": end,
                    "units_available": units,
                    "reason": reason,
                }
            )


def _add_person(data: dict[str, Any], measure: OneMore, program: OKRProgram) -> None:
    kind = ResourceKind.PERSON if measure.units <= FTE_UNITS else ResourceKind.GROUP
    data["resources"].append(
        {
            "id": measure.id,
            "kind": kind,
            "code": measure.id,
            "name": measure.name,
            "capacity_units": measure.units,
            "skills": sorted(set(measure.skills)),
        }
    )
    first, last, day = program.program.horizon_start, program.program.horizon_end, timedelta(days=1)
    away = []
    if measure.start is not None and measure.start > first:
        away.append((first, min(last, measure.start - day)))
    if measure.end is not None and measure.end < last:
        away.append((max(first, measure.end + day), last))
    data["capacity_exceptions"] += [
        {"resource_id": measure.id, "start": start, "end": end, "units_available": 0} for start, end in away
    ]


def _faster_ways(task: Task, faster: list[Faster]) -> list[dict[str, Any]]:
    """Every way to do the task: those it has, and a shorter one per measure. Empty when none is shorter."""
    if task.modes:
        own = [(mode.code, mode.duration_wd, mode.demands) for mode in task.modes]
    else:
        own = [(AS_IT_IS, task.duration_wd, task.demands)]
    shorter = [
        (f"{measure.id}:{index}", measure.days(days), demands)
        for measure in faster
        for index, (_code, days, demands) in enumerate(own, start=1)
        if measure.days(days) < days
    ]
    if not shorter:
        return []
    return [
        {"code": code, "duration_wd": days, "demands": [demand.model_dump() for demand in demands]}
        for code, days, demands in [*own, *shorter]
    ]


def _move_date(data: dict[str, Any], measure: Later) -> None:
    for row in data["projects"]:
        if row["id"] == measure.project_id:
            for field in ("due_date", "deadline"):
                if row[field] is not None:
                    row[field] = max(row[field], measure.until)


def way_of(measure: Measure, mode_code: str | None) -> bool:
    """Did a plan do this task the faster way the measure pays for?"""
    return isinstance(measure, Faster) and (mode_code or "").startswith(f"{measure.id}:")


def later_dates(taken: Iterable[Measure]) -> dict[str, date]:
    """Per OKR the latest date the measures in force allow it."""
    out: dict[str, date] = {}
    for measure in taken:
        if isinstance(measure, Later):
            out[measure.project_id] = max(out.get(measure.project_id, measure.until), measure.until)
    return out


def describe_measure(program: OKRProgram, measure: Measure) -> str:
    """What the measure does, in words, for the page and the command line."""
    codes = {row.id: row.code for row in program.projects}
    if isinstance(measure, Later):
        return f"{codes[measure.project_id]} может закончиться до {measure.until:%d.%m.%Y}"
    if isinstance(measure, Faster):
        covered = Counter(codes[task.project_id] for task in program.tasks if measure.speeds_up(task))
        where = ", ".join(f"{code} — {count}" for code, count in sorted(covered.items()))
        return f"работы короче на {measure.percent} %; сколько работ: {where}"
    resources = {row.id: row for row in program.resources}
    if isinstance(measure, MoreUnits):
        resource = resources[measure.resource_id]
        return f"«{resource.name}»: ещё {said_amount(resource, measure.units)}{_said_window(measure)}"
    names = {row.id: row.name for row in program.skills}
    skills = ", ".join(f"«{names[skill]}»" for skill in measure.skills)
    person = Resource(id=measure.id, kind=ResourceKind.PERSON, code="", name="", capacity_units=measure.units)
    return f"ещё {said_amount(person, measure.units)}: {skills}{_said_window(measure)}"


def _said_window(measure: _Window) -> str:
    start = f" с {measure.start:%d.%m.%Y}" if measure.start is not None else ""
    end = f" по {measure.end:%d.%m.%Y}" if measure.end is not None else ""
    return start + end
