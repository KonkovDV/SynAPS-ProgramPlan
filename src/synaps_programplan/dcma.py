"""Fourteen schedule checks after the DCMA 14-Point Assessment (requirement F3).

The Defense Contract Management Agency judges whether a contractor's integrated
master schedule can be trusted with fourteen public checks: logic, leads, lags,
link types, hard constraints, high and negative float, long durations, invalid
dates, resources, missed tasks, the critical path test and two execution
indices, CPLI and BEI. Here they run on the consolidated program and on each
OKR before the solver, so the programme office sees which source plan to fix
first and why.

The thresholds are the assessment's own. A check that needs data the plan does
not carry (a baseline, a directive date) says so instead of passing. "Tasks"
follow the assessment: work not yet done, without milestones. Float is measured
against the finish of the task's own OKR: in a program of several OKR the end
of the longest one is not every task's end.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from synaps_programplan.calendar import DayCounter, WorkCalendar, WorkdayAxis
from synaps_programplan.compiler import program_calendar
from synaps_programplan.conflicts import CpmInputs, cpm_inputs, start_constraints
from synaps_programplan.cpm import CpmResult, cpm
from synaps_programplan.model import Dependency, DependencyType, OKRProgram, Task, TaskStatus
from synaps_programplan.wording import Names

SHARE_LIMIT_PCT = 5  # checks 1, 3, 5, 6, 8 and 11: no more than 5 %
FS_FLOOR_PCT = 90  # check 4: at least 90 % of links are finish-to-start
LONG_WD = 44  # checks 6 and 8: 44 working days, about two months
INDEX_FLOOR = 0.95  # checks 13 and 14
CRITICAL_DELAY_WD = 600  # check 12: the delay put on a critical task
MAX_LISTED = 50


class Verdict(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    NOT_APPLICABLE = "n/a"


VERDICT_WORDS = {
    Verdict.PASS: "в норме",
    Verdict.FAIL: "за порогом",
    Verdict.NOT_APPLICABLE: "не применима",
}


@dataclass(frozen=True)
class DcmaCheck:
    number: int
    code: str
    title: str
    threshold: str
    verdict: Verdict
    value: str
    count: int | None = None
    total: int | None = None
    note: str = ""
    tasks: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, object]:
        return {
            "number": self.number,
            "code": self.code,
            "title": self.title,
            "threshold": self.threshold,
            "verdict": self.verdict.value,
            "value": self.value,
            "count": self.count,
            "total": self.total,
            "note": self.note,
            "tasks": list(self.tasks),
        }


@dataclass(frozen=True)
class DcmaScope:
    """The fourteen checks on the whole program or on one OKR."""

    scope: str  # "program" or an OKR id
    name: str
    checks: tuple[DcmaCheck, ...]

    @property
    def failed(self) -> tuple[DcmaCheck, ...]:
        return tuple(check for check in self.checks if check.verdict is Verdict.FAIL)

    @property
    def passed(self) -> int:
        return sum(1 for check in self.checks if check.verdict is Verdict.PASS)

    @property
    def applicable(self) -> int:
        return sum(1 for check in self.checks if check.verdict is not Verdict.NOT_APPLICABLE)

    def check(self, number: int) -> DcmaCheck:
        return next(item for item in self.checks if item.number == number)

    def as_dict(self) -> dict[str, object]:
        return {
            "scope": self.scope,
            "name": self.name,
            "passed": self.passed,
            "applicable": self.applicable,
            "checks": [check.as_dict() for check in self.checks],
        }


@dataclass(frozen=True)
class DcmaAssessment:
    status_date: date
    scopes: tuple[DcmaScope, ...]  # the program first, then each OKR

    @property
    def program(self) -> DcmaScope:
        return self.scopes[0]

    def scope(self, scope_id: str) -> DcmaScope:
        return next(item for item in self.scopes if item.scope == scope_id)

    def as_dict(self) -> dict[str, object]:
        return {
            "status_date": self.status_date.isoformat(),
            "scopes": [scope.as_dict() for scope in self.scopes],
        }


@dataclass(frozen=True)
class _Floats:
    forward: CpmResult
    logic: CpmResult  # float against the finish of the task's own OKR
    deadlines: CpmResult  # the same, with directive deadlines and latest finishes
    finish: dict[str, int]  # OKR id -> early finish, working days after the status date
    cyclic: bool


@dataclass(frozen=True)
class _Context:
    program: OKRProgram
    calendar: WorkCalendar
    counter: DayCounter
    status: date
    inputs: CpmInputs
    floats: _Floats
    baseline: dict[str, tuple[date, date]]
    names: Names


def assess(program: OKRProgram) -> DcmaAssessment:
    """Run the fourteen checks on the program and on each of its OKR."""
    calendar = program_calendar(program)
    status = program.program.planning_start
    axis = WorkdayAxis.build(calendar, status, program.program.horizon_end)
    inputs = cpm_inputs(program, axis)
    ctx = _Context(
        program=program,
        calendar=calendar,
        counter=DayCounter(calendar),
        status=status,
        inputs=inputs,
        floats=_floats(inputs),
        baseline=_baseline(program),
        names=Names(program),
    )
    scopes = [_scope(ctx, "program", f"Программа «{program.program.name}»", None)]
    for project in program.projects:
        scopes.append(_scope(ctx, project.id, f"{project.code}: {project.name}", project.id))
    return DcmaAssessment(status_date=status, scopes=tuple(scopes))


def _floats(inputs: CpmInputs) -> _Floats:
    durations, constraints = inputs.durations, inputs.constraints
    lower, opens = inputs.lower, inputs.opens
    forward = cpm(durations, constraints, lower, opens=opens)
    finish: dict[str, int] = {}
    for task_id, task in inputs.tasks.items():
        end = forward.early_start[task_id] + durations[task_id] + task.opens_day
        finish[task.project_id] = max(finish.get(task.project_id, end), end)
    own = {task_id: finish[task.project_id] - task.opens_day for task_id, task in inputs.tasks.items()}
    logic = cpm(durations, constraints, lower, upper_end=own, opens=opens)
    bounded = {task_id: min(end, inputs.upper.get(task_id, end)) for task_id, end in own.items()}
    deadlines = cpm(durations, constraints, lower, upper_end=bounded, opens=opens)
    cyclic = forward.positive_cycle or logic.positive_cycle or deadlines.positive_cycle
    return _Floats(forward, logic, deadlines, finish, cyclic)


def _baseline(program: OKRProgram) -> dict[str, tuple[date, date]]:
    """Baseline dates only: the source plan's current dates are not a baseline."""
    out: dict[str, tuple[date, date]] = {}
    for task in program.tasks:
        if program.baseline is not None and task.id in program.baseline.task_dates:
            row = program.baseline.task_dates[task.id]
            out[task.id] = (row.start, row.finish)
        elif task.baseline_start is not None and task.baseline_finish is not None:
            out[task.id] = (task.baseline_start, task.baseline_finish)
    return out


def _scope(ctx: _Context, scope_id: str, name: str, project_id: str | None) -> DcmaScope:
    everything = ctx.program.tasks
    tasks = [t for t in everything if project_id is None or t.project_id == project_id]
    ids = {t.id for t in tasks}
    status_of = {t.id: t.status for t in everything}
    open_tasks = [t for t in tasks if t.status is not TaskStatus.DONE and t.duration_wd > 0]
    links = [
        edge
        for edge in ctx.program.dependencies
        if edge.dst_task_id in ids and status_of[edge.dst_task_id] is not TaskStatus.DONE
    ]
    checks = (
        _logic(open_tasks, ctx.program.dependencies),
        _leads(links),
        _lags(links),
        _link_types(links),
        _hard_constraints(open_tasks),
        _high_float(ctx, open_tasks),
        _negative_float(ctx, open_tasks),
        _high_duration(ctx, open_tasks),
        _invalid_dates(ctx, tasks),
        _resources(open_tasks),
        _missed_tasks(ctx, tasks),
        _critical_path_test(ctx, project_id),
        _cpli(ctx, project_id),
        _bei(ctx, tasks),
    )
    return DcmaScope(scope=scope_id, name=name, checks=checks)


# -- checks 1-5: logic and constraints -----------------------------------------


def _logic(open_tasks: list[Task], links: Sequence[Dependency]) -> DcmaCheck:
    has_pred = {edge.dst_task_id for edge in links}
    has_succ = {edge.src_task_id for edge in links}
    loose = [t.id for t in open_tasks if t.id not in has_pred or t.id not in has_succ]
    return _share(1, "LOGIC", "Логика: работы без предшественника или последователя", loose, len(open_tasks))


def _leads(links: list[Dependency]) -> DcmaCheck:
    leads = [_link(edge) for edge in links if edge.lag_wd < 0]
    return _none(2, "LEADS", "Опережения: связи с отрицательной задержкой", leads, len(links), "связей нет")


def _lags(links: list[Dependency]) -> DcmaCheck:
    lags = [_link(edge) for edge in links if edge.lag_wd > 0]
    return _share(3, "LAGS", "Задержки: связи с положительной задержкой", lags, len(links), "связей нет")


def _link_types(links: list[Dependency]) -> DcmaCheck:
    title = "Типы связей: доля «окончание — начало»"
    threshold = f"≥ {FS_FLOOR_PCT} %"
    if not links:
        return DcmaCheck(
            4, "RELATIONSHIP_TYPES", title, threshold, Verdict.NOT_APPLICABLE, "—", note="связей нет"
        )
    other = [_link(edge) for edge in links if edge.type is not DependencyType.FS]
    fs = len(links) - len(other)
    verdict = Verdict.PASS if fs * 100 >= FS_FLOOR_PCT * len(links) else Verdict.FAIL
    return DcmaCheck(
        4,
        "RELATIONSHIP_TYPES",
        title,
        threshold,
        verdict,
        _ratio(fs, len(links)),
        fs,
        len(links),
        tasks=tuple(other[:MAX_LISTED]),
    )


def _hard_constraints(open_tasks: list[Task]) -> DcmaCheck:
    hard = [t.id for t in open_tasks if t.pinned or t.latest_finish is not None]
    check = _share(
        5, "HARD_CONSTRAINTS", "Жёсткие даты: закреплённые и «окончание не позже»", hard, len(open_tasks)
    )
    return _with_note(
        check, "директивные сроки сюда не входят, их проверяет пункт 7; «не ранее» — мягкая дата"
    )


# -- checks 6-8: float and duration ----------------------------------------------


def _high_float(ctx: _Context, open_tasks: list[Task]) -> DcmaCheck:
    title = f"Большой резерв: больше {LONG_WD} р.д."
    if ctx.floats.cyclic:
        return _cyclic(6, "HIGH_FLOAT", title, f"≤ {SHARE_LIMIT_PCT} %")
    slack = ctx.floats.logic.total_float
    wide = [t.id for t in open_tasks if slack[t.id] > LONG_WD]
    return _with_note(
        _share(6, "HIGH_FLOAT", title, wide, len(open_tasks)),
        "резерв считается до окончания своей ОКР; большой резерв обычно значит, что не хватает связи",
    )


def _negative_float(ctx: _Context, open_tasks: list[Task]) -> DcmaCheck:
    title = "Отрицательный резерв: срок недостижим даже без учёта ресурсов"
    if ctx.floats.cyclic:
        return _cyclic(7, "NEGATIVE_FLOAT", title, "0")
    slack = ctx.floats.deadlines.total_float
    late = [t.id for t in open_tasks if slack[t.id] < 0]
    return _none(7, "NEGATIVE_FLOAT", title, late, len(open_tasks), "открытых работ нет")


def _high_duration(ctx: _Context, open_tasks: list[Task]) -> DcmaCheck:
    title = f"Длинные работы: больше {LONG_WD} р.д."
    measured = 0
    long_tasks: list[str] = []
    for task in open_tasks:
        dates = ctx.baseline.get(task.id)
        if dates is not None:
            measured += 1
            length = ctx.calendar.count_workdays(dates[0], dates[1])
        else:
            length = task.duration_wd
        if length > LONG_WD:
            long_tasks.append(task.id)
    if not open_tasks:
        note = ""
    elif measured == len(open_tasks):
        note = "длительность по базовому плану"
    elif measured == 0:
        note = "базового плана нет: длительность по текущему плану"
    else:
        note = "длительность по базовому плану, где он есть, у остальных — по текущему"
    return _with_note(_share(8, "HIGH_DURATION", title, long_tasks, len(open_tasks)), note)


# -- checks 9-11: dates, resources, execution ----------------------------------


def _invalid_dates(ctx: _Context, tasks: list[Task]) -> DcmaCheck:
    status = ctx.status
    wrong: list[str] = []
    for task in tasks:
        actual_after = any(d is not None and d > status for d in (task.actual_start, task.actual_finish))
        start_before = (
            task.status is TaskStatus.PLANNED
            and task.planned_start is not None
            and task.planned_start < status
        )
        finish_before = (
            task.status is not TaskStatus.DONE
            and task.planned_finish is not None
            and task.planned_finish < status
        )
        if actual_after or start_before or finish_before:
            wrong.append(task.id)
    check = _none(
        9,
        "INVALID_DATES",
        "Недостоверные даты: факт после даты статуса или прогноз до неё",
        wrong,
        len(tasks),
        "работ нет",
    )
    return _with_note(check, f"дата статуса {status:%d.%m.%Y}")


def _resources(open_tasks: list[Task]) -> DcmaCheck:
    bare = [t.id for t in open_tasks if not t.all_demands()]
    return _none(
        10,
        "RESOURCES",
        "Ресурсы: работы без назначенных людей и стендов",
        bare,
        len(open_tasks),
        "открытых работ нет",
    )


def _due_by_baseline(ctx: _Context, tasks: list[Task]) -> list[Task] | None:
    """Tasks the baseline wanted finished by the status date; None without a baseline."""
    if not any(t.id in ctx.baseline for t in tasks):
        return None
    return [
        t for t in tasks if t.duration_wd > 0 and t.id in ctx.baseline and ctx.baseline[t.id][1] <= ctx.status
    ]


def _missed_tasks(ctx: _Context, tasks: list[Task]) -> DcmaCheck:
    title = "Сорванные работы: не закончены к базовому сроку"
    threshold = f"≤ {SHARE_LIMIT_PCT} %"
    due = _due_by_baseline(ctx, tasks)
    if due is None:
        return DcmaCheck(
            11, "MISSED_TASKS", title, threshold, Verdict.NOT_APPLICABLE, "—", note="базового плана нет"
        )
    missed = [
        t.id
        for t in due
        if t.status is not TaskStatus.DONE
        or (t.actual_finish is not None and t.actual_finish > ctx.baseline[t.id][1])
    ]
    return _share(
        11,
        "MISSED_TASKS",
        title,
        missed,
        len(due),
        "по базовому плану к дате статуса ничего не заканчивалось",
    )


def _bei(ctx: _Context, tasks: list[Task]) -> DcmaCheck:
    title = "Индекс исполнения базового плана (BEI)"
    threshold = f"≥ {_decimal(INDEX_FLOOR)}"
    due = _due_by_baseline(ctx, tasks)
    if due is None:
        return DcmaCheck(14, "BEI", title, threshold, Verdict.NOT_APPLICABLE, "—", note="базового плана нет")
    if not due:
        return DcmaCheck(
            14,
            "BEI",
            title,
            threshold,
            Verdict.NOT_APPLICABLE,
            "—",
            note="по базовому плану к дате статуса ничего не заканчивалось",
        )
    done = sum(1 for t in tasks if t.duration_wd > 0 and t.status is TaskStatus.DONE)
    index = done / len(due)
    verdict = Verdict.PASS if index >= INDEX_FLOOR else Verdict.FAIL
    value = f"{_decimal(index)}: выполнено {done}, по базовому плану к дате статуса — {len(due)}"
    return DcmaCheck(14, "BEI", title, threshold, verdict, value, done, len(due))


# -- checks 12-13: the critical path ------------------------------------------------


def _scope_projects(ctx: _Context, project_id: str | None) -> list[str]:
    if project_id is not None:
        return [project_id] if project_id in ctx.floats.finish else []
    if not ctx.floats.finish:
        return []
    latest = max(ctx.floats.finish.values())
    return sorted(p for p, end in ctx.floats.finish.items() if end == latest)[:1]


def _critical_path_test(ctx: _Context, project_id: str | None) -> DcmaCheck:
    title = f"Тест критического пути: задержка на {CRITICAL_DELAY_WD} р.д. сдвигает окончание"
    threshold = f"сдвиг на {CRITICAL_DELAY_WD} р.д."
    if ctx.floats.cyclic:
        return _cyclic(12, "CRITICAL_PATH_TEST", title, threshold)
    targets = _scope_projects(ctx, project_id)
    if not targets:
        return DcmaCheck(
            12, "CRITICAL_PATH_TEST", title, threshold, Verdict.NOT_APPLICABLE, "—", note="открытых работ нет"
        )
    target = targets[0]
    inputs, floats = ctx.inputs, ctx.floats
    critical = [
        task_id
        for task_id, task in inputs.tasks.items()
        if task.project_id == target
        and inputs.durations[task_id] > 0
        and floats.logic.total_float[task_id] <= 0
    ]
    if not critical:
        return DcmaCheck(
            12,
            "CRITICAL_PATH_TEST",
            title,
            threshold,
            Verdict.NOT_APPLICABLE,
            "—",
            note="критических работ нет",
        )
    first = min(critical, key=lambda task_id: (floats.forward.early_start[task_id], task_id))
    delayed = dict(inputs.durations)
    delayed[first] += CRITICAL_DELAY_WD
    links = start_constraints(ctx.program, inputs.tasks, delayed, set(inputs.started))
    moved = cpm(delayed, links, inputs.lower, opens=inputs.opens)
    if moved.positive_cycle:
        return DcmaCheck(
            12,
            "CRITICAL_PATH_TEST",
            title,
            threshold,
            Verdict.FAIL,
            f"после задержки {ctx.names.task(first)} связи противоречат друг другу",
            tasks=(first,),
        )
    end = max(
        moved.early_start[task_id] + delayed[task_id] + task.opens_day
        for task_id, task in inputs.tasks.items()
        if task.project_id == target
    )
    slip = end - floats.finish[target]
    verdict = Verdict.PASS if slip >= CRITICAL_DELAY_WD else Verdict.FAIL
    value = f"задержка {ctx.names.task(first)} сдвинула окончание на {slip} р.д."
    note = (
        ""
        if verdict is Verdict.PASS
        else "окончание не идёт за критической работой: путь держится на дате или на связи «начало — начало»"
    )
    return DcmaCheck(12, "CRITICAL_PATH_TEST", title, threshold, verdict, value, note=note, tasks=(first,))


def _cpli_of(ctx: _Context, project_id: str) -> tuple[float, int, int, str] | None:
    """CPLI of one OKR: the index, working days left, working days to the target and what the target is.

    The target is the directive deadline of the OKR, else the latest baseline finish of its work.
    """
    left = ctx.floats.finish.get(project_id)
    if left is None or left <= 0:
        return None
    project = next(p for p in ctx.program.projects if p.id == project_id)
    target_date = project.deadline
    target_kind = "до директивного срока"
    if target_date is None:
        target_kind = "до окончания по базовому плану"
        finishes = [
            ctx.baseline[t.id][1]
            for t in ctx.program.tasks
            if t.project_id == project_id and t.id in ctx.baseline
        ]
        target_date = max(finishes) if finishes else None
    if target_date is None:
        return None
    origin = ctx.counter.ordinal_on_or_after(ctx.status)
    target = ctx.counter.boundary_after(target_date) - origin
    return target / left, left, target, target_kind


def _cpli(ctx: _Context, project_id: str | None) -> DcmaCheck:
    title = "Индекс длины критического пути (CPLI)"
    threshold = f"≥ {_decimal(INDEX_FLOOR)}"
    projects = [project_id] if project_id is not None else [p.id for p in ctx.program.projects]
    found: dict[str, tuple[float, int, int, str]] = {}
    for candidate in projects:
        measured = _cpli_of(ctx, candidate)
        if measured is not None:
            found[candidate] = measured
    if not found:
        return DcmaCheck(
            13,
            "CPLI",
            title,
            threshold,
            Verdict.NOT_APPLICABLE,
            "—",
            note="нет директивного срока ОКР и базового плана или работа закончена",
        )
    worst = min(found, key=lambda p: (found[p][0], p))
    index, left, target, target_kind = found[worst]
    verdict = Verdict.PASS if index >= INDEX_FLOOR else Verdict.FAIL
    value = f"{_decimal(index)}: работы по связям на {left} р.д., {target_kind} {target} р.д."
    if project_id is None:
        value = f"худший по ОКР — {ctx.names.project(worst)}, {value}"
    return DcmaCheck(13, "CPLI", title, threshold, verdict, value)


# -- helpers ------------------------------------------------------------------------


def _share(
    number: int,
    code: str,
    title: str,
    offenders: list[str],
    total: int,
    empty: str = "открытых работ нет",
) -> DcmaCheck:
    threshold = f"≤ {SHARE_LIMIT_PCT} %"
    if total == 0:
        return DcmaCheck(number, code, title, threshold, Verdict.NOT_APPLICABLE, "—", 0, 0, note=empty)
    verdict = Verdict.PASS if len(offenders) * 100 <= SHARE_LIMIT_PCT * total else Verdict.FAIL
    return DcmaCheck(
        number,
        code,
        title,
        threshold,
        verdict,
        _ratio(len(offenders), total),
        len(offenders),
        total,
        tasks=tuple(offenders[:MAX_LISTED]),
    )


def _none(number: int, code: str, title: str, offenders: list[str], total: int, empty: str) -> DcmaCheck:
    if total == 0:
        return DcmaCheck(number, code, title, "0", Verdict.NOT_APPLICABLE, "—", 0, 0, note=empty)
    verdict = Verdict.PASS if not offenders else Verdict.FAIL
    return DcmaCheck(
        number,
        code,
        title,
        "0",
        verdict,
        _ratio(len(offenders), total),
        len(offenders),
        total,
        tasks=tuple(offenders[:MAX_LISTED]),
    )


def _cyclic(number: int, code: str, title: str, threshold: str) -> DcmaCheck:
    return DcmaCheck(
        number,
        code,
        title,
        threshold,
        Verdict.NOT_APPLICABLE,
        "—",
        note="связи с максимальной задержкой противоречат друг другу, резерв не определён",
    )


def _with_note(check: DcmaCheck, note: str) -> DcmaCheck:
    if not note or check.verdict is Verdict.NOT_APPLICABLE:
        return check
    return DcmaCheck(
        check.number,
        check.code,
        check.title,
        check.threshold,
        check.verdict,
        check.value,
        check.count,
        check.total,
        note,
        check.tasks,
    )


def _link(edge: Dependency) -> str:
    return f"{edge.src_task_id}->{edge.dst_task_id}"


def _ratio(count: int, total: int) -> str:
    share = f"{100 * count / total:.1f}".replace(".", ",")
    return f"{count} из {total} ({share} %)"


def _decimal(value: float) -> str:
    """Two decimals rounded down, so an index under its floor never reads as the floor itself.

    1.15 * 100 is 114.99999999999999: the noise of the product is rounded off first.
    """
    return f"{math.floor(round(value * 100, 6)) / 100:.2f}".replace(".", ",")


def format_assessment(assessment: DcmaAssessment) -> str:
    """Plain text for the command line: the program table, then one line per OKR."""
    lines = [f"Проверка графика по 14 пунктам DCMA, дата статуса {assessment.status_date:%d.%m.%Y}"]
    lines.extend(_table(assessment.program))
    okr = assessment.scopes[1:]
    if okr:
        lines.append("")
        lines.append("По ОКР:")
        for scope in okr:
            lines.append("  " + _summary(scope))
    return "\n".join(lines) + "\n"


def _table(scope: DcmaScope) -> list[str]:
    out = [f"{scope.name}: в норме {scope.passed} из {scope.applicable} применимых"]
    for check in scope.checks:
        out.append(
            f"  {check.number:>2}. {check.title} — {check.value}; порог {check.threshold}; "
            f"{VERDICT_WORDS[check.verdict]}" + (f" ({check.note})" if check.note else "")
        )
    return out


def _summary(scope: DcmaScope) -> str:
    text = f"{scope.name}: в норме {scope.passed} из {scope.applicable} применимых"
    failed = scope.failed
    if failed:
        text += "; за порогом — " + "; ".join(f"{c.number}. {c.title.split(':')[0]}" for c in failed)
    return text
