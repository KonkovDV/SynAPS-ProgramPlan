"""What a reader of MS Project or Primavera files hands over: a project and what it lost.

Both programs know the same eight date constraints; they are named here the way MS Project does:
ASAP and ALAP, as soon and as late as possible; MSO and MFO, must start and must finish on a date;
SNET, SNLT, FNET and FNLT, start or finish no earlier or no later than it.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any, NamedTuple

from synaps_programplan.io.calendars import SourceCalendar, Units
from synaps_programplan.model import (
    FTE_UNITS,
    Dependency,
    Resource,
    Task,
    TaskStatus,
    WBSNode,
    is_morning,
)
from synaps_programplan.wording import listed

# By the numbers MS Project gives them.
CONSTRAINTS = ("ASAP", "ALAP", "MSO", "MFO", "SNET", "SNLT", "FNET", "FNLT")


def moment(text: str | None, *, end: bool = False) -> datetime | None:
    """``2026-10-05T09:00:00`` of MS Project or ``2026-10-05 09:00`` of Primavera.

    A date alone is the morning of its day or, at the ``end`` of work, its evening.
    """
    text = (text or "").strip()
    if not text:
        return None
    when = datetime.fromisoformat(text).replace(tzinfo=None)
    return when.replace(hour=18) if end and len(text) == len("2026-10-05") else when


class Moments(NamedTuple):
    """When a file has a task begin and end."""

    start: datetime | None = None
    finish: datetime | None = None

    def settled(self, night: bool) -> Moments:
        """The same, with a finish at 00:00 moved into the day it belongs to.

        In a plan with work until midnight (``night``) it is the end of the day before. In any other no
        work ends at 00:00: the file gives a date without a time.
        """
        start, finish = self
        if finish is None or finish.time() != time() or (night and start == finish):
            return self
        return Moments(start, finish + timedelta(minutes=-1 if night else 1439))

    def event(self, *, opens: bool = False) -> Moments:
        """The one moment of a milestone: the start of one that opens its day, the finish of any other."""
        when = (self.start or self.finish) if opens else (self.finish or self.start)
        return Moments(when, when)

    @property
    def days(self) -> tuple[date | None, date | None]:
        start, finish = self
        return None if start is None else start.date(), None if finish is None else finish.date()

    @property
    def inside_a_day(self) -> dict[str, Any]:
        """The fields of a task that keep its start after noon and its finish before noon."""
        start, finish = self
        found: dict[str, Any] = {}
        if start is not None and not is_morning(start):
            found["starts_at"] = start
        if finish is not None and is_morning(finish):
            found["ends_at"] = finish
        return found


class DateRule(NamedTuple):
    """A constraint that becomes bounds of the task once the calendar of the program is known."""

    task_id: str
    kind: str  # MSO, MFO, SNLT or FNET
    day: date


@dataclass
class ImportedProject:
    code: str
    name: str
    tasks: list[Task]
    wbs: list[WBSNode]
    dependencies: list[Dependency]
    resources: list[Resource]
    status_date: date | None
    start: date | None
    finish: date | None
    source_hash: str = ""
    # The date the whole project is due by: one that binds the plan or one it is measured against.
    deadline: date | None = None
    due_date: date | None = None
    # The calendar of the plan, None when the file has none.
    calendar: SourceCalendar | None = None
    # By resource id: its own calendar, and the days that have fewer units than its capacity.
    resource_calendars: dict[str, SourceCalendar] = field(default_factory=dict)
    fewer_units: dict[str, list[Units]] = field(default_factory=dict)
    # By task id: the calendar of a task that has one of its own.
    task_calendars: dict[str, SourceCalendar] = field(default_factory=dict)
    rules: list[DateRule] = field(default_factory=list)
    # By the id of work under way: the day the source plan goes on with it.
    resumes: dict[str, date] = field(default_factory=dict)
    # The milestones it has before noon.
    mornings: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class ImportLoss:
    """One thing the import did not carry across unchanged."""

    code: str
    object_id: str
    action: str
    message: str

    def as_dict(self) -> dict[str, str]:
        return {
            "code": self.code,
            "object_id": self.object_id,
            "action": self.action,
            "message": self.message,
        }


@dataclass
class ImportReport:
    notes: list[str] = field(default_factory=list)
    losses: list[ImportLoss] = field(default_factory=list)

    def note(
        self,
        text: str,
        *,
        code: str = "NOTE",
        object_id: str = "",
        action: str = "info",
    ) -> None:
        """``action`` is ``skipped``, ``approximated``, ``clamped`` or ``info``.

        Only ``info`` is allowed through ``--strict``. The others are losses.
        """
        self.notes.append(text)
        self.losses.append(ImportLoss(code=code, object_id=object_id, action=action, message=text))

    def rounded(
        self,
        exact: float,
        value: int,
        *,
        label: str,
        object_id: str,
        unit: str = "раб. дн.",
        code: str = "DURATION_ROUNDED",
    ) -> None:
        """Record that ``exact`` was stored as ``value``. A value that is already whole is no loss."""
        if abs(exact - value) > 1e-9:
            self.note(
                f"{object_id}: {label} {exact:g} {unit} округлено до {value} {unit}",
                code=code,
                object_id=object_id,
                action="approximated",
            )

    def units(self, share: float, *, label: str, object_id: str) -> int:
        """Tenths of a full-time unit; the least a resource or an assignment can have is one."""
        exact = share * FTE_UNITS
        units = max(1, round(exact))
        self.rounded(exact, units, label=label, unit="ед.", object_id=object_id, code="UNITS_ROUNDED")
        return units

    def without_dates(self, task_id: str, percent: float) -> None:
        self.note(
            f"{task_id}: выполнена на {percent:g} % без фактических дат — оставлена плановой",
            code="STATUS_WITHOUT_DATES",
            object_id=task_id,
            action="approximated",
        )

    def part_days(self, plan: str, tasks: Iterable[Task]) -> None:
        """Name the tasks that begin or end inside a day: a program counts whole days."""
        ids = [task.id for task in tasks if task.starts_at is not None or task.ends_at is not None]
        if ids:
            self.note(
                f"{plan}: в исходном плане работы начинаются или кончаются внутри дня ({len(ids)}): "
                f"{listed(ids)}. В программе работа занимает дни целиком, и следующая за ней начинается "
                "с нового дня",
                code="PART_DAY",
                object_id=plan,
                action="approximated",
            )

    def shorter(self, name: str, assignments: list[tuple[str, float, float]]) -> None:
        """Name the tasks a resource does part of: id, minutes of its work, minutes of the whole task."""
        said = [f"{task_id} — {_hours(work)} из {_hours(whole)} ч" for task_id, work, whole in assignments]
        self.note(
            f"{name}: занят не всю работу: {listed(said)}. В программе он занят с начала до конца работы",
            code="ASSIGNMENT_SHORTER",
            object_id=name,
            action="approximated",
        )

    def recounted(self, plan: str, calendar: SourceCalendar, task_ids: list[str]) -> None:
        """Name the work whose length was counted anew, because its week is not of five usual days."""
        self.note(
            f"{plan}: календарь «{calendar.name}» — {calendar.said} в неделю. Длительность пересчитана "
            f"в рабочие дни программы (пн–пт): {listed(task_ids)}",
            code="CALENDAR_WEEK",
            object_id=plan,
            action="approximated",
        )


def _hours(minutes: float) -> str:
    return f"{round(minutes / 60, 1):g}".replace(".", ",")


def constrained(
    kind: str,
    when: date | None,
    *,
    named: str,
    task_id: str,
    status: TaskStatus,
    held: date | None,
    report: ImportReport,
    rules: list[DateRule],
) -> dict[str, Any]:
    """The fields of a task that keep its date constraint; one that needs a calendar goes to ``rules``.

    ``named`` is what the file calls the constraint. ``held`` is the start a pinned task stays at, that
    of the baseline when there is one: a start fixed on another day is not a pin. The start of work
    under way is a fact, only its finish is ahead.
    """
    if kind == "ALAP":
        report.note(
            f"{task_id}: ограничение {named} («как можно позже») не поддерживается и проигнорировано",
            code="CONSTRAINT_UNSUPPORTED",
            object_id=task_id,
            action="skipped",
        )
    if kind in ("ASAP", "ALAP") or when is None:
        return {}
    if kind == "SNET":
        return {"earliest_start": when}
    if kind == "FNLT":
        return {"latest_finish": when}
    if kind == "MSO" and when == held:
        return {"pinned": True}
    if status is TaskStatus.PLANNED:
        rules.append(DateRule(task_id, kind, when))
        return {}
    if status is TaskStatus.IN_PROGRESS and kind in ("MFO", "FNET"):
        report.note(
            f"{task_id}: работа начата, поэтому {named} («окончание не раньше {when:%d.%m.%Y}») не действует",
            code="CONSTRAINT_UNSUPPORTED",
            object_id=task_id,
            action="skipped",
        )
        return {"latest_finish": when} if kind == "MFO" else {}
    return {}


def stored_percent(status: TaskStatus, percent: float | None) -> int | None:
    """Percent complete as a task keeps it: only where it agrees with the status."""
    if status is TaskStatus.DONE:
        return 100
    if percent is None or percent >= 100 or (status is TaskStatus.PLANNED and percent):
        return None
    return int(percent)
