"""Domain model of a consolidated R&D (OKR) program.

Time is measured in WORKING DAYS of the program calendar. Dates are calendar
``date`` values: a task with start ``S`` and duration ``d > 0`` occupies the
``d`` working days beginning at ``S``; its finish date is the last of them
(MS Project convention). A milestone (``d = 0``) is an event at the END of its
date.

Resource demand is in integer units. For people and groups they are tenths of a
full-time rate: ``capacity_units=10`` is one person, a 50% assignment is
``units=5``. Stands and equipment are counted in pieces, or in tenths of a piece
when ``Resource.units_per_piece`` is 10.
"""

from __future__ import annotations

import os
from collections import defaultdict
from collections.abc import Mapping
from datetime import date, datetime
from enum import StrEnum
from typing import Any, NamedTuple, Self

from pydantic import BaseModel, ConfigDict, Field, model_serializer, model_validator

FTE_UNITS = 10


def _limit(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CalendarBase(StrEnum):
    RU_PRODUCTION = "RU_PRODUCTION"
    FIVE_DAY = "FIVE_DAY"
    SEVEN_DAY = "SEVEN_DAY"


class Calendar(_Strict):
    id: str
    base: CalendarBase = CalendarBase.RU_PRODUCTION
    extra_holidays: list[date] = Field(default_factory=list)
    extra_workdays: list[date] = Field(default_factory=list)


class Program(_Strict):
    id: str
    name: str
    calendar_id: str
    horizon_start: date
    horizon_end: date
    # "Today" of the plan: nothing new may start before it.
    status_date: date | None = None
    control_dates: list[date] = Field(default_factory=list)

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.horizon_end <= self.horizon_start:
            raise ValueError("program.horizon_end must be after horizon_start")
        if self.status_date is not None and not (self.horizon_start <= self.status_date <= self.horizon_end):
            raise ValueError("program.status_date must lie inside the horizon")
        return self

    @property
    def planning_start(self) -> date:
        return self.status_date or self.horizon_start


class Project(_Strict):
    id: str
    code: str
    name: str
    priority: int = Field(default=500, ge=1, le=1000)
    customer: str | None = None
    # Executing plant. Load and dates are rolled up by this name.
    enterprise: str | None = None
    due_date: date | None = None
    deadline: date | None = None
    domain_attributes: dict[str, Any] = Field(default_factory=dict)


class WBSKind(StrEnum):
    STAGE = "STAGE"
    PHASE = "PHASE"
    PACKAGE = "PACKAGE"


class WBSNode(_Strict):
    id: str
    project_id: str
    parent_id: str | None = None
    code: str
    name: str
    kind: WBSKind = WBSKind.PACKAGE


class TaskKind(StrEnum):
    WORK = "WORK"
    # An event at the end of its day, after the work of that day: a delivery, an acceptance.
    MILESTONE = "MILESTONE"
    # An event on the morning of its day, before the work of that day: the start of a stage.
    START_MILESTONE = "START_MILESTONE"
    TEST = "TEST"
    REVIEW = "REVIEW"


class TaskStatus(StrEnum):
    PLANNED = "PLANNED"
    IN_PROGRESS = "IN_PROGRESS"
    DONE = "DONE"


class Demand(_Strict):
    resource_id: str | None = None
    skill_id: str | None = None
    units: int = Field(ge=1)

    @model_validator(mode="after")
    def _one_target(self) -> Self:
        if (self.resource_id is None) == (self.skill_id is None):
            raise ValueError("demand needs exactly one of resource_id / skill_id")
        return self


class ExecutionMode(_Strict):
    """One way to perform a task: its own duration and its own resource demand.

    The solver keeps exactly one. ``duration_wd`` on the task itself is the
    shortest mode, so a file with no chosen mode still has a duration.
    """

    code: str = Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_.:-]+$")
    duration_wd: int = Field(ge=0)
    demands: list[Demand] = Field(default_factory=list)


class Task(_Strict):
    id: str
    project_id: str
    wbs_id: str | None = None
    name: str
    duration_wd: int = Field(ge=0)
    kind: TaskKind = TaskKind.WORK
    demands: list[Demand] = Field(default_factory=list)
    modes: list[ExecutionMode] = Field(default_factory=list)
    stand_state_id: str | None = None
    earliest_start: date | None = None
    latest_finish: date | None = None
    due_date: date | None = None
    deadline: date | None = None
    shift_limit_wd: int | None = Field(default=None, ge=0)
    pinned: bool = False
    status: TaskStatus = TaskStatus.PLANNED
    remaining_wd: int | None = Field(default=None, ge=0)
    percent_complete: int | None = Field(default=None, ge=0, le=100)
    actual_start: date | None = None
    actual_finish: date | None = None
    # Dates as they stand in the source plan (MS Project / Primavera / 1C).
    planned_start: date | None = None
    planned_finish: date | None = None
    baseline_start: date | None = None
    baseline_finish: date | None = None
    # The start after noon and the finish before noon of the approved dates, when the source plan has
    # work begin or end inside a day. The analysis of that plan counts the half days by them.
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    okr_stage: str | None = None
    product_id: str | None = None
    configuration_id: str | None = None
    test_article_id: str | None = None
    deliverable: str | None = None
    acceptance_doc: str | None = None
    # Critical element (КЭ) of the product that this task advances, and the
    # technology readiness level (УГТ, ГОСТ Р 58048) the element reaches once
    # the task is finished. A level is reached when every task marked with it
    # is finished, so a readiness criterion can be several control events.
    critical_element: str | None = Field(default=None, min_length=1, max_length=80)
    trl_level: int | None = Field(default=None, ge=1, le=9)
    domain_attributes: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.trl_level is not None and self.critical_element is None:
            raise ValueError(
                f"task {self.id} names readiness level {self.trl_level} without a critical element"
            )
        if self.kind in (TaskKind.MILESTONE, TaskKind.START_MILESTONE):
            if self.duration_wd != 0:
                raise ValueError(f"milestone {self.id} must have duration_wd = 0")
            if self.demands or self.modes:
                raise ValueError(f"milestone {self.id} cannot demand resources")
        if self.opens_day and self.status is TaskStatus.IN_PROGRESS:
            raise ValueError(f"milestone {self.id} is an event: it is planned or done, never under way")
        if self.opens_day and self.actual_start != self.actual_finish:
            raise ValueError(f"milestone {self.id} is an event: its actual start and finish are one day")
        if self.modes:
            if self.demands:
                raise ValueError(f"task {self.id} keeps demands on its modes, not on the task")
            if self.status is not TaskStatus.PLANNED:
                raise ValueError(f"task {self.id} with modes must still be planned")
            codes = [mode.code for mode in self.modes]
            if len(codes) != len(set(codes)):
                raise ValueError(f"task {self.id} has duplicate mode codes")
            if any(mode.duration_wd < 1 for mode in self.modes):
                raise ValueError(f"task {self.id} modes must take at least one working day")
            shortest = min(mode.duration_wd for mode in self.modes)
            if self.duration_wd != shortest:
                raise ValueError(f"task {self.id} duration_wd must be the shortest mode ({shortest})")
        if self.status is TaskStatus.DONE and (self.actual_start is None or self.actual_finish is None):
            raise ValueError(f"DONE task {self.id} needs actual_start and actual_finish")
        if (
            self.actual_start is not None
            and self.actual_finish is not None
            and self.actual_finish < self.actual_start
        ):
            raise ValueError(
                f"task {self.id} has actual_finish {self.actual_finish} "
                f"before actual_start {self.actual_start}"
            )
        if self.status is TaskStatus.IN_PROGRESS and self.actual_start is None:
            raise ValueError(f"IN_PROGRESS task {self.id} needs actual_start")
        if self.percent_complete is not None:
            if self.status is TaskStatus.DONE and self.percent_complete != 100:
                raise ValueError(f"DONE task {self.id} is 100% complete")
            if self.status is TaskStatus.PLANNED and self.percent_complete != 0:
                raise ValueError(f"PLANNED task {self.id} has no progress")
            if self.status is TaskStatus.IN_PROGRESS and self.percent_complete >= 100:
                raise ValueError(f"IN_PROGRESS task {self.id} is not finished")
        return self

    def progress_percent(self) -> int:
        """0 for a task not started, 100 for a finished one, the stored percent in between."""
        if self.percent_complete is not None:
            return self.percent_complete
        if self.status is TaskStatus.DONE:
            return 100
        if self.status is TaskStatus.IN_PROGRESS and self.duration_wd > 0 and self.remaining_wd is not None:
            done = max(0, self.duration_wd - self.remaining_wd)
            return min(99, round(100 * done / self.duration_wd))
        return 0

    @model_serializer(mode="wrap")
    def _omit_empty_percent(self, handler: Any) -> Any:
        """A missing percent is the old file. Putting null in the dump would change its hash."""
        data = handler(self)
        if isinstance(data, dict) and data.get("percent_complete") is None:
            data.pop("percent_complete", None)
        if isinstance(data, dict) and not data.get("modes"):
            data.pop("modes", None)
        if isinstance(data, dict) and data.get("stand_state_id") is None:
            data.pop("stand_state_id", None)
        if isinstance(data, dict):
            for key in ("critical_element", "trl_level", "starts_at", "ends_at"):
                if data.get(key) is None:
                    data.pop(key, None)
        return data

    def demands_for(self, mode_code: str | None) -> list[Demand]:
        """Demands of the selected mode, or the task demands when there is one way to do it."""
        if not self.modes:
            return list(self.demands)
        for mode in self.modes:
            if mode.code == mode_code:
                return list(mode.demands)
        return []

    def all_demands(self) -> list[Demand]:
        if not self.modes:
            return list(self.demands)
        out: list[Demand] = []
        for mode in self.modes:
            out.extend(mode.demands)
        return out

    @property
    def is_milestone(self) -> bool:
        return self.duration_wd == 0

    @property
    def opens_day(self) -> bool:
        """An event on the morning of its day: links count from the start of that day, dates by the day."""
        return self.kind is TaskKind.START_MILESTONE

    @property
    def closes_day(self) -> bool:
        """An event at the end of its day: links count from the end of that day."""
        return self.duration_wd == 0 and not self.opens_day

    @property
    def hard_finish(self) -> date | None:
        """Tightest hard finish bound (deadline and latest_finish are both hard)."""
        bounds = [value for value in (self.deadline, self.latest_finish) if value is not None]
        return min(bounds) if bounds else None


class DependencyType(StrEnum):
    FS = "FS"
    SS = "SS"
    FF = "FF"
    SF = "SF"


class DependencySource(StrEnum):
    IMPORTED = "IMPORTED"
    MANUAL = "MANUAL"
    CROSS_PROJECT = "CROSS_PROJECT"


class Dependency(_Strict):
    src_task_id: str
    dst_task_id: str
    type: DependencyType = DependencyType.FS
    lag_wd: int = 0
    max_lag_wd: int | None = None
    hard: bool = True
    source: DependencySource = DependencySource.IMPORTED

    @model_validator(mode="after")
    def _lags(self) -> Self:
        if self.max_lag_wd is not None and self.max_lag_wd < self.lag_wd:
            raise ValueError("dependency max_lag_wd must be >= lag_wd")
        return self


class ResourceKind(StrEnum):
    PERSON = "PERSON"
    GROUP = "GROUP"
    STAND = "STAND"
    LAB = "LAB"
    EQUIPMENT = "EQUIPMENT"
    SOFTWARE = "SOFTWARE"


class Resource(_Strict):
    id: str
    kind: ResourceKind
    code: str
    name: str
    capacity_units: int = Field(ge=1)
    # 10 when work takes parts of a stand, as the plans of Primavera and MS Project can say; else 1.
    units_per_piece: int | None = None
    calendar_id: str | None = None
    skills: list[str] = Field(default_factory=list)
    org_unit: str | None = None

    @property
    def is_people(self) -> bool:
        return self.kind in (ResourceKind.PERSON, ResourceKind.GROUP)

    @property
    def units_in_one(self) -> int:
        """Units of one full-time person or of one piece."""
        return FTE_UNITS if self.is_people else self.units_per_piece or 1

    @model_validator(mode="after")
    def _pieces(self) -> Self:
        if self.units_per_piece not in (None, 1, FTE_UNITS):
            raise ValueError(f"resource {self.id}: units_per_piece is 1 or {FTE_UNITS}")
        if self.is_people and self.units_per_piece is not None:
            raise ValueError(
                f"resource {self.id}: units_per_piece is for stands and equipment, "
                "people and groups are always in tenths of a full-time rate"
            )
        return self

    @model_serializer(mode="wrap")
    def _omit_usual_pieces(self, handler: Any) -> Any:
        """Written only when given: a program saved before the field existed keeps its hash."""
        data = handler(self)
        if isinstance(data, dict) and data.get("units_per_piece") is None:
            data.pop("units_per_piece", None)
        return data


class Skill(_Strict):
    id: str
    code: str
    name: str


class Product(_Strict):
    """An engine or another article family inside one OKR."""

    id: str
    project_id: str
    code: str
    name: str


class ProductConfiguration(_Strict):
    """One design configuration of a product."""

    id: str
    product_id: str
    code: str
    name: str


class TestArticle(_Strict):
    """One physical prototype. It occupies ``resource_id``, which must have capacity 1."""

    id: str
    configuration_id: str
    code: str
    name: str
    resource_id: str


class StandState(_Strict):
    """One setup of a stand: tooling, measurement mode, or a product configuration."""

    id: str
    resource_id: str
    code: str
    configuration_id: str | None = None


class Changeover(_Strict):
    """Working days to switch one stand from one state to another. Not part of the task duration."""

    resource_id: str
    from_state_id: str
    to_state_id: str
    duration_wd: int = Field(ge=0)


class ExceptionReason(StrEnum):
    VACATION = "VACATION"
    MAINTENANCE = "MAINTENANCE"
    BOOKED_EXTERNAL = "BOOKED_EXTERNAL"
    OTHER = "OTHER"


class CapacityException(_Strict):
    """Reduced availability on the inclusive date range ``[start, end]``."""

    resource_id: str
    start: date
    end: date
    units_available: int = Field(default=0, ge=0)
    reason: ExceptionReason = ExceptionReason.OTHER

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.end < self.start:
            raise ValueError("capacity exception end must not precede start")
        return self


class BaselineDates(_Strict):
    start: date
    finish: date


class Baseline(_Strict):
    id: str
    approved_at: datetime | None = None
    approved_by: str | None = None
    task_dates: dict[str, BaselineDates] = Field(default_factory=dict)


class FreezePolicy(_Strict):
    # Tasks whose reference start falls before this date keep their dates.
    freeze_until: date | None = None
    freeze_pinned: bool = True


class RiskDriver(_Strict):
    """A named uncertainty (AACE 57R-09 risk driver): with ``probability`` it
    multiplies the duration of ``task_ids`` by a triangular factor."""

    id: str
    name: str
    probability: float = Field(gt=0, le=1)
    low: float = Field(default=1.0, gt=0)
    mode: float = Field(default=1.2, gt=0)
    high: float = Field(default=1.5, gt=0)
    task_ids: list[str] = Field(min_length=1)
    owner: str = ""
    # Drivers with the same group share one occurrence draw (comonotonic).
    group: str | None = None

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if not self.low <= self.mode <= self.high:
            raise ValueError(f"risk driver {self.id}: need low <= mode <= high")
        return self


class ProvenanceKind(StrEnum):
    SYNTHETIC = "synthetic"
    OPEN_DATA = "open_data"
    CUSTOMER_ANONYMIZED = "customer_anonymized"
    EXPERIMENT = "experiment"


class Provenance(_Strict):
    kind: ProvenanceKind = ProvenanceKind.SYNTHETIC
    source: str = ""
    source_file_hash: str | None = None
    imported_at: datetime | None = None


# Files saved before this field existed omit it. That is the previous format,
# and it is read as this version. Any other string is refused.
PROGRAM_SCHEMA = "SynAPS-ProgramPlan.program.v1"


class OKRProgram(_Strict):
    """Complete, self-contained input of one planning run."""

    schema_version: str = PROGRAM_SCHEMA
    program: Program
    calendars: list[Calendar]
    projects: list[Project]
    wbs: list[WBSNode] = Field(default_factory=list)
    tasks: list[Task]
    dependencies: list[Dependency] = Field(default_factory=list)
    resources: list[Resource] = Field(default_factory=list)
    skills: list[Skill] = Field(default_factory=list)
    products: list[Product] = Field(default_factory=list)
    configurations: list[ProductConfiguration] = Field(default_factory=list)
    articles: list[TestArticle] = Field(default_factory=list)
    stand_states: list[StandState] = Field(default_factory=list)
    changeovers: list[Changeover] = Field(default_factory=list)
    capacity_exceptions: list[CapacityException] = Field(default_factory=list)
    baseline: Baseline | None = None
    freeze: FreezePolicy = Field(default_factory=FreezePolicy)
    risk_drivers: list[RiskDriver] = Field(default_factory=list)
    provenance: Provenance = Field(default_factory=Provenance)

    @model_validator(mode="after")
    def _known_schema(self) -> Self:
        if self.schema_version != PROGRAM_SCHEMA:
            raise ValueError(
                f"unknown program schema_version {self.schema_version!r}; this build reads {PROGRAM_SCHEMA}"
            )
        return self

    @model_serializer(mode="wrap")
    def _omit_empty_changeover(self, handler: Any) -> Any:
        """Empty changeover lists are the programs saved before stands had states."""
        data = handler(self)
        if isinstance(data, dict):
            if not data.get("stand_states"):
                data.pop("stand_states", None)
            if not data.get("changeovers"):
                data.pop("changeovers", None)
        return data

    @model_validator(mode="after")
    def _references(self) -> Self:
        max_tasks = _limit("SYNAPS_PROGRAMPLAN_MAX_TASKS", 100_000)
        max_links = _limit("SYNAPS_PROGRAMPLAN_MAX_LINKS", 400_000)
        max_resources = _limit("SYNAPS_PROGRAMPLAN_MAX_RESOURCES", 20_000)
        max_horizon = _limit("SYNAPS_PROGRAMPLAN_MAX_HORIZON_DAYS", 8_000)
        max_exclusions = _limit("SYNAPS_PROGRAMPLAN_MAX_EXCLUSIONS", 100_000)
        max_risks = _limit("SYNAPS_PROGRAMPLAN_MAX_RISK_DRIVERS", 10_000)
        if len(self.tasks) > max_tasks:
            raise ValueError(f"program has {len(self.tasks)} tasks; the limit is {max_tasks}")
        if len(self.dependencies) > max_links:
            raise ValueError(f"program has {len(self.dependencies)} links; the limit is {max_links}")
        if len(self.resources) > max_resources:
            raise ValueError(f"program has {len(self.resources)} resources; the limit is {max_resources}")
        if len(self.capacity_exceptions) > max_exclusions:
            count = len(self.capacity_exceptions)
            raise ValueError(f"program has {count} capacity exceptions; the limit is {max_exclusions}")
        if len(self.risk_drivers) > max_risks:
            raise ValueError(f"program has {len(self.risk_drivers)} risk drivers; the limit is {max_risks}")
        span = (self.program.horizon_end - self.program.horizon_start).days
        if span > max_horizon:
            raise ValueError(f"program horizon is {span} days; the limit is {max_horizon}")
        if self.program.horizon_start < date(2000, 1, 3):
            raise ValueError("program horizon starts before 2000-01-03, which the calendar does not support")
        _resource_days_within_limit(self)
        _skill_days_within_limit(self)
        issues: list[str] = []
        _unique(issues, "calendar", [row.id for row in self.calendars])
        _unique(issues, "project", [row.id for row in self.projects])
        _unique(issues, "wbs", [row.id for row in self.wbs])
        _unique(issues, "task", [row.id for row in self.tasks])
        _unique(issues, "resource", [row.id for row in self.resources])
        _unique(issues, "skill", [row.id for row in self.skills])
        calendars = {row.id for row in self.calendars}
        projects = {row.id for row in self.projects}
        wbs = {row.id: row for row in self.wbs}
        tasks = {row.id: row for row in self.tasks}
        resources = {row.id: row for row in self.resources}
        skills = {row.id for row in self.skills}
        if self.program.calendar_id not in calendars:
            issues.append(f"program calendar {self.program.calendar_id!r} is unknown")
        for node in self.wbs:
            if node.project_id not in projects:
                issues.append(f"wbs {node.id} references unknown project {node.project_id}")
            if node.parent_id is not None and node.parent_id not in wbs:
                issues.append(f"wbs {node.id} references unknown parent {node.parent_id}")
        for resource in self.resources:
            if resource.calendar_id is not None and resource.calendar_id not in calendars:
                issues.append(f"resource {resource.id} references unknown calendar")
            for skill in resource.skills:
                if skill not in skills:
                    issues.append(f"resource {resource.id} references unknown skill {skill}")
        for task in self.tasks:
            _task_refs(issues, task, projects, wbs, resources, skills)
        for edge in self.dependencies:
            for end in (edge.src_task_id, edge.dst_task_id):
                if end not in tasks:
                    issues.append(f"dependency references unknown task {end}")
            if edge.src_task_id == edge.dst_task_id:
                issues.append(f"dependency on task {edge.src_task_id} points to itself")
        for row in self.capacity_exceptions:
            owner = resources.get(row.resource_id)
            if owner is None:
                issues.append(f"capacity exception references unknown resource {row.resource_id}")
            elif row.units_available > owner.capacity_units:
                issues.append(f"capacity exception on {row.resource_id} exceeds capacity")
        if self.baseline is not None:
            for task_id in self.baseline.task_dates:
                if task_id not in tasks:
                    issues.append(f"baseline references unknown task {task_id}")
        _unique(issues, "risk driver", [row.id for row in self.risk_drivers])
        for driver in self.risk_drivers:
            for task_id in driver.task_ids:
                if task_id not in tasks:
                    issues.append(f"risk driver {driver.id} references unknown task {task_id}")
        _identity_issues(issues, self, projects, tasks, resources)
        _stand_issues(issues, self, resources)
        _actual_date_issues(issues, self)
        if issues:
            raise ValueError("; ".join(issues))
        issues.extend(_graph_issues(self))
        if issues:
            raise ValueError("; ".join(issues))
        return self

    def task(self, task_id: str) -> Task:
        for row in self.tasks:
            if row.id == task_id:
                return row
        raise KeyError(task_id)

    def reference_dates(self) -> dict[str, tuple[date, date]]:
        """Dates a new plan is compared against: baseline first, else source plan."""
        out: dict[str, tuple[date, date]] = {}
        for task in self.tasks:
            if self.baseline is not None and task.id in self.baseline.task_dates:
                row = self.baseline.task_dates[task.id]
                out[task.id] = (row.start, row.finish)
            elif task.baseline_start is not None and task.baseline_finish is not None:
                out[task.id] = (task.baseline_start, task.baseline_finish)
            elif task.planned_start is not None and task.planned_finish is not None:
                out[task.id] = (task.planned_start, task.planned_finish)
        return out


# The compiler, the conflict analysis and every risk run keep one availability
# row per resource and working day of the planning horizon, so memory and time
# follow the product of the two. Each limit alone lets 20 000 resources meet an
# 8 000-day horizon: about 10^8 cells, 20 s and 1 GiB for one compile.
MAX_RESOURCE_DAYS = 5_000_000


def planning_workdays(program: OKRProgram) -> int:
    """Working days of the program calendar from the planning start to the horizon end."""
    from synaps_programplan.calendar import WorkCalendar

    start, end = program.program.planning_start, program.program.horizon_end
    row = next((c for c in program.calendars if c.id == program.program.calendar_id), None)
    if row is None:
        return (end - start).days + 1
    return WorkCalendar.from_model(row).count_workdays(start, end)


def resource_days(program: OKRProgram) -> int:
    """Resources times working days of the planning horizon: the size of the availability table."""
    return len(program.resources) * planning_workdays(program)


def _resource_days_within_limit(program: OKRProgram) -> None:
    limit = _limit("SYNAPS_PROGRAMPLAN_MAX_RESOURCE_DAYS", MAX_RESOURCE_DAYS)
    count = len(program.resources)
    calendar_days = (program.program.horizon_end - program.program.planning_start).days + 1
    if count * calendar_days <= limit:
        return  # calendar days bound the working days from above; most programs stop here
    days = planning_workdays(program)
    if count * days > limit:
        raise ValueError(
            f"Программа слишком велика для расчёта: {_grouped(count)} ресурсов × {_grouped(days)} "
            f"рабочих дней горизонта = {_grouped(count * days)} ресурсо-дней, "
            f"предел {_grouped(limit)} (SYNAPS_PROGRAMPLAN_MAX_RESOURCE_DAYS). "
            "Сократите горизонт планирования или число ресурсов."
        )


# Each skill a task asks for becomes a pool whose daily availability is summed over its
# holders, so the compile also costs skill holdings times working days. Four times the
# resource-days limit leaves room for four skills per resource at that limit.
MAX_SKILL_DAYS = 20_000_000


def skill_holdings(program: OKRProgram) -> int:
    """Skills held, counted once per resource: the members of every skill pool together."""
    return sum(len(set(resource.skills)) for resource in program.resources)


def _skill_days_within_limit(program: OKRProgram) -> None:
    limit = _limit("SYNAPS_PROGRAMPLAN_MAX_SKILL_DAYS", MAX_SKILL_DAYS)
    count = skill_holdings(program)
    calendar_days = (program.program.horizon_end - program.program.planning_start).days + 1
    if count * calendar_days <= limit:
        return
    days = planning_workdays(program)
    if count * days > limit:
        raise ValueError(
            f"Программа слишком велика для расчёта: {_grouped(count)} навыков у ресурсов × "
            f"{_grouped(days)} рабочих дней горизонта = {_grouped(count * days)}, "
            f"предел {_grouped(limit)} (SYNAPS_PROGRAMPLAN_MAX_SKILL_DAYS). "
            "Сократите горизонт планирования или число навыков у ресурсов."
        )


def _grouped(number: int) -> str:
    return f"{number:,}".replace(",", " ")


def _unique(issues: list[str], label: str, ids: list[str]) -> None:
    seen: set[str] = set()
    for ident in ids:
        if ident in seen:
            issues.append(f"duplicate {label} id {ident}")
        seen.add(ident)


def _task_refs(
    issues: list[str],
    task: Task,
    projects: set[str],
    wbs: dict[str, WBSNode],
    resources: dict[str, Resource],
    skills: set[str],
) -> None:
    if task.project_id not in projects:
        issues.append(f"task {task.id} references unknown project {task.project_id}")
    if task.wbs_id is not None:
        node = wbs.get(task.wbs_id)
        if node is None:
            issues.append(f"task {task.id} references unknown wbs {task.wbs_id}")
        elif node.project_id != task.project_id:
            issues.append(f"task {task.id} wbs {task.wbs_id} belongs to another project")
    for demand in task.all_demands():
        if demand.resource_id is not None:
            resource = resources.get(demand.resource_id)
            if resource is None:
                issues.append(f"task {task.id} demands unknown resource {demand.resource_id}")
            elif demand.units > resource.capacity_units:
                issues.append(
                    f"task {task.id} demands {demand.units} units of {resource.id} "
                    f"(capacity {resource.capacity_units})"
                )
        if demand.skill_id is not None and demand.skill_id not in skills:
            issues.append(f"task {task.id} demands unknown skill {demand.skill_id}")


def _identity_issues(
    issues: list[str],
    program: OKRProgram,
    projects: set[str],
    tasks: dict[str, Task],
    resources: dict[str, Resource],
) -> None:
    """Product, configuration and prototype must point at each other, and the prototype is exclusive."""
    _unique(issues, "product", [row.id for row in program.products])
    _unique(issues, "configuration", [row.id for row in program.configurations])
    _unique(issues, "test article", [row.id for row in program.articles])
    products = {row.id: row for row in program.products}
    configurations = {row.id: row for row in program.configurations}
    articles = {row.id: row for row in program.articles}
    for product in program.products:
        if product.project_id not in projects:
            issues.append(f"product {product.id} references unknown project {product.project_id}")
    for row in program.configurations:
        if row.product_id not in products:
            issues.append(f"configuration {row.id} references unknown product {row.product_id}")
    for article in program.articles:
        owner = configurations.get(article.configuration_id)
        if owner is None:
            issues.append(
                f"test article {article.id} references unknown configuration {article.configuration_id}"
            )
        resource = resources.get(article.resource_id)
        if resource is None:
            issues.append(f"test article {article.id} references unknown resource {article.resource_id}")
        elif resource.capacity_units != 1:
            issues.append(f"test article {article.id} resource {article.resource_id} must have capacity 1")
    for task in tasks.values():
        chosen_product = products.get(task.product_id) if task.product_id else None
        if task.product_id and chosen_product is None:
            issues.append(f"task {task.id} references unknown product {task.product_id}")
        elif chosen_product is not None and chosen_product.project_id != task.project_id:
            issues.append(f"task {task.id} product {chosen_product.id} belongs to another project")
        chosen_configuration = configurations.get(task.configuration_id) if task.configuration_id else None
        if task.configuration_id and chosen_configuration is None:
            issues.append(f"task {task.id} references unknown configuration {task.configuration_id}")
        elif (
            chosen_configuration is not None
            and chosen_product is not None
            and chosen_configuration.product_id != chosen_product.id
        ):
            issues.append(
                f"task {task.id} configuration {chosen_configuration.id} belongs to another product"
            )
        if task.test_article_id is None:
            continue
        named = articles.get(task.test_article_id)
        if named is None:
            issues.append(f"task {task.id} references unknown test article {task.test_article_id}")
            continue
        named_configuration = configurations.get(named.configuration_id)
        family = products.get(named_configuration.product_id) if named_configuration is not None else None
        if family is not None and family.project_id != task.project_id:
            issues.append(f"task {task.id} test article {named.id} belongs to another project")
        if chosen_configuration is not None and named.configuration_id != chosen_configuration.id:
            issues.append(
                f"task {task.id} configuration {chosen_configuration.id} does not match article {named.id}"
            )
        groups = [mode.demands for mode in task.modes] if task.modes else [task.demands]
        occupied = all(any(demand.resource_id == named.resource_id for demand in group) for group in groups)
        if not occupied:
            issues.append(
                f"task {task.id} names test article {named.id} "
                f"but does not occupy resource {named.resource_id}"
            )


def _actual_date_issues(issues: list[str], program: OKRProgram) -> None:
    """Actual dates are the past: work cannot have started or finished after the status date.

    The plan holds started work to its actual start and runs the rest from the
    status date, so a start after that date would print a task that ends before
    it starts; finished work is not booked on any resource, so a finish after it
    would hide a busy stand or person from the check.
    """
    status = program.program.planning_start
    for task in program.tasks:
        if task.status is TaskStatus.PLANNED:
            continue
        if task.actual_start is not None and task.actual_start > status:
            issues.append(
                f"task {task.id} ({task.status.value}) has actual_start {task.actual_start} "
                f"after the status date {status}"
            )
        if task.status is TaskStatus.DONE and task.actual_finish is not None and task.actual_finish > status:
            issues.append(
                f"task {task.id} (DONE) has actual_finish {task.actual_finish} after the status date {status}"
            )


def required_changeover(program: OKRProgram, resource_id: str, from_state: str, to_state: str) -> int:
    """Working days to switch a stand; a missing cell takes none.

    A cell from a state to itself is work the stand needs before a second job in the
    same state (it is armed again, say) and holds like any other cell.
    """
    for row in program.changeovers:
        if row.resource_id == resource_id and row.from_state_id == from_state and row.to_state_id == to_state:
            return row.duration_wd
    return 0


def _stand_issues(issues: list[str], program: OKRProgram, resources: dict[str, Resource]) -> None:
    _unique(issues, "stand state", [row.id for row in program.stand_states])
    states = {row.id: row for row in program.stand_states}
    seen: set[tuple[str, str, str]] = set()
    changeover_stands = {row.resource_id for row in program.changeovers}
    for row in program.stand_states:
        resource = resources.get(row.resource_id)
        if resource is None:
            issues.append(f"stand state {row.id} references unknown resource {row.resource_id}")
        elif resource.kind is not ResourceKind.STAND:
            issues.append(f"stand state {row.id} resource {row.resource_id} is not a stand")
        if row.configuration_id is not None and row.configuration_id not in {
            item.id for item in program.configurations
        }:
            issues.append(f"stand state {row.id} references unknown configuration {row.configuration_id}")
    for change in program.changeovers:
        resource = resources.get(change.resource_id)
        if resource is None or resource.kind is not ResourceKind.STAND:
            issues.append(f"changeover references stand {change.resource_id} that is not a stand")
        for end in (change.from_state_id, change.to_state_id):
            named = states.get(end)
            if named is None:
                issues.append(f"changeover references unknown stand state {end}")
            elif named.resource_id != change.resource_id:
                issues.append(f"changeover state {end} belongs to another stand")
        key = (change.resource_id, change.from_state_id, change.to_state_id)
        if key in seen:
            issues.append(f"duplicate changeover {key[1]} -> {key[2]} on {key[0]}")
        seen.add(key)
    for task in program.tasks:
        if task.stand_state_id is None:
            if any(demand.resource_id in changeover_stands for demand in task.all_demands()):
                issues.append(
                    f"task {task.id} uses a stand with changeover and needs a stand state"
                    if not task.modes
                    else f"task {task.id} cannot combine execution modes with stand changeover"
                )
            continue
        named = states.get(task.stand_state_id)
        if named is None:
            issues.append(f"task {task.id} references unknown stand state {task.stand_state_id}")
            continue
        if task.modes:
            issues.append(f"task {task.id} cannot combine execution modes with stand state {named.id}")
        if not any(demand.resource_id == named.resource_id for demand in task.all_demands()):
            issues.append(f"task {task.id} stand state {named.id} requires resource {named.resource_id}")
        # The state of the other stand would be unknown, and its changeovers would be passed over.
        used = {demand.resource_id for demand in task.all_demands()} & changeover_stands
        for other in sorted(str(key) for key in used - {named.resource_id}):
            issues.append(
                f"task {task.id} has a state of stand {named.resource_id} and also uses {other}, "
                "which has changeovers of its own: split it into a task on each stand"
            )
        if (
            named.configuration_id is not None
            and task.configuration_id is not None
            and named.configuration_id != task.configuration_id
        ):
            issues.append(
                f"task {task.id} configuration {task.configuration_id} "
                f"is incompatible with stand state {named.id}"
            )


def skill_pool_conflicts(program: OKRProgram) -> list[str]:
    """People that make pooled skill planning inexact.

    Pools are exact (a skill demand is a claim on the department's capacity)
    when every member of a demanded skill belongs to exactly one demanded skill
    and is never demanded by name. Otherwise the pooled model is only a
    relaxation and every skill demand must be bound to a named person.
    """
    demanded = {d.skill_id for t in program.tasks for d in t.all_demands() if d.skill_id is not None}
    named = {d.resource_id for t in program.tasks for d in t.all_demands() if d.resource_id is not None}
    out: list[str] = []
    for resource in program.resources:
        pools = [skill for skill in resource.skills if skill in demanded]
        if len(pools) > 1 or (pools and resource.id in named):
            out.append(resource.id)
    return out


def okr_ends(program: OKRProgram) -> frozenset[str]:
    """Tasks an OKR can end with: its finish is always the finish of one of them.

    An open task is inside its OKR when a hard link holds another open task of the
    same OKR to finish no earlier than it does, in every execution mode of the two.
    A link that says less leaves the task an end of the OKR: one into another OKR
    (its own OKR still ends with this task), one into finished or started work that
    no longer binds, a start-to-start link from a long task to a short one. The
    links are acyclic, so following them from the open task that finishes last
    leads to an end of the same OKR with the same finish.

    A finished OKR ends with the work it finished last. In an OKR with open work
    finished tasks are never last: they ended by the status date.
    """
    tasks = {task.id: task for task in program.tasks}
    inside: set[str] = set()
    for edge in program.dependencies:
        src, dst = tasks[edge.src_task_id], tasks[edge.dst_task_id]
        if edge.hard and src.project_id == dst.project_id and _ends_no_earlier(edge, src, dst):
            inside.add(src.id)
    open_okrs = {task.project_id for task in program.tasks if task.status is not TaskStatus.DONE}
    closed: dict[str, date] = {}
    for task in program.tasks:
        if task.project_id not in open_okrs and task.actual_finish is not None:
            closed[task.project_id] = max(closed.get(task.project_id, task.actual_finish), task.actual_finish)
    return frozenset(
        task.id
        for task in program.tasks
        if (
            task.actual_finish == closed.get(task.project_id)
            if task.status is TaskStatus.DONE
            else task.id not in inside
        )
    )


class OkrFinish(NamedTuple):
    """The finish of an OKR: the latest finish of ``tasks``, held to the planned date ``due``.

    ``tasks`` are the ends of the OKR (``okr_ends``) whose lateness does not already count from
    a date of their own. One OKR has one finish, however many of its works nothing follows, so
    its planned date is missed once, and an OKR with thirty loose ends weighs as much as one
    whose works all lead to its closing act.
    """

    project_id: str
    due: date | None
    tasks: tuple[str, ...]

    def last(self, finish: Mapping[str, date]) -> str | None:
        """The task the OKR ends with in a plan with these finishes: of several, the first by id."""
        known = [task_id for task_id in self.tasks if task_id in finish]
        return min(known, key=lambda task_id: (-finish[task_id].toordinal(), task_id), default=None)


def okr_finishes(program: OKRProgram) -> list[OkrFinish]:
    """One entry per OKR that ends with work not held to a date of its own (``own_dates``)."""
    ends, own = okr_ends(program), own_dates(program)
    of_okr: dict[str, list[str]] = defaultdict(list)
    for task in program.tasks:
        if task.id in ends and task.id not in own:
            of_okr[task.project_id].append(task.id)
    return [
        OkrFinish(project.id, project.due_date, tuple(sorted(of_okr[project.id])))
        for project in program.projects
        if of_okr[project.id]
    ]


def own_dates(program: OKRProgram) -> dict[str, date]:
    """Tasks whose lateness counts from their own planned (soft) finish.

    A task the OKR can end with is left to the OKR when the OKR is promised for an earlier day:
    a later date on the last work does not move the date the OKR is promised for, and one delay
    is not counted twice, against the work and against its OKR.
    """
    ends = okr_ends(program)
    promised = {project.id: project.due_date for project in program.projects}
    out: dict[str, date] = {}
    for task in program.tasks:
        of_okr = promised[task.project_id] if task.id in ends else None
        if task.due_date is not None and (of_okr is None or task.due_date <= of_okr):
            out[task.id] = task.due_date
    return out


def planned_dates(program: OKRProgram) -> dict[str, date]:
    """The planned finish each task is held to, its own or that of the OKR it can end with.

    Lateness is counted by ``own_dates`` and ``okr_finishes``: an OKR misses its date once, with
    the work it ends with in the plan at hand, not once per work it could have ended with.
    """
    out = own_dates(program)
    for finish in okr_finishes(program):
        if finish.due is not None:
            out.update(dict.fromkeys(finish.tasks, finish.due))
    return out


def is_morning(moment: datetime) -> bool:
    """A moment of a source plan stands for the nearer end of its day: before noon it is the morning."""
    return moment.hour < 12


def event_day(edge: Dependency, src: Task, dst: Task) -> int:
    """1 for a link that leads from a morning to a milestone at the end of its day, else 0.

    The evening of a day and the next morning are one boundary of a plan: work follows work without
    a gap. But of a milestone people see the date, and that is not before the date it follows from:
    one that waits for the start of a work stands on the day of that start, not on the evening
    before. So between boundaries such a link counts a day more than its lag.
    """
    from_start = edge.type in (DependencyType.SS, DependencyType.SF)
    from_morning = src.opens_day or (from_start and src.duration_wd > 0)
    return int(from_morning and dst.closes_day)


def counted_links(program: OKRProgram) -> list[Dependency]:
    """The links with their lags as they count between the boundaries of days (``event_day``)."""
    tasks = {task.id: task for task in program.tasks}
    out: list[Dependency] = []
    for edge in program.dependencies:
        if event_day(edge, tasks[edge.src_task_id], tasks[edge.dst_task_id]):
            most = None if edge.max_lag_wd is None else edge.max_lag_wd + 1
            edge = edge.model_copy(update={"lag_wd": edge.lag_wd + 1, "max_lag_wd": most})
        out.append(edge)
    return out


def _ends_no_earlier(edge: Dependency, src: Task, dst: Task) -> bool:
    """Does the link hold ``dst`` to finish no earlier than ``src``, whatever their modes?"""
    from_start = edge.type in (DependencyType.SS, DependencyType.SF)
    into_start = edge.type in (DependencyType.FS, DependencyType.SS)
    if TaskStatus.DONE in (src.status, dst.status) or (into_start and dst.status is TaskStatus.IN_PROGRESS):
        return False  # history: the link binds nothing
    if from_start and src.status is TaskStatus.IN_PROGRESS:
        return False  # it counts from the actual start, and the work left is another length
    after_src = edge.lag_wd + event_day(edge, src, dst) - (_longest_mode(src) if from_start else 0)
    # Of an event on the morning of its day that whole day counts: it is the date of the event.
    whole_days = dst.opens_day - src.opens_day
    return after_src + (dst.duration_wd if into_start else 0) + whole_days >= 0


def _longest_mode(task: Task) -> int:
    return max((mode.duration_wd for mode in task.modes), default=task.duration_wd)


def difference_constraints(program: OKRProgram) -> list[tuple[str, str, int]]:
    """Dependencies as ``start(dst) - start(src) >= w`` triples (working days).

    A task with execution modes enters each triple with the mode that asks the
    least of it, so a contradiction found here holds whatever modes are chosen.
    """
    short = {task.id: task.duration_wd for task in program.tasks}
    long = {task.id: _longest_mode(task) for task in program.tasks}
    out: list[tuple[str, str, int]] = []
    for edge in counted_links(program):
        if not edge.hard:
            continue
        src, dst = edge.src_task_id, edge.dst_task_id
        out.append((src, dst, anchor_offset(edge.type, short[src], long[dst]) + edge.lag_wd))
        if edge.max_lag_wd is not None:
            out.append((dst, src, -(anchor_offset(edge.type, long[src], short[dst]) + edge.max_lag_wd)))
    return out


def anchor_offset(kind: DependencyType, d_src: int, d_dst: int) -> int:
    """``start(dst) - start(src)`` offset implied by a zero-lag relation."""
    if kind is DependencyType.FS:
        return d_src
    if kind is DependencyType.SS:
        return 0
    if kind is DependencyType.FF:
        return d_src - d_dst
    return -d_dst  # SF


def _graph_issues(program: OKRProgram) -> list[str]:
    issues: list[str] = []
    succ: dict[str, list[str]] = defaultdict(list)
    indeg = {task.id: 0 for task in program.tasks}
    for edge in program.dependencies:
        if not edge.hard:
            continue
        succ[edge.src_task_id].append(edge.dst_task_id)
        indeg[edge.dst_task_id] += 1
    frontier = [node for node, degree in indeg.items() if degree == 0]
    while frontier:
        node = frontier.pop()
        for nxt in succ.get(node, []):
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                frontier.append(nxt)
    cyclic = sorted(node for node, degree in indeg.items() if degree > 0)
    if cyclic:
        issues.append(f"dependency graph has a cycle through tasks {cyclic[:6]}")
    # Bellman-Ford is exact: a listed cycle is a proven contradiction, an empty
    # result means the max lags are feasible. A structural cycle is refused even
    # when the weights compensate, because scheduling walks an acyclic link graph.
    if any(edge.max_lag_wd is not None for edge in program.dependencies):
        cycle = positive_cycle(program)
        if cycle:
            issues.append(f"max lags create a positive cycle through tasks {cycle[:6]}")
    return issues


def positive_cycle(program: OKRProgram) -> list[str]:
    """Bellman-Ford on the difference-constraint graph; non-empty when infeasible.

    Links of finished and started work are left out: its dates are facts, and what is left of it
    is not its planned duration, so a contradiction between plans says nothing about it.
    """
    nodes = [task.id for task in program.tasks if task.status is TaskStatus.PLANNED]
    known = set(nodes)
    constraints = [row for row in difference_constraints(program) if row[0] in known and row[1] in known]
    dist = dict.fromkeys(nodes, 0)
    for _ in range(len(nodes)):
        changed = False
        for src, dst, weight in constraints:
            if dist[src] + weight > dist[dst]:
                dist[dst] = dist[src] + weight
                changed = True
        if not changed:
            return []
    return sorted({dst for src, dst, weight in constraints if dist[src] + weight > dist[dst]})
