"""A plan of MS Project as its two readers hand it over, and the one way it becomes a project.

``mspdi`` reads the XML, ``mpp`` the files that MPXJ opens. Both fill the rows below, so a plan means
the same in either format, and what a program cannot hold goes into the import report by one rule.

* A summary task becomes a WBS node, any other task a task. An inactive task and one planned in
  another file are left out.
* Work is not interrupted, so a split of a task is named and not kept.
* A link, a date and a deadline of a summary task go to the tasks under it that begin or end it:
  a stage ends when the last of them does. The project summary task is the project itself.
* The length of a task is counted in working days of a five-day week by the calendar its dates follow.
* A moment stands for the nearer end of its day: before noon for the morning, after it for the evening.
* A resource holds a task from its start to its finish, at the units of the assignment.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from typing import Any, NamedTuple

from synaps_programplan.io.calendars import SourceCalendar, Units, elapsed_days, supply, working_days
from synaps_programplan.io.imported import (
    DateRule,
    ImportedProject,
    ImportReport,
    Moments,
    constrained,
    stored_percent,
)
from synaps_programplan.model import (
    FTE_UNITS,
    Demand,
    Dependency,
    DependencyType,
    Resource,
    ResourceKind,
    Task,
    TaskKind,
    TaskStatus,
    WBSKind,
    WBSNode,
    is_morning,
)
from synaps_programplan.wording import listed

# The task MS Project keeps for the project as a whole.
PROJECT = "0"
_FROM_FINISH = (DependencyType.FS, DependencyType.FF)
_TO_FINISH = (DependencyType.FF, DependencyType.SF)


class Span(NamedTuple):
    """Working minutes or, ``elapsed``, minutes by the clock."""

    minutes: float = 0.0
    elapsed: bool = False


class LinkRow(NamedTuple):
    predecessor: str
    type: DependencyType
    lag: Span = Span()
    # A lag given as a share of the predecessor's duration, in percent.
    percent: float | None = None
    # Where the predecessor is when it is in another file: ``path\\number of the task``.
    elsewhere: str | None = None


@dataclass
class TaskRow:
    uid: str
    name: str
    parent: str | None = None  # uid of the summary task above
    summary: bool = False
    level: int = 1
    outline: str = ""
    wbs: str | None = None
    duration: Span = Span()
    left: Span = Span()
    milestone: bool = False
    percent: float | None = None
    planned: Moments = Moments()
    actual: Moments = Moments()
    baseline: Moments = Moments()
    resume: date | None = None
    deadline: date | None = None
    constraint: str = "ASAP"
    constraint_date: date | None = None
    calendar: SourceCalendar | None = None
    active: bool = True
    # The file it is planned in when that is another one: the far end of a link or an inserted project.
    elsewhere: str | None = None
    manual: bool = False
    links: list[LinkRow] = field(default_factory=list)


@dataclass
class ResourceRow:
    uid: str
    name: str
    kind: ResourceKind | None  # None: material or cost
    share: float = 1.0
    calendar: SourceCalendar | None = None
    # Shares by dates; on days no row names the resource is not there. Empty: ``share`` at all times.
    by_date: list[tuple[date, date, float]] = field(default_factory=list)


class AssignmentRow(NamedTuple):
    task: str
    resource: str
    share: float = 1.0
    work: float | None = None  # minutes


@dataclass
class PlanRows:
    name: str
    minutes_per_day: float
    start: date | None = None
    finish: date | None = None
    status_date: date | None = None
    calendar: SourceCalendar | None = None
    # Whether some calendar of the file has working time until midnight.
    night: bool = False
    tasks: list[TaskRow] = field(default_factory=list)
    resources: list[ResourceRow] = field(default_factory=list)
    assignments: list[AssignmentRow] = field(default_factory=list)


def to_project(
    plan: PlanRows, *, code: str, uid_name: str, report: ImportReport, deadline_hard: bool
) -> ImportedProject:
    """The rows as a project whose ids start with ``code``. ``uid_name`` names the uid in the task."""
    return _Mapping(plan, code, uid_name, report, deadline_hard).project()


def _by_uid(rows: list[Any], code: str) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for row in rows:
        if row.uid in found:
            raise ValueError(f"{code}: UID {row.uid} belongs to {found[row.uid].name!r} and to {row.name!r}")
        found[row.uid] = row
    return found


class _Mapping:
    def __init__(
        self, plan: PlanRows, code: str, uid_name: str, report: ImportReport, deadline_hard: bool
    ) -> None:
        self.plan, self.code, self.uid_name = plan, code, uid_name
        self.report, self.deadline_hard = report, deadline_hard
        self.rows: dict[str, TaskRow] = _by_uid(plan.tasks, code)
        self.resource_rows: dict[str, ResourceRow] = _by_uid(plan.resources, code)
        self.resources: dict[str, Resource] = {}  # by uid
        self.fewer_units: dict[str, list[Units]] = {}
        # Uid of a summary task -> ids of the imported tasks under it, at any depth.
        self.under: dict[str, list[str]] = defaultdict(list)
        self.tasks: dict[str, Task] = {}
        self.mornings: set[str] = set()  # milestones before noon
        self.task_calendars: dict[str, SourceCalendar] = {}
        self.rules: list[DateRule] = []
        self.resumes: dict[str, date] = {}
        self.links: dict[tuple[str, str, DependencyType, int], Dependency] = {}
        self.into: dict[str, list[Dependency]] = defaultdict(list)
        self.out_of: dict[str, list[Dependency]] = defaultdict(list)

    def id(self, uid: str) -> str:
        return f"{self.code}.{uid}"

    def note(self, code: str, action: str, object_id: str, text: str) -> None:
        self.report.note(text, code=code, object_id=object_id, action=action)

    def project(self) -> ImportedProject:
        wbs = self._structure()
        self._resources()
        self._tasks()
        self._links()
        self._summary_dates()
        whole = self.rows.get(PROJECT)
        due = whole.deadline if whole is not None else None
        return ImportedProject(
            code=self.code,
            name=self.plan.name,
            tasks=list(self.tasks.values()),
            wbs=wbs,
            dependencies=list(self.links.values()),
            resources=list(self.resources.values()),
            status_date=self.plan.status_date,
            start=self.plan.start,
            finish=self.plan.finish,
            deadline=due if self.deadline_hard else None,
            due_date=None if self.deadline_hard else due,
            calendar=self.plan.calendar,
            resource_calendars={
                resource.id: calendar
                for uid, resource in self.resources.items()
                if (calendar := self.resource_rows[uid].calendar) is not None
            },
            fewer_units=self.fewer_units,
            task_calendars=self.task_calendars,
            rules=self.rules,
            resumes=self.resumes,
            mornings=self.mornings,
        )

    # ---------- tasks ----------

    def _structure(self) -> list[WBSNode]:
        """The WBS; fills ``under`` with the ids of the tasks of each stage."""
        wbs = []
        for row in self.plan.tasks:
            if row.uid == PROJECT:
                continue
            if row.summary:
                top = row.parent in (None, PROJECT)
                wbs.append(
                    WBSNode(
                        id=self.id(f"w{row.uid}"),
                        project_id=self.code,
                        parent_id=None if top else self.id(f"w{row.parent}"),
                        code=row.outline or row.uid,
                        name=row.name or row.uid,
                        kind=WBSKind.STAGE if row.level <= 1 else WBSKind.PACKAGE,
                    )
                )
                continue
            above = row.parent
            while self._is_planned_here(row) and above is not None:
                self.under[above].append(self.id(row.uid))
                above = self.rows[above].parent
        return wbs

    @staticmethod
    def _is_planned_here(row: TaskRow) -> bool:
        return row.active and row.elsewhere is None

    def _tasks(self) -> None:
        demands, calendars = self._demands()
        recounted: dict[str, tuple[SourceCalendar, list[str]]] = {}
        manual, split = [], []
        for row in self.plan.tasks:
            if row.summary:
                continue
            task_id = self.id(row.uid)
            if row.elsewhere is not None:
                self.note(
                    "EXTERNAL_TASK",
                    "skipped",
                    task_id,
                    f"{task_id}: «{row.name}» планируется в другом файле{_in(row.elsewhere)} — пропущена. "
                    "Импортируйте его вместе с этим",
                )
                continue
            if not row.active:
                self.note(
                    "INACTIVE_TASK",
                    "skipped",
                    task_id,
                    f"{task_id}: «{row.name}» отключена в MS Project (неактивная задача) — пропущена вместе "
                    "со связями",
                )
                continue
            night = self.plan.night or row.duration.elapsed
            row.planned, row.actual, row.baseline = (
                span.settled(night) for span in (row.planned, row.actual, row.baseline)
            )
            calendar = self._followed(row, calendars.get(row.uid, []))
            task = self._task(row, task_id, calendar, demands.get(row.uid, []))
            self.tasks[task_id] = task
            if (
                calendar is not None
                and task.duration_wd
                and not row.duration.elapsed
                and not calendar.is_five_days(self.plan.minutes_per_day)
            ):
                recounted.setdefault(calendar.name, (calendar, []))[1].append(task_id)
            if row.calendar is not None and row.calendar is not self.plan.calendar:
                self.task_calendars[task_id] = row.calendar
            if task.status is TaskStatus.IN_PROGRESS and row.resume is not None:
                self.resumes[task_id] = row.resume
            if task.status is TaskStatus.PLANNED:
                if row.manual:
                    manual.append(task_id)
                if calendar is not None and self._has_breaks(row, calendar):
                    split.append(task_id)
        for calendar, ids in recounted.values():
            self.report.recounted(self.code, calendar, ids)
        self.report.part_days(self.code, self.tasks.values())
        if split:
            self.note(
                "TASK_SPLIT",
                "approximated",
                self.code,
                f"{self.code}: в исходном плане эти работы идут с перерывами: {listed(split)}. В программе "
                "работа не прерывается",
            )
        if manual:
            self.note(
                "MANUAL_DATES",
                "info",
                self.code,
                f"{self.code}: работы запланированы вручную ({len(manual)}): {listed(manual)}. Их даты "
                "перенесены как даты исходного плана, и план может их сдвинуть. Дату, которую двигать "
                "нельзя, задаёт ограничение «Фиксированное начало»",
            )

    def _followed(self, row: TaskRow, assigned: list[SourceCalendar]) -> SourceCalendar | None:
        """The calendar the dates of a task follow: its own, or that of the resource with the least time."""
        if row.calendar is not None:
            return row.calendar
        open_some = [calendar for calendar in assigned if sum(calendar.usual)]
        return min(open_some, key=lambda calendar: sum(calendar.usual), default=self.plan.calendar)

    @staticmethod
    def _has_breaks(row: TaskRow, calendar: SourceCalendar) -> bool:
        """Whether the dates of a task hold at least two working days more than it lasts.

        One more is usual: work that begins at noon ends at noon of the day after the last.
        """
        minutes, week = row.duration.minutes, [minutes for minutes in calendar.usual if minutes > 0]
        first, last = row.planned.days
        if row.duration.elapsed or not (minutes and week and first and last):
            return False
        return calendar.open_days(first, last) - minutes / (sum(week) / len(week)) >= 2

    def _days(self, span: Span, calendar: SourceCalendar | None) -> float:
        if span.elapsed:
            return elapsed_days(span.minutes)
        return working_days(span.minutes, calendar, self.plan.minutes_per_day)

    def _task(
        self, row: TaskRow, task_id: str, calendar: SourceCalendar | None, demands: list[Demand]
    ) -> Task:
        exact = self._days(row.duration, calendar)
        duration = round(exact)
        if exact > 0 and duration == 0:
            duration = 1
            self.note(
                "DURATION_ROUNDED",
                "approximated",
                task_id,
                f"{task_id}: длительность < 1 раб. дня округлена до 1",
            )
        elif row.duration.elapsed:
            self.note(
                "ELAPSED_DURATION",
                "approximated",
                task_id,
                f"{task_id}: календарная длительность приближена рабочими днями ({duration})",
            )
        else:
            self.report.rounded(exact, duration, label="длительность", object_id=task_id)
        if row.milestone and duration:
            self.note(
                "MILESTONE_WITH_DURATION",
                "info",
                task_id,
                f"{task_id}: отмечена вехой, но длится {duration} раб. дн. — перенесена как работа",
            )
        planned, actual, baseline = row.planned, row.actual, row.baseline
        if not duration:
            planned, actual, baseline = planned.event(), actual.event(), baseline.event()
            if planned.finish is not None and is_morning(planned.finish):
                self.mornings.add(task_id)
        status = self._status(task_id, row.percent or 0, actual, milestone=not duration)
        remaining = None
        if status is TaskStatus.IN_PROGRESS and row.left.minutes:
            left = self._days(row.left, calendar)
            remaining = max(1, round(left))
            if not row.left.elapsed:
                self.report.rounded(left, remaining, label="остаток", object_id=task_id)
        approved = baseline if all(baseline) else planned
        return Task(
            id=task_id,
            project_id=self.code,
            wbs_id=None if row.parent in (None, PROJECT) else self.id(f"w{row.parent}"),
            name=row.name or task_id,
            duration_wd=duration,
            kind=TaskKind.WORK if duration else TaskKind.MILESTONE,
            demands=demands if duration else [],
            deadline=row.deadline if self.deadline_hard else None,
            due_date=None if self.deadline_hard else row.deadline,
            status=status,
            remaining_wd=remaining,
            percent_complete=stored_percent(status, row.percent),
            actual_start=actual.days[0] if status is not TaskStatus.PLANNED else None,
            actual_finish=actual.days[1] if status is TaskStatus.DONE else None,
            planned_start=planned.days[0],
            planned_finish=planned.days[1],
            baseline_start=baseline.days[0],
            baseline_finish=baseline.days[1],
            domain_attributes={self.uid_name: row.uid, "wbs": row.wbs},
            **(approved.inside_a_day if duration else {}),
            **constrained(
                row.constraint,
                row.constraint_date,
                named=row.constraint,
                task_id=task_id,
                status=status,
                held=approved.days[0],
                report=self.report,
                rules=self.rules,
            ),
        )

    def _status(self, task_id: str, percent: float, actual: Moments, *, milestone: bool) -> TaskStatus:
        if all(actual) and (percent >= 100 or milestone):  # an actual date is all an event has
            return TaskStatus.DONE
        if actual.start and percent < 100:
            return TaskStatus.IN_PROGRESS
        if percent > 0:
            self.report.without_dates(task_id, percent)
        return TaskStatus.PLANNED

    # ---------- links ----------

    def _links(self) -> None:
        """Links between tasks first: they tell which tasks of a stage begin it and which end it."""
        stages = []
        for row in self.plan.tasks:
            if row.uid == PROJECT or not (row.summary or self.id(row.uid) in self.tasks):
                continue
            for link in row.links:
                source = self._source(row, link)
                if source is None:
                    continue
                if source.summary or row.summary:
                    stages.append((source, row, link))
                else:
                    self._link(self.id(source.uid), self.id(row.uid), link.type, self._lag(source, row, link))
        # An inner stage before the one around it, whose edges its links may narrow.
        for source, row, link in sorted(stages, key=lambda item: -min(item[0].level, item[1].level)):
            self._link_stage(source, row, link)

    def _source(self, row: TaskRow, link: LinkRow) -> TaskRow | None:
        """The predecessor of a link, or None when it is not among the tasks of this plan."""
        source = self.rows.get(link.predecessor)
        file = link.elsewhere if source is None else source.elsewhere
        if source is not None and file is None:
            return source if source.summary or source.active else None  # a link of an inactive task is off
        successor = self.id(row.uid)
        if file is None:
            text = f"предшественника {link.predecessor} в плане нет — связь пропущена"
        else:
            text = (
                f"предшественник {link.predecessor} планируется в другом файле{_in(file)} — связь пропущена. "
                "Задайте её в таблице межпроектных связей (--links)"
            )
        self.note("PREDECESSOR_MISSING", "skipped", successor, f"{successor}: {text}")
        return None

    def _lag(self, source: TaskRow, row: TaskRow, link: LinkRow) -> int:
        edge = f"{self.id(source.uid)}->{self.id(row.uid)}"
        if link.percent is not None:
            known = self.tasks.get(self.id(source.uid))
            length = known.duration_wd if known else self._days(source.duration, self.plan.calendar)
            exact = length * link.percent / 100
        else:
            exact = self._days(link.lag, self.plan.calendar)
        lag = round(exact)
        if link.percent is None and link.lag.elapsed:
            self.note(
                "ELAPSED_LAG",
                "approximated",
                edge,
                f"{edge}: календарный лаг приближён рабочими днями ({lag})",
            )
        else:
            self.report.rounded(exact, lag, label="задержка", object_id=edge)
        return lag

    def _link(self, src: str, dst: str, kind: DependencyType, lag: int) -> None:
        if (src, dst, kind, lag) in self.links:
            return
        link = Dependency(src_task_id=src, dst_task_id=dst, type=kind, lag_wd=lag)
        self.links[src, dst, kind, lag] = link
        self.out_of[src].append(link)
        self.into[dst].append(link)

    def _link_stage(self, source: TaskRow, row: TaskRow, link: LinkRow) -> None:
        """A link of a stage as links of its tasks.

        A stage starts with the first of its tasks and ends with the last. "Not before the end of
        the stage" and "the stage not before" bind every task; "not before the start of the stage"
        binds one, and which one is known only when a single task begins it.
        """
        firsts = self._edge(source, last=link.type in _FROM_FINISH)
        thens = self._edge(row, last=link.type in _TO_FINISH)
        edge = f"{self.id(source.uid)}->{self.id(row.uid)}"
        inside = not set(self._members(source)).isdisjoint(self._members(row))
        if (
            inside
            or (len(firsts) > 1 and link.type not in _FROM_FINISH)
            or (len(thens) > 1 and link.type in _TO_FINISH)
        ):
            self.note(
                "SUMMARY_LINK_SKIPPED",
                "skipped",
                edge,
                f"{edge}: связь {link.type.value} суммарной задачи пропущена (свяжите листовые работы)",
            )
            return
        # The start of work under way is a fact, and so is the finish of finished work.
        ahead = {TaskStatus.PLANNED}
        if link.type in _TO_FINISH:
            ahead.add(TaskStatus.IN_PROGRESS)
        thens = [task_id for task_id in thens if self.tasks[task_id].status in ahead]
        if not firsts or not thens:
            return
        lag = self._lag(source, row, link)
        for src in firsts:
            for dst in thens:
                self._link(src, dst, link.type, lag)
        self.note(
            "SUMMARY_LINK_MOVED",
            "info",
            edge,
            f"{edge}: связь {link.type.value} суммарной задачи перенесена на её работы: "
            f"{listed(firsts)} -> {listed(thens)}",
        )

    def _members(self, row: TaskRow) -> list[str]:
        return self.under.get(row.uid, []) if row.summary else [self.id(row.uid)]

    def _edge(self, row: TaskRow, *, last: bool) -> list[str]:
        """The tasks that can end a stage (``last``) or begin it.

        The others are bound to one of these by a link inside the stage: they finish no later or
        start no earlier. A link of work already started holds nothing, so it does not count.
        """
        members = self._members(row)
        inside = set(members)

        def bound(task_id: str) -> bool:
            links = self.out_of[task_id] if last else self.into[task_id]
            kinds = _FROM_FINISH if last else (DependencyType.FS, DependencyType.SS)
            for link in links:
                other = link.dst_task_id if last else link.src_task_id
                if (
                    link.type in kinds
                    and link.lag_wd >= 0
                    and other in inside
                    and self.tasks[other].status is TaskStatus.PLANNED
                ):
                    return True
            return False

        return [task_id for task_id in members if not bound(task_id)] or members

    def _summary_dates(self) -> None:
        """Dates of a stage as dates of the tasks that begin or end it."""
        for row in self.plan.tasks:
            if not row.summary or row.uid == PROJECT:
                continue
            node = self.id(f"w{row.uid}")
            if row.constraint == "SNET":
                self._bound(row, "earliest_start", row.constraint_date, "начало не раньше")
            elif row.constraint == "FNLT":
                self._bound(row, "latest_finish", row.constraint_date, "окончание не позже")
            elif row.constraint != "ASAP":
                self.note(
                    "CONSTRAINT_UNSUPPORTED",
                    "skipped",
                    node,
                    f"{node}: ограничение {row.constraint} суммарной задачи «{row.name}» не поддерживается "
                    "и проигнорировано",
                )
            due = "deadline" if self.deadline_hard else "due_date"
            self._bound(row, due, row.deadline, "директивный срок" if self.deadline_hard else "плановый срок")

    def _bound(self, row: TaskRow, name: str, when: date | None, said: str) -> None:
        if when is None:
            return
        starts = name == "earliest_start"
        ids = [
            task_id
            for task_id in self._edge(row, last=not starts)
            if self.tasks[task_id].status is not TaskStatus.DONE
        ]
        for task_id in ids:
            own = getattr(self.tasks[task_id], name)
            tight = when if own is None else max(own, when) if starts else min(own, when)
            self.tasks[task_id] = self.tasks[task_id].model_copy(update={name: tight})
        if not ids:
            return
        # Lateness against a planned date is counted by task, so a stage that ends with several counts more.
        several = name == "due_date" and len(ids) > 1
        self.note(
            "SUMMARY_DATE_MOVED",
            "approximated" if several else "info",
            self.id(f"w{row.uid}"),
            f"суммарная задача «{row.name}»: {said} {when:%d.%m.%Y} перенесено на её работы: {listed(ids)}"
            + (". Опоздание считается по каждой из них" if several else ""),
        )

    # ---------- resources ----------

    def _resources(self) -> None:
        for row in self.plan.resources:
            if row.kind is None:
                self.note(
                    "MATERIAL_RESOURCE",
                    "skipped",
                    row.name,
                    f"ресурс {row.name}: материальный/затратный ресурс пропущен",
                )
                continue
            units, fewer = self._units(row)
            crew = row.kind is ResourceKind.PERSON and units > FTE_UNITS
            resource = Resource(
                id=self.id(f"r{row.uid}"),
                kind=ResourceKind.GROUP if crew else row.kind,
                code=row.name,
                name=row.name,
                capacity_units=units,
                units_per_piece=None if row.kind is ResourceKind.PERSON else FTE_UNITS,
            )
            self.resources[row.uid] = resource
            if fewer:
                self.fewer_units[resource.id] = fewer

    def _units(self, row: ResourceRow) -> tuple[int, list[Units]]:
        """The most units of a resource from the day planning starts on, and the days with fewer."""

        def units(share: float) -> int:
            return self.report.units(share, label="мощность", object_id=row.name)

        shares = {
            share: units(share) if share > 0 else 0 for share in dict.fromkeys(row[2] for row in row.by_date)
        }
        begin = self.plan.status_date or self.plan.start
        most, fewer = supply([Units(first, last, shares[share]) for first, last, share in row.by_date], begin)
        if most:
            return most, fewer
        return units(row.share), [Units(begin or date.min, date.max, 0)] if row.by_date else []

    def _demands(self) -> tuple[dict[str, list[Demand]], dict[str, list[SourceCalendar]]]:
        """What each task takes and the calendars of those who do it, by the uid of the task."""
        demands: dict[str, list[Demand]] = defaultdict(list)
        calendars: dict[str, list[SourceCalendar]] = defaultdict(list)
        shorter: dict[str, list[tuple[str, float, float]]] = defaultdict(list)
        for item in self.plan.assignments:
            resource, row = self.resources.get(item.resource), self.rows.get(item.task)
            if resource is None or row is None or not (row.summary or self._is_planned_here(row)):
                continue
            task_id = self.id(item.task)
            if row.summary:
                self.note(
                    "SUMMARY_ASSIGNMENT",
                    "skipped",
                    task_id,
                    f"{resource.name}: назначение на суммарную задачу «{row.name}» пропущено — назначьте "
                    "ресурс на её работы",
                )
                continue
            units = self.report.units(item.share, label="назначение", object_id=task_id)
            if units > resource.capacity_units:
                self.note(
                    "ASSIGNMENT_CLAMPED",
                    "clamped",
                    task_id,
                    f"{task_id}: назначение {resource.code} {units / FTE_UNITS:g} > MaxUnits, ограничено",
                )
                units = resource.capacity_units
            demands[item.task].append(Demand(resource_id=resource.id, units=units))
            calendar = self.resource_rows[item.resource].calendar or self.plan.calendar
            if calendar is not None:
                calendars[item.task].append(calendar)
            whole = 0.0 if row.duration.elapsed or row.actual.start else item.share * row.duration.minutes
            if item.work is not None and item.work < 0.9 * whole:
                shorter[resource.name].append((task_id, item.work, whole))
        for name, assignments in shorter.items():
            self.report.shorter(name, assignments)
        return demands, calendars


def _in(file: str) -> str:
    return f" ({file})" if file else ""
