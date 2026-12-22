"""The accepted plan as an XML file of MS Project (MSPDI).

Every task is scheduled by hand: MS Project shows the dates that passed the check and does not move
them. The file also carries what the plan rests on: the calendar with its holidays, the leave of
people and the repairs of stands, who does each task, the links and the bounds. What MS Project has
no field for (the longest lag, a link that may give way, a changeover, the reason of a shift) goes
into the notes of the task.

MS Project reads the elements of a file in the order of its schema, and the fields below stand in it.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET  # noqa: S405 - used for writing only
from collections import Counter, defaultdict
from datetime import date
from itertools import pairwise
from pathlib import Path
from typing import NamedTuple

from synaps_programplan.calendar import DayCounter, WorkCalendar
from synaps_programplan.io import xml_text
from synaps_programplan.io.calendars import ONE_DAY, dates, runs
from synaps_programplan.io.mspdi import LINK_TYPES, NS
from synaps_programplan.model import (
    CalendarBase,
    CapacityException,
    Dependency,
    DependencyType,
    ExceptionReason,
    OKRProgram,
    Resource,
    Task,
    TaskStatus,
    event_day,
    required_changeover,
)
from synaps_programplan.result import PlanResult, TaskPlan

DAY_MINUTES = 480
_SHIFTS = (("09:00:00", "13:00:00"), ("14:00:00", "18:00:00"))
_LINK_CODES = {kind: code for code, kind in LINK_TYPES.items()}
_CALENDARS = {
    CalendarBase.RU_PRODUCTION: "Производственный календарь РФ",
    CalendarBase.FIVE_DAY: "Пятидневная неделя",
    CalendarBase.SEVEN_DAY: "Семидневная неделя",
}
_CLOSED = {
    ExceptionReason.VACATION: "отпуск",
    ExceptionReason.MAINTENANCE: "ремонт",
    ExceptionReason.BOOKED_EXTERNAL: "внешняя бронь",
    ExceptionReason.OTHER: "недоступен",
}
# Constraints of MS Project: as soon as possible, must start on, start no earlier than.
_ASAP, _MSO, _SNET = 0, 2, 4
_TEXT1 = 188743731  # the first text column of a task that a user can name
_NOBODY = -65535  # stands for the resource in an assignment without one
_SINCE_EVER, _FOR_EVER = "1984-01-01T00:00:00", "2049-12-31T23:59:00"

# An OKR and the stages from it down to one of them, by their ids.
Stage = tuple[str, ...]


class _Special(NamedTuple):
    """Days that work or do not, unlike their days of the week."""

    start: date
    end: date
    works: bool
    name: str


class _Moment(NamedTuple):
    """The morning or the evening of a day: work lasts from one to the other."""

    day: date
    evening: bool = False

    def __str__(self) -> str:
        return f"{self.day}T{18 if self.evening else '09'}:00:00"


class _Line(NamedTuple):
    """A row of the task list: an OKR or a stage, or a task with its place in the plan."""

    uid: int
    number: str
    stage: Stage
    row: TaskPlan | None = None


class _Length(NamedTuple):
    """Working days from the start of a task to its finish, and how many of them are behind."""

    days: int
    done: int
    finished: bool

    @property
    def percent(self) -> int:
        if self.finished:
            return 100
        return min(99, round(100 * self.done / self.days)) if self.days else 0


def write_plan_mspdi(program: OKRProgram, plan: PlanResult, path: Path) -> None:
    if not plan.outcome.ok:
        raise ValueError("only an accepted plan (outcome.ok) can be exported")
    ET.register_namespace("", NS)
    root = _Writer(program, plan).document()
    # Names come from imported files: a control character XML cannot hold would make the file
    # unreadable for MS Project and for the import.
    for element in root.iter():
        if element.text:
            element.text = xml_text(element.text)
    ET.indent(root)
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)


def _fill(node: ET.Element, **fields: object) -> ET.Element:
    """Children with the values of the fields, in the order given; None leaves a field out."""
    for tag, value in fields.items():
        if value is not None:
            ET.SubElement(node, f"{{{NS}}}{tag}").text = str(value)
    return node


def _add(parent: ET.Element, tag: str, **fields: object) -> ET.Element:
    return _fill(ET.SubElement(parent, f"{{{NS}}}{tag}"), **fields)


def _hours(minutes: int) -> str:
    return f"PT{minutes // 60}H{minutes % 60}M0S"


def _in_days(days: int) -> str:
    return _hours(days * DAY_MINUTES)


class _Writer:
    def __init__(self, program: OKRProgram, plan: PlanResult) -> None:
        self.program, self.plan = program, plan
        self.tasks = {task.id: task for task in program.tasks}
        self.calendars = {row.id: row for row in program.calendars}
        self.calendar = WorkCalendar.from_model(self.calendars[program.program.calendar_id])
        self.counter = DayCounter(self.calendar)
        self.stages = {row.id: row for row in program.wbs}
        self.staff = {row.id: (uid, row) for uid, row in enumerate(program.resources, start=1)}
        self.exceptions: dict[str, list[CapacityException]] = defaultdict(list)
        for exception in program.capacity_exceptions:
            self.exceptions[exception.resource_id].append(exception)
        self.under: dict[Stage, list[TaskPlan]] = defaultdict(list)
        self.lines = self._lines()
        self.uid = {line.row.task_id: line.uid for line in self.lines if line.row is not None}
        self.span = {row.task_id: self._span(row) for row in plan.tasks}
        self.length = {row.task_id: self._length(row) for row in plan.tasks}
        self.links, self.notes = self._links()
        self._note_the_rest()
        based = [row.reference_start for row in plan.tasks if row.reference_start is not None]
        self.first = min(program.program.horizon_start, *based, *(row.start for row in plan.tasks))

    def document(self) -> ET.Element:
        head = self.program.program
        week = sum(self._week(head.calendar_id))
        root = _fill(
            ET.Element(f"{{{NS}}}Project"),
            SaveVersion=14,
            Name=head.name,
            Title=head.name,
            Subject=f"Принятый план «{self.plan.label}», plan_hash {self.plan.evidence.get('plan_hash')}",
            ScheduleFromStart=1,
            StartDate=_Moment(self.first),
            FinishDate=max((finish for _, finish in self.span.values()), default=None),
            CalendarUID=1,
            DefaultStartTime=_SHIFTS[0][0],
            DefaultFinishTime=_SHIFTS[-1][-1],
            MinutesPerDay=DAY_MINUTES,
            MinutesPerWeek=DAY_MINUTES * week,
            DaysPerMonth=4 * week,
            DurationFormat=7,
            WorkFormat=2,
            WeekStartDay=1,
            StatusDate=_Moment(head.planning_start),
        )
        columns = _add(root, "ExtendedAttributes")
        _add(columns, "ExtendedAttribute", FieldID=_TEXT1, FieldName="Text1", Alias="Код работы")
        calendars, tasks = _add(root, "Calendars"), _add(root, "Tasks")
        resources, assignments = _add(root, "Resources"), _add(root, "Assignments")
        self._write_resources(calendars, resources)
        for line in self.lines:
            if line.row is None:
                self._write_stage(tasks, line)
            else:
                self._write_task(tasks, line, line.row)
                self._write_assignments(assignments, line, line.row)
        return root

    # ---------- the list of tasks ----------

    def _lines(self) -> list[_Line]:
        """OKRs in the order of the program, stages as they are nested, their own tasks first."""
        okrs = {row.id: place for place, row in enumerate(self.program.projects)}
        stages = {row.id: place for place, row in enumerate(self.program.wbs)}
        order = {row.id: place for place, row in enumerate(self.program.tasks)}
        path = {row.task_id: self._path(self.tasks[row.task_id]) for row in self.plan.tasks}

        def place(row: TaskPlan) -> tuple[int, ...]:
            okr, *inner = path[row.task_id]
            return okrs[okr], *(stages[key] for key in inner), -1, order[row.task_id]

        lines: list[_Line] = []
        number: list[int] = []
        before: Stage = ()
        for row in sorted(self.plan.tasks, key=place):
            here = path[row.task_id]
            for depth in range(1, len(here) + 1):
                self.under[here[:depth]].append(row)
            same = 0
            while same < min(len(before), len(here)) and before[same] == here[same]:
                same += 1
            for depth in range(same, len(here) + 1):
                number = [*number[:depth], (number[depth] if depth < len(number) else 0) + 1]
                last = depth == len(here)
                said = ".".join(map(str, number))
                lines.append(_Line(len(lines) + 1, said, here[: depth + 1], row if last else None))
            before = here
        return lines

    def _path(self, task: Task) -> Stage:
        inner: list[str] = []
        node = self.stages.get(task.wbs_id or "")
        # A stage of another OKR ends the way up, and so does a loop of stages.
        while node is not None and node.project_id == task.project_id and node.id not in inner:
            inner.insert(0, node.id)
            node = self.stages.get(node.parent_id or "")
        return task.project_id, *inner

    def _write_stage(self, parent: ET.Element, line: _Line) -> None:
        """An OKR or a stage. MS Project counts its dates and percent again from its tasks."""
        rows = self.under[line.stage]
        start = min(self.span[row.task_id][0] for row in rows)
        finish = max(self.span[row.task_id][1] for row in rows)
        lengths = [self.length[row.task_id] for row in rows]
        whole = _Length(
            sum(row.days for row in lengths),
            sum(row.done for row in lengths),
            all(row.finished for row in lengths),
        )
        code, name, deadline, due = self._said_stage(line.stage)
        late = self._between(_Moment(due, evening=True), finish) if due else 0
        node = self._write_line(parent, line, name, (start, finish), self._between(start, finish))
        _fill(
            node,
            PercentComplete=whole.percent,
            Deadline=deadline and _Moment(deadline, evening=True),
            Notes=due and _said_due(due, late),
        )
        _add(node, "ExtendedAttribute", FieldID=_TEXT1, Value=code)
        self._write_baseline(node, rows)

    @staticmethod
    def _write_line(
        parent: ET.Element, line: _Line, name: str, span: tuple[_Moment, _Moment], days: int
    ) -> ET.Element:
        """The fields an OKR, a stage and a task have in common."""
        return _add(
            parent,
            "Task",
            UID=line.uid,
            ID=line.uid,
            Name=name,
            Active=1,
            Manual=int(line.row is not None),
            Type=1,
            IsNull=0,
            WBS=line.number,
            OutlineNumber=line.number,
            OutlineLevel=line.number.count(".") + 1,
            Start=span[0],
            Finish=span[1],
            Duration=_in_days(days),
            DurationFormat=7,
            Milestone=int(line.row is not None and line.row.is_milestone),
            Summary=int(line.row is None),
        )

    def _said_stage(self, stage: Stage) -> tuple[str, str, date | None, date | None]:
        """The code, the name, the directive and the planned date of an OKR or a stage."""
        if len(stage) == 1:
            okr = next(row for row in self.program.projects if row.id == stage[0])
            return okr.code, f"{okr.code} {okr.name}", okr.deadline, okr.due_date
        node = self.stages[stage[-1]]
        return node.code, node.name, None, None

    def _write_task(self, parent: ET.Element, line: _Line, row: TaskPlan) -> None:
        task, length = self.tasks[row.task_id], self.length[row.task_id]
        start, finish = self.span[row.task_id]
        open_yet, bound = row.status is TaskStatus.PLANNED, _ASAP
        day: _Moment | None = None
        if open_yet and task.pinned:
            bound, day = _MSO, start
        elif open_yet and task.earliest_start is not None:
            bound, day = _SNET, _Moment(task.earliest_start)
        node = self._write_line(parent, line, row.name, (start, finish), length.days)
        _fill(
            node,
            PercentComplete=length.percent,
            ActualStart=None if open_yet else start,
            ActualFinish=finish if length.finished else None,
            ActualDuration=_in_days(length.done),
            RemainingDuration=_in_days(length.days - length.done),
            ConstraintType=bound,
            ConstraintDate=day,
            Deadline=task.hard_finish and _Moment(task.hard_finish, evening=True),
            Notes="\n".join(self.notes[row.task_id]) or None,
            PhysicalPercentComplete=task.progress_percent(),
        )
        for edge in self.links[row.task_id]:
            _add(
                node,
                "PredecessorLink",
                PredecessorUID=self.uid[edge.src_task_id],
                Type=_LINK_CODES[edge.type],
                CrossProject=0,
                LinkLag=edge.lag_wd * DAY_MINUTES * 10,  # tenths of a minute
                LagFormat=7,
            )
        _add(node, "ExtendedAttribute", FieldID=_TEXT1, Value=row.task_id)
        self._write_baseline(node, [row])
        _fill(node, ManualStart=start, ManualFinish=finish, ManualDuration=_in_days(length.days))

    def _write_baseline(self, node: ET.Element, rows: list[TaskPlan]) -> None:
        """The approved dates; those of a stage only when every task of it has them."""
        spans = [
            (_Moment(row.reference_start, task.closes_day), _Moment(row.reference_finish, not task.opens_day))
            for row in rows
            if row.reference_start is not None and row.reference_finish is not None
            for task in (self.tasks[row.task_id],)
        ]
        if len(spans) < len(rows):
            return
        start, finish = min(first for first, _ in spans), max(last for _, last in spans)
        length = _in_days(self._between(start, finish))
        _add(node, "Baseline", Number=0, Start=start, Finish=finish, Duration=length, DurationFormat=7)

    def _span(self, row: TaskPlan) -> tuple[_Moment, _Moment]:
        """From the morning of the first day to the evening of the last; a milestone is one of the two.

        A milestone before the first working day of the plan has the morning of that day whichever
        it is: work after it starts then.
        """
        if not row.is_milestone:
            return _Moment(row.start), _Moment(row.finish, evening=True)
        closes = self.tasks[row.task_id].closes_day
        when = _Moment(row.finish, closes and (row.status is not TaskStatus.PLANNED or row.end_index > 0))
        return when, when

    def _length(self, row: TaskPlan) -> _Length:
        days, finished = self._between(*self.span[row.task_id]), row.status is TaskStatus.DONE
        if row.is_milestone:
            return _Length(0, 0, finished)
        left = 0 if finished else row.end_index - row.start_index
        days = max(1, days, left)  # work done on days off alone still took a day
        return _Length(days, days - left, finished)

    def _between(self, first: _Moment, last: _Moment) -> int:
        """Working days from one moment to the other."""

        def before(moment: _Moment) -> int:
            count = self.counter.boundary_after if moment.evening else self.counter.ordinal_on_or_after
            return count(max(moment.day, self.counter.origin))

        return max(0, before(last) - before(first))

    # ---------- links and notes ----------

    def _links(self) -> tuple[dict[str, list[Dependency]], dict[str, list[str]]]:
        """The links MS Project can hold, by the task they lead to, and the others in words.

        It has one link between two tasks and every link of it holds. Of several the one that binds
        the plan most is kept.
        """
        rows = {row.task_id: row for row in self.plan.tasks}
        pairs: dict[tuple[str, str], list[Dependency]] = defaultdict(list)
        links: dict[str, list[Dependency]] = defaultdict(list)
        notes: dict[str, list[str]] = defaultdict(list)

        def slack(edge: Dependency) -> int:
            src, dst = rows[edge.src_task_id], rows[edge.dst_task_id]
            begin = src.end_index if edge.type in (DependencyType.FS, DependencyType.FF) else src.start_index
            end = dst.end_index if edge.type in (DependencyType.FF, DependencyType.SF) else dst.start_index
            day = event_day(edge, self.tasks[edge.src_task_id], self.tasks[edge.dst_task_id])
            return end - begin - day - edge.lag_wd

        for edge in self.program.dependencies:
            if edge.hard:
                pairs[edge.src_task_id, edge.dst_task_id].append(edge)
        kept = {pair: min(edges, key=slack) for pair, edges in pairs.items()}
        for edge in self.program.dependencies:
            name, said = self.tasks[edge.src_task_id].name, notes[edge.dst_task_id]
            chosen = kept.get((edge.src_task_id, edge.dst_task_id))
            if edge is chosen:
                links[edge.dst_task_id].append(edge)
            elif chosen is None or (edge.type, edge.lag_wd) != (chosen.type, chosen.lag_wd):
                said.append(_said_link(edge, name, "не раньше", edge.lag_wd))
            if edge.max_lag_wd is not None:
                said.append(_said_link(edge, name, "не позже", edge.max_lag_wd))
        return links, notes

    def _note_the_rest(self) -> None:
        """Why a task moved, its planned date, the way it is done, the changeover before it."""
        said = [(row.task_id, row.text) for row in self.plan.explanations]
        for held in self.plan.kpi.milestones if self.plan.kpi else []:
            if held.target is not None and not held.hard:
                said.append((held.task_id, _said_due(held.target, held.lateness_wd)))
        for row in self.plan.tasks:
            if row.mode_code is not None:
                said.append((row.task_id, f"Способ исполнения: {row.mode_code}."))
        for task_id, text in reversed([*said, *self._changeovers()]):
            self.notes[task_id].insert(0, text)

    def _changeovers(self) -> list[tuple[str, str]]:
        states = {row.id: row for row in self.program.stand_states}
        names = {row.id: row.name for row in self.program.resources}
        jobs: dict[str, list[TaskPlan]] = defaultdict(list)
        for row in self.plan.tasks:
            state = states.get(self.tasks[row.task_id].stand_state_id or "")
            if state is not None and row.status is not TaskStatus.DONE:
                jobs[state.resource_id].append(row)
        said = []
        for stand, rows in jobs.items():
            for before, row in pairwise(sorted(rows, key=lambda item: item.start_index)):
                old, new = (states[self.tasks[item.task_id].stand_state_id or ""] for item in (before, row))
                days = required_changeover(self.program, stand, old.id, new.id)
                if days:
                    change = f"{days} р.д., {old.code} → {new.code}"
                    said.append(
                        (row.task_id, f"Перед работой переналадка стенда «{names[stand]}»: {change}.")
                    )
        return said

    # ---------- resources ----------

    def _write_resources(self, calendars: ET.Element, parent: ET.Element) -> None:
        """Base calendars first, then every resource with a calendar of its own, as MS Project has it."""
        used = {self.program.program.calendar_id: 1}
        for resource in self.program.resources:
            if resource.calendar_id is not None:
                used.setdefault(resource.calendar_id, len(used) + 1)
        kinds = Counter(self.calendars[key].base for key in used)
        for key, uid in used.items():
            base_of = self.calendars[key].base
            name = _CALENDARS[base_of] + ("" if kinds[base_of] == 1 else f" ({key})")
            _write_calendar(calendars, uid, name, self._special(key), week=self._week(key))
        names = Counter(_resource_name(row.name).casefold() for row in self.program.resources)
        skills = {row.id: row.name for row in self.program.skills}
        for uid, resource in self.staff.values():
            name = _resource_name(resource.name)
            if names[name.casefold()] > 1:  # two resources of one name would be one after an import
                name = f"{name} ({_resource_name(resource.id)})"
            own, base = len(used) + uid, used[resource.calendar_id or self.program.program.calendar_id]
            closed, fewer = self._absences(resource)
            _write_calendar(calendars, own, name, closed, base=base)
            able = ", ".join(skills[key] for key in resource.skills)
            node = _add(
                parent,
                "Resource",
                UID=uid,
                ID=uid,
                Name=name,
                Type=1,
                IsNull=0,
                Code=resource.code,
                Group=resource.org_unit,
                MaxUnits=_share(resource, resource.capacity_units),
                CalendarUID=own,
                Notes=f"Компетенции: {able}" if able else None,
            )
            if fewer:
                self._write_periods(node, resource, fewer)

    def _week(self, calendar_id: str) -> tuple[bool, ...]:
        """Which days of the week work, from Monday on."""
        every = self.calendars[calendar_id].base is CalendarBase.SEVEN_DAY
        return tuple(every or day < 5 for day in range(7))

    def _special(self, calendar_id: str) -> list[_Special]:
        """Holidays and the days that work instead, up to the end of the horizon."""
        calendar = WorkCalendar.from_model(self.calendars[calendar_id])
        week = self._week(calendar_id)
        days = {
            day: works
            for day in dates(self.first, self.program.program.horizon_end)
            if (works := calendar.is_workday(day)) is not week[day.weekday()]
        }
        return [
            _Special(start, end, works, "Рабочий день" if works else "Нерабочий день")
            for start, end, works in runs(days, calendar.is_workday)
        ]

    def _absences(self, resource: Resource) -> tuple[list[_Special], list[tuple[date, date, int]]]:
        """The days a resource is away and why, and the days on which it has fewer units."""
        closed: dict[date, ExceptionReason] = {}
        fewer: dict[date, int] = {}
        for row in self.exceptions[resource.id]:
            if row.units_available >= resource.capacity_units:
                continue
            for day in dates(max(row.start, self.first), min(row.end, self.program.program.horizon_end)):
                if row.units_available:
                    fewer[day] = min(fewer.get(day, row.units_available), row.units_available)
                else:
                    closed.setdefault(day, row.reason)
        works = self.calendar.is_workday
        return (
            [_Special(start, end, False, _CLOSED[why]) for start, end, why in runs(closed, works)],
            runs(fewer, works),
        )

    @staticmethod
    def _write_periods(node: ET.Element, resource: Resource, fewer: list[tuple[date, date, int]]) -> None:
        """Units by dates; MS Project takes a day without a period for a day without units."""
        periods, since, whole = _add(node, "AvailabilityPeriods"), _SINCE_EVER, resource.capacity_units
        rows: list[tuple[str, str, int]] = []
        for start, end, units in fewer:
            rows.append((since, f"{start - ONE_DAY}T23:59:00", whole))
            rows.append((f"{start}T00:00:00", f"{end}T23:59:00", units))
            since = f"{end + ONE_DAY}T00:00:00"
        for first, last, units in [*rows, (since, _FOR_EVER, whole)]:
            if first < last:
                period = _add(periods, "AvailabilityPeriod", AvailableFrom=first, AvailableTo=last)
                _fill(period, AvailableUnits=_share(resource, units))

    def _write_assignments(self, parent: ET.Element, line: _Line, row: TaskPlan) -> None:
        """Who does the task: resources of the way chosen and the people named for its skills.

        MS Project counts the progress of a task from its assignments, so started work without
        resources has one too, to nobody.
        """
        length, (start, finish) = self.length[row.task_id], self.span[row.task_id]
        started = row.status is not TaskStatus.PLANNED
        taken: Counter[str] = Counter()
        for demand in self.tasks[row.task_id].demands_for(row.mode_code):
            who = demand.resource_id or row.bound.get(demand.skill_id or "")
            if who is not None:  # who did finished work that needed a skill the program does not say
                taken[who] += demand.units
        given = [(*self.staff[who], units) for who, units in taken.items()]
        minutes = [
            (uid, _share(resource, units), DAY_MINUTES * units // resource.units_in_one)
            for uid, resource, units in given
        ]
        if started and not minutes:
            minutes = [(_NOBODY, "1.00", DAY_MINUTES)]
        for uid, units, a_day in sorted(minutes):
            _add(
                parent,
                "Assignment",
                UID=len(parent) + 1,
                TaskUID=line.uid,
                ResourceUID=uid,
                PercentWorkComplete=length.percent,
                ActualFinish=finish if length.finished else None,
                ActualStart=start if started else None,
                ActualWork=_hours(a_day * length.done),
                Finish=finish,
                RemainingWork=_hours(a_day * (length.days - length.done)),
                Start=start,
                Units=units,
                Work=_hours(a_day * length.days),
            )


def _share(resource: Resource, units: int) -> str:
    """1.00 is one full-time person or one piece."""
    return f"{units / resource.units_in_one:.2f}"


def _resource_name(name: str) -> str:
    """MS Project takes no brackets and no list separators, «,» or «;», in the name of a resource."""
    return re.sub(r"\s+", " ", re.sub(r"[,;]", " ", name.replace("[", "(").replace("]", ")"))).strip()


def _said_due(due: date, late: int) -> str:
    if late:
        return f"Опоздание к плановому сроку {due:%d.%m.%Y} на {late} р.д."
    return f"Плановый срок {due:%d.%m.%Y}."


def _said_link(edge: Dependency, name: str, bound: str, lag: int) -> str:
    """«Начать не позже чем через 5 р.д. после окончания «Сборка».»"""
    verb = "закончить" if edge.type in (DependencyType.FF, DependencyType.SF) else "начать"
    event = "окончания" if edge.type in (DependencyType.FS, DependencyType.FF) else "начала"
    if lag > 0:
        bound = f"{bound} чем через {lag} р.д. после"
    elif lag < 0:
        bound = f"{bound} чем за {-lag} р.д. до"
    said = f"{verb} {bound} {event} «{name}»."
    return said[0].upper() + said[1:] if edge.hard else f"Желательно {said}"


def _write_calendar(
    parent: ET.Element,
    uid: int,
    name: str,
    special: list[_Special],
    *,
    base: int | None = None,
    week: tuple[bool, ...] = (),
) -> None:
    """A calendar with a week of its own, or one that follows its ``base``.

    Days unlike the week are written twice, as MS Project does: programs that keep to the format of
    2003 look for them among the days of the week.
    """
    node = _add(
        parent,
        "Calendar",
        UID=uid,
        Name=name[:51],  # MS Project takes no more
        IsBaseCalendar=int(base is None),
        IsBaselineCalendar=0,
        BaseCalendarUID=-1 if base is None else base,
    )
    if not (week or special):
        return
    days = _add(node, "WeekDays")
    for kind in range(1, len(week) + 1):  # 1 is Sunday
        works = week[(kind + 5) % 7]
        _write_shifts(_add(days, "WeekDay", DayType=kind, DayWorking=int(works)), works)
    for row in special:
        day = _add(days, "WeekDay", DayType=0, DayWorking=int(row.works))
        _write_period(day, row)
        _write_shifts(day, row.works)
    rows = _add(node, "Exceptions") if special else node
    for row in special:
        item = _add(rows, "Exception", EnteredByOccurrences=0)
        _write_period(item, row)
        length = (row.end - row.start).days + 1
        _fill(item, Occurrences=length, Name=row.name, Type=1, DayWorking=int(row.works))
        _write_shifts(item, row.works)


def _write_period(node: ET.Element, days: _Special) -> None:
    _add(node, "TimePeriod", FromDate=f"{days.start}T00:00:00", ToDate=f"{days.end}T23:59:00")


def _write_shifts(node: ET.Element, works: bool) -> None:
    if works:
        times = _add(node, "WorkingTimes")
        for start, end in _SHIFTS:
            _add(times, "WorkingTime", FromTime=start, ToTime=end)
