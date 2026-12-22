"""Merge several project plans into one consolidated OKR program (requirement F1).

* every imported file becomes one OKR project (ids are prefixed by its code);
* resources with the same normalised name are one shared resource: that is
  exactly where cross-project overloads come from;
* a start or a finish the source plan fixes on a day becomes bounds of the task, counted
  in the calendar of the program;
* the days off that every plan states go into the calendar of the program, leave and
  repair of a resource into its closures (``availability``);
* cross-project links come from a separate table (CSV), because separate
  MS Project files cannot reference each other's tasks reliably.
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from difflib import SequenceMatcher
from pathlib import Path

from synaps_programplan.availability import closures, name_paused, program_calendar
from synaps_programplan.calendar import DayCounter, WorkCalendar
from synaps_programplan.io.imported import DateRule, ImportedProject, ImportReport
from synaps_programplan.model import (
    FTE_UNITS,
    Calendar,
    CapacityException,
    Demand,
    Dependency,
    DependencySource,
    DependencyType,
    OKRProgram,
    Program,
    Project,
    Provenance,
    ProvenanceKind,
    Resource,
    Task,
    TaskKind,
)
from synaps_programplan.wording import listed


@dataclass
class MergeReport(ImportReport):
    shared_resources: dict[str, list[str]] = field(default_factory=dict)
    capacity_conflicts: list[str] = field(default_factory=list)


def normalise(name: str) -> str:
    return re.sub(r"\s+", " ", name.casefold().replace("ё", "е")).strip()


def _slug(name: str) -> str:
    return re.sub(r"[^\w]+", "_", normalise(name)).strip("_")[:48] or "res"


def merge_projects(
    projects: list[ImportedProject],
    *,
    program_id: str,
    name: str,
    status_date: date | None = None,
    horizon_end: date | None = None,
    links: list[Dependency] | None = None,
    provenance: Provenance | None = None,
    aliases: dict[str, str] | None = None,
    resource_calendars: bool = True,
) -> tuple[OKRProgram, MergeReport]:
    report = MergeReport()
    shared: dict[str, Resource] = {}
    remap: dict[str, str] = {}
    owners: dict[str, list[str]] = {}
    agreed = aliases or {}
    for project in projects:
        for resource in project.resources:
            agreed_name = agreed.get(normalise(resource.name))
            key = normalise(agreed_name or resource.name)
            display = agreed_name or resource.name
            if agreed_name and normalise(resource.name) != key:
                report.note(
                    f"{project.code}: «{resource.name}» сопоставлено с «{display}»",
                    code="ALIAS_APPLIED",
                    object_id=resource.name,
                )
            existing = shared.get(key)
            if existing is None:
                rid = f"res:{_slug(display)}"
                existing = resource.model_copy(update={"id": rid, "name": display, "code": display})
                shared[key] = existing
            elif existing.capacity_units != resource.capacity_units:
                report.capacity_conflicts.append(
                    f"{resource.name}: MaxUnits {existing.capacity_units / 10:g} vs "
                    f"{resource.capacity_units / 10:g} в {project.code} — взят максимум"
                )
                existing = existing.model_copy(
                    update={"capacity_units": max(existing.capacity_units, resource.capacity_units)}
                )
                shared[key] = existing
            remap[resource.id] = existing.id
            owners.setdefault(existing.id, []).append(project.code)
    report.shared_resources = {
        rid: sorted(set(codes)) for rid, codes in owners.items() if len(set(codes)) > 1
    }
    _note_similar_names(shared, report)

    tasks = []
    wbs = []
    dependencies: list[Dependency] = []
    for project in projects:
        wbs.extend(project.wbs)
        dependencies.extend(project.dependencies)
        for task in project.tasks:
            demands = _merge_demands(
                [
                    Demand(resource_id=remap[d.resource_id], units=d.units) if d.resource_id else d
                    for d in task.demands
                ]
            )
            tasks.append(task.model_copy(update={"demands": demands}))
    known = {task.id for task in tasks}
    for link in links or []:
        if link.src_task_id not in known or link.dst_task_id not in known:
            report.note(
                f"межпроектная связь {link.src_task_id}->{link.dst_task_id}: работа не найдена",
                code="CROSS_LINK_MISSING",
                object_id=f"{link.src_task_id}->{link.dst_task_id}",
                action="skipped",
            )
            continue
        dependencies.append(link)

    starts = [p.start for p in projects if p.start] or [date.today()]
    status = _status_date(projects, status_date, min(starts), report)
    finishes = [p.finish for p in projects if p.finish] or [max(starts)]
    horizon = horizon_end or date(max(*finishes, status).year + 3, 12, 28)
    # Plans are often merged before the first of them starts.
    first = min(*starts, status)
    calendar = program_calendar(projects, first, horizon, report, calendar_id="ru")
    counter = DayCounter(WorkCalendar.from_model(calendar))
    tasks = _opened(tasks, set().union(*(project.mornings for project in projects)), dependencies)
    index = {task.id: number for number, task in enumerate(tasks)}
    for rule in (rule for project in projects for rule in project.rules):
        tasks[index[rule.task_id]] = _held(tasks[index[rule.task_id]], rule, counter)
    name_paused(projects, calendar, status, horizon, report)
    by_id = {row.id: row for row in sorted(shared.values(), key=lambda row: row.id)}
    span = first, status, horizon
    shut, tasks = _closures(projects, remap, by_id, tasks, calendar, span, report, kept=resource_calendars)
    tasks, shut = _in_pieces(by_id, tasks, shut)
    program = OKRProgram(
        program=Program(
            id=program_id,
            name=name,
            calendar_id="ru",
            horizon_start=first,
            horizon_end=horizon,
            status_date=status,
        ),
        calendars=[calendar],
        projects=[
            Project(id=p.code, code=p.code, name=p.name, due_date=p.due_date, deadline=p.deadline)
            for p in projects
        ],
        wbs=wbs,
        tasks=tasks,
        dependencies=dependencies,
        resources=list(by_id.values()),
        capacity_exceptions=shut,
        provenance=provenance or Provenance(kind=ProvenanceKind.EXPERIMENT, source="mspdi merge"),
    )
    return program, report


def _opened(tasks: list[Task], mornings: set[str], links: list[Dependency]) -> list[Task]:
    """The tasks, with the milestones of ``mornings`` that work follows as events that open their day.

    A planner types «Сдача 30.11», and the file has the morning of that day. With no work after it, it is
    an event of the day, and the work before it may take the whole day. Work after it begins on that
    very morning.
    """
    opening = mornings & {link.src_task_id for link in links}
    kind = {"kind": TaskKind.START_MILESTONE}
    return [task.model_copy(update=kind) if task.id in opening else task for task in tasks]


def _held(task: Task, rule: DateRule, counter: DayCounter) -> Task:
    """The task with the bounds that keep its start or finish where the source plan fixes it.

    The length of an imported task is given, so a bound on the start is one on the finish and the
    other way round. A day off means the working day before it for "no later" and "on", the one
    after it for "no earlier"; work that must start on a day off starts on the next working day.
    """
    length = max(1, task.duration_wd)
    by, since = counter.boundary_after(rule.day) - 1, counter.ordinal_on_or_after(rule.day)
    on = by if task.closes_day else since
    first = {"MSO": on, "MFO": by - length + 1, "FNET": since - length + 1}.get(rule.kind)
    last = {"MSO": on + length - 1, "MFO": by, "SNLT": by + length - 1}.get(rule.kind)
    bounds: dict[str, date] = {}
    if first is not None:
        day = counter.date_of(max(0, first))
        bounds["earliest_start"] = max(day, task.earliest_start or day)
    if last is not None:
        day = counter.date_of(max(0, last))
        bounds["latest_finish"] = min(day, task.latest_finish or day)
    return task.model_copy(update=bounds)


def _closures(
    projects: list[ImportedProject],
    remap: dict[str, str],
    resources: dict[str, Resource],
    tasks: list[Task],
    calendar: Calendar,
    span: tuple[date, date, date],
    report: MergeReport,
    *,
    kept: bool,
) -> tuple[list[CapacityException], list[Task]]:
    if kept:
        return closures(projects, remap, resources, tasks, calendar, *span, report)
    left_out, _ = closures(projects, remap, resources, tasks, calendar, *span, ImportReport())
    if left_out:
        owners = len({row.resource_id for row in left_out})
        report.note(
            f"по ключу --no-resource-calendars не перенесены дни, когда ресурсы закрыты: ресурсов {owners}, "
            f"периодов {len(left_out)}. План может занять их в отпуске и в ремонте",
            code="RESOURCE_CALENDARS_SKIPPED",
            object_id="program",
            action="skipped",
        )
    return [], tasks


def _status_date(
    projects: list[ImportedProject], given: date | None, first: date, report: MergeReport
) -> date:
    """The day the remaining work is planned from.

    It is the date given on the command line, else the latest status date the files
    carry. An actual date after it means that one of the two is wrong (check 9 of
    DCMA), so neither is moved: the message names the tasks and the option. MS
    Project writes no status date unless the planner sets one. Then planning starts
    on the day after the last actual finish, and the report says so.
    """
    facts = [
        (day, f"{task.id} {verb} {day:%d.%m.%Y}")
        for project in projects
        for task in project.tasks
        for day, verb in ((task.actual_start, "начата"), (task.actual_finish, "закончена"))
        if day is not None
    ]
    stated = given or max((p.status_date for p in projects if p.status_date), default=None)
    if stated is not None:
        late = sorted(fact for fact in facts if fact[0] > stated)
        if late:
            shown = listed([text for _, text in late], 3)
            raise ValueError(
                f"факт позже даты статуса {stated:%d.%m.%Y}: {shown}. Задайте --status-date не раньше "
                f"{late[-1][0]:%d.%m.%Y} или исправьте факт в исходном плане"
            )
        return stated
    if not facts:
        return first
    finished = [task.actual_finish for project in projects for task in project.tasks if task.actual_finish]
    status = max(first, max(facts)[0], *(day + timedelta(days=1) for day in finished))
    report.note(
        f"дата статуса в файлах не указана: по последнему факту ({max(facts)[1]}) взята {status:%d.%m.%Y}; "
        "другую задаёт ключ --status-date",
        code="STATUS_DATE_ASSUMED",
        object_id="program",
        action="approximated",
    )
    return status


def _note_similar_names(shared: dict[str, Resource], report: MergeReport) -> None:
    """Suggest a correspondence. Do not merge resources the table did not name."""
    keys = list(shared)
    for index, left in enumerate(keys):
        for right in keys[index + 1 :]:
            if SequenceMatcher(None, left, right).ratio() < 0.86:
                continue
            report.note(
                f"похожие ресурсы «{shared[left].name}» и «{shared[right].name}» "
                "не объединены: добавьте строку в таблицу соответствий",
                code="SIMILAR_RESOURCE",
                object_id=f"{shared[left].id}|{shared[right].id}",
            )


def read_aliases_csv(path: Path) -> dict[str, str]:
    """Columns ``alias`` and ``canonical`` (also ``from`` / ``to``)."""
    out: dict[str, str] = {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        sample = handle.read(2048)
        handle.seek(0)
        dialect = csv.Sniffer().sniff(sample or "alias,canonical\n", delimiters=",;\t")
        for row in csv.DictReader(handle, dialect=dialect):
            source = row.get("alias") or row.get("from") or row.get("name") or ""
            target = row.get("canonical") or row.get("to") or ""
            if source.strip() and target.strip():
                out[normalise(source)] = target.strip()
    return out


def _in_pieces(
    resources: dict[str, Resource], tasks: list[Task], closed: list[CapacityException]
) -> tuple[list[Task], list[CapacityException]]:
    """Count the stands nobody takes a part of in pieces, like those of a form.

    A source plan gives every resource in shares, so a stand arrives as ten tenths. It stays in
    tenths when some work or some period has a part of it.
    """
    amounts = {
        key: [row.capacity_units] for key, row in resources.items() if row.units_per_piece == FTE_UNITS
    }
    demands = [demand for task in tasks for demand in task.demands]
    for key, units in [
        *((row.resource_id, row.units) for row in demands),
        *((row.resource_id, row.units_available) for row in closed),
    ]:
        if key in amounts:
            amounts[key].append(units)
    whole = {key for key, units in amounts.items() if not any(amount % FTE_UNITS for amount in units)}
    for key in whole:
        said = {"capacity_units": resources[key].capacity_units // FTE_UNITS, "units_per_piece": None}
        resources[key] = resources[key].model_copy(update=said)

    def counted(demand: Demand) -> Demand:
        if demand.resource_id not in whole:
            return demand
        return demand.model_copy(update={"units": demand.units // FTE_UNITS})

    tasks = [task.model_copy(update={"demands": [counted(row) for row in task.demands]}) for task in tasks]
    return tasks, [
        row.model_copy(update={"units_available": row.units_available // FTE_UNITS})
        if row.resource_id in whole
        else row
        for row in closed
    ]


def _merge_demands(demands: list[Demand]) -> list[Demand]:
    merged: dict[tuple[str | None, str | None], int] = {}
    for demand in demands:
        key = (demand.resource_id, demand.skill_id)
        merged[key] = merged.get(key, 0) + demand.units
    return [Demand(resource_id=r, skill_id=s, units=u) for (r, s), u in merged.items()]


def read_links_csv(path: Path) -> list[Dependency]:
    """Columns: src_project, src_uid, dst_project, dst_uid, type (FS/SS/FF/SF), lag_wd."""
    out: list[Dependency] = []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        sample = handle.read(2048)
        handle.seek(0)
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        for row in csv.DictReader(handle, dialect=dialect):
            out.append(
                Dependency(
                    src_task_id=f"{row['src_project'].strip()}.{row['src_uid'].strip()}",
                    dst_task_id=f"{row['dst_project'].strip()}.{row['dst_uid'].strip()}",
                    type=DependencyType((row.get("type") or "FS").strip().upper()),
                    lag_wd=int((row.get("lag_wd") or "0").strip()),
                    source=DependencySource.CROSS_PROJECT,
                )
            )
    return out
