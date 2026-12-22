"""Why was a task moved (requirement F5) and why is a program infeasible.

Explanations are computed from the FINAL verified plan, never invented:

* binding cause of every start: window bound (status date, earliest start,
  shift limit, pinned, scenario), a tight dependency, or a resource that is
  full the day before (with its occupants and their OKR projects), or a
  calendar closure (vacation, maintenance); the same on the other side for a
  task that had to be put earlier than its approved date;
* a causal chain that follows tight dependencies up to the root cause;
* counterfactuals: re-solve with the task kept at its approved dates;
* infeasibility witness: a deletion-minimal set of relaxable hard requirements
  (deadlines, pins, freeze, shift limits, capacity exceptions, max lags) that
  together make the program infeasible, each with the relaxation it needs.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date
from itertools import product
from typing import Any

from synaps_programplan.compaction import between_decided
from synaps_programplan.compiler import (
    MAX_WAYS_PER_TASK,
    Compiled,
    anchor_is_end_dst,
    anchor_is_end_src,
    changeover_leads,
    compile_program,
)
from synaps_programplan.conflicts import started_overloads
from synaps_programplan.evidence import fingerprint
from synaps_programplan.levers import Adjustments, adjustments_of
from synaps_programplan.model import Dependency, OKRProgram, Task, TaskStatus, event_day
from synaps_programplan.planner import SolveConfig, plan, plan_hash
from synaps_programplan.result import (
    CauseKind,
    Claim,
    Explanation,
    ExplanationFact,
    Outcome,
    PlanResult,
    TaskPlan,
)
from synaps_programplan.wording import LINK_WORDS, fte_share, in_shares, joined, plural, reasons


@dataclass(frozen=True)
class _Cause:
    code: str
    refs: list[str]
    text: str
    kind: CauseKind
    resource_id: str | None = None
    blocker_task_id: str | None = None
    dates: tuple[str, ...] = ()


# Reason of a window bound (``TaskWindow.reasons_lo``) -> what holds the task on that side.
_EARLIEST = {
    "status_date": (CauseKind.STATUS_DATE, "не может начаться раньше даты статуса программы"),
    "earliest_start": (CauseKind.EARLIEST_START, "ограничение «не раньше» в исходном плане"),
    "shift_limit": (CauseKind.BASELINE, "достигнут допустимый лимит сдвига"),
    "pinned": (CauseKind.BASELINE, "работа закреплена"),
    "frozen": (CauseKind.FREEZE_WINDOW, "работа в зоне заморозки плана"),
    "in_progress": (CauseKind.IN_PROGRESS, "работа уже выполняется"),
    "edit": (CauseKind.BASELINE, "работа закреплена ручной правкой"),
    "scenario": (
        CauseKind.BASELINE,
        "расчёт с минимумом перестановок не ставит работу раньше, чем она стояла",
    ),
}
_LATEST = {
    "deadline": (CauseKind.LATEST_FINISH, "у неё директивный срок"),
    "project_deadline": (CauseKind.LATEST_FINISH, "у её ОКР директивный срок"),
    "horizon": (CauseKind.LATEST_FINISH, "кончается горизонт планирования"),
    "shift_limit": (CauseKind.BASELINE, "достигнут допустимый лимит сдвига"),
    "edit": (CauseKind.BASELINE, "работа закреплена ручной правкой"),
    "scenario": (CauseKind.LATEST_FINISH, "достигнут предел варианта на окончание"),
}


@dataclass
class _Ctx:
    program: OKRProgram
    compiled: Compiled
    rows: dict[str, TaskPlan]
    # Rows of capacity (``Compiled.rows``): what each task books in them with its people named, the
    # units booked on each day, the tasks that book them.
    needs: dict[str, dict[str, int]]
    load: dict[str, list[int]]
    users: dict[str, list[TaskPlan]]
    # Links between two dates the plan decides (``compaction.between_decided``).
    links: list[Dependency]
    # End boundary each task is wanted at, when the plan counts its delay from one.
    wanted: dict[str, int]
    tasks: dict[str, Task]
    names: dict[str, str]
    projects: dict[str, str]
    # Working days of changeover a job books its resources over before it starts.
    leads: dict[str, int]
    articles: set[str]
    cache: dict[tuple[str, bool], _Cause] = field(default_factory=dict)

    def books(self, row: TaskPlan, day: int) -> bool:
        """The job holds its resources on ``day``: its work or the changeover right before it."""
        return row.start_index - self.leads.get(row.task_id, 0) <= day < row.end_index


def explain(program: OKRProgram, result: PlanResult, *, limit: int | None = None) -> list[Explanation]:
    """Explanations for every moved task and every late milestone of an accepted plan.

    They are read under the levers stored with the plan. A task that stands later than its
    approved date is asked what does not let it start earlier. One that stands earlier is asked
    the same, or, when the plan holds it to its approved date, what does not let it stand later.
    """
    if not result.outcome.ok:
        return []
    ctx = _context(program, result)
    late = {m.task_id for m in (result.kpi.milestones if result.kpi else []) if m.lateness_wd > 0}
    modes = {task.id for task in program.tasks if task.modes}
    targets = [
        row
        for row in result.tasks
        if row.task_id in ctx.compiled.windows
        and (row.shift_wd or row.task_id in late or row.task_id in modes)
    ]
    targets.sort(key=lambda r: (-abs(r.shift_wd or 0), r.task_id))
    out: list[Explanation] = []
    stamped_plan = str(result.evidence.get("plan_hash") or plan_hash(result))
    stamped_input = str(result.evidence.get("input_hash") or fingerprint(program))
    for row in targets[: limit or len(targets)]:
        shift = row.shift_wd or 0
        later = shift < 0 and row.end_index < ctx.wanted.get(row.task_id, 0)
        cause = _cause(ctx, row.task_id, later)
        chain = _chain(ctx, row.task_id, later)
        head = f"«{row.name}»"
        if shift > 0:
            head += f" сдвинута на {shift}\u00a0р.д. позже"  # the number stays with its unit
        elif shift < 0:
            head += f" перенесена на {-shift}\u00a0р.д. раньше"
            if cause.kind is not CauseKind.OPTIMIZER_CHOICE:
                head += ", позже нельзя" if later else ", ещё раньше нельзя"
        root = ""
        if len(chain) > 1:
            root_cause = _cause(ctx, chain[-1], later)
            if root_cause.code not in _CHAINED:
                links = len(chain) - 1
                root = (
                    f"; первопричина через {links} {plural(links, 'звено', 'звена', 'звеньев')}: "
                    f"«{ctx.names[chain[-1]]}» — {root_cause.text}"
                )
        dates = [row.start.isoformat(), *cause.dates]
        seen: list[str] = []
        for value in dates:
            if value not in seen:
                seen.append(value)
        blocker = cause.blocker_task_id
        task = program.task(row.task_id)
        chosen = next((mode for mode in task.modes if mode.code == row.mode_code), None)
        if chosen is not None:
            mode_text = f"выбран режим {chosen.code}, {chosen.duration_wd}\u00a0р.д."
            text = f"{head}: {mode_text}" + (f". {cause.text}{root}" if shift else "")
            kind = CauseKind.MODE_SELECTION
            code = CauseKind.MODE_SELECTION.value
        else:
            text = f"{head}: {cause.text}{root}"
            kind = cause.kind
            code = cause.code
        out.append(
            Explanation(
                task_id=row.task_id,
                shift_wd=shift,
                cause_code=code,
                cause_refs=cause.refs,
                chain=chain,
                text=text,
                fact=ExplanationFact(
                    kind=kind,
                    resource_id=cause.resource_id,
                    project_id=ctx.projects.get(blocker, row.project_id) if blocker else row.project_id,
                    blocker_task_id=blocker,
                    dates=seen,
                    plan_hash=stamped_plan,
                    input_hash=stamped_input,
                    mode_code=row.mode_code if chosen is not None else None,
                ),
            )
        )
    return out


def explanation_gaps(program: OKRProgram, result: PlanResult) -> list[str]:
    """Stored explanations must equal a fresh reading of the same accepted plan."""
    if not result.outcome.ok:
        return []
    stamped = result.evidence.get("input_hash")
    if stamped is not None and stamped != fingerprint(program):
        return ["хеш программы в плане не совпадает с программой, по которой читается причина"]
    fresh = {item.task_id: item for item in explain(program, result)}
    gaps: list[str] = []
    for item in result.explanations:
        again = fresh.get(item.task_id)
        if again is None:
            gaps.append(f"{item.task_id}: в плане нет причины для этой записи")
            continue
        same = (
            item.cause_code == again.cause_code
            and item.cause_refs == again.cause_refs
            and item.chain == again.chain
            and item.shift_wd == again.shift_wd
            and item.text == again.text
        )
        if item.fact is not None and item.fact != again.fact:
            same = False
        if not same:
            gaps.append(f"{item.task_id}: текст не совпадает с фактами плана")
    return gaps


def fact_errors(program: OKRProgram, result: PlanResult) -> list[str]:
    """Each stored fact must name the plan's own start date, hashes and blocker.

    A file written before typed facts is not failed here: this checks facts
    that are present, and a fresh ``explain`` always writes one.
    """
    if not result.outcome.ok:
        return []
    live_input = fingerprint(program)
    live_plan = plan_hash(result)
    rows = {row.task_id: row for row in result.tasks}
    projects = {project.id for project in program.projects}
    resources = {resource.id for resource in program.resources}
    linked: dict[str, set[str]] = defaultdict(set)
    for edge in program.dependencies:
        linked[edge.dst_task_id].add(edge.src_task_id)
        linked[edge.src_task_id].add(edge.dst_task_id)
    errors: list[str] = []
    covered: set[str] = set()
    for item in result.explanations:
        fact = item.fact
        if fact is None:
            errors.append(f"{item.task_id}: у причины нет факта")
            continue
        covered.add(item.task_id)
        if fact.input_hash != live_input:
            errors.append(f"{item.task_id}: хеш входа в факте не совпадает с программой")
        if fact.plan_hash != live_plan and fact.plan_hash != str(result.evidence.get("plan_hash") or ""):
            errors.append(f"{item.task_id}: хеш плана в факте не совпадает с планом")
        row = rows.get(item.task_id)
        if row is None:
            errors.append(f"{item.task_id}: работы нет в плане")
            continue
        if fact.kind is CauseKind.MODE_SELECTION:
            named = program.task(item.task_id)
            codes = {mode.code for mode in named.modes}
            if fact.mode_code not in codes or fact.mode_code != row.mode_code:
                errors.append(f"{item.task_id}: режим {fact.mode_code!r} не выбран в этом плане")
        allowed = {row.start.isoformat(), row.finish.isoformat()}
        if fact.blocker_task_id:
            blocker = rows.get(fact.blocker_task_id)
            if blocker is None:
                errors.append(f"{item.task_id}: блокер {fact.blocker_task_id} отсутствует в плане")
            else:
                allowed.add(blocker.start.isoformat())
                allowed.add(blocker.finish.isoformat())
        if row.start.isoformat() not in fact.dates:
            errors.append(f"{item.task_id}: в факте нет даты начала {row.start.isoformat()}")
        for value in fact.dates:
            if value not in allowed:
                errors.append(f"{item.task_id}: дата {value} не относится к работе или блокеру")
        if fact.project_id is not None and fact.project_id not in projects:
            errors.append(f"{item.task_id}: ОКР {fact.project_id} нет в программе")
        if fact.resource_id is not None and fact.resource_id not in resources:
            errors.append(f"{item.task_id}: ресурса {fact.resource_id} нет в программе")
        if fact.kind in (
            CauseKind.PRECEDENCE,
            CauseKind.MAX_LAG,
        ) and fact.blocker_task_id not in linked.get(item.task_id, set()):
            errors.append(f"{item.task_id}: блокер не связан с работой")
        if (
            fact.kind
            in (
                CauseKind.RESOURCE_CAPACITY,
                CauseKind.SKILL_CAPACITY,
                CauseKind.CALENDAR,
                CauseKind.MAINTENANCE,
                CauseKind.TEST_ARTICLE,
                CauseKind.SETUP_TRANSITION,
            )
            and not fact.resource_id
        ):
            errors.append(f"{item.task_id}: у факта о ресурсе нет ресурса")
    fresh = {item.task_id for item in explain(program, result)}
    for task_id in fresh:
        if task_id not in covered and task_id in rows and (rows[task_id].shift_wd or rows[task_id].mode_code):
            errors.append(f"{task_id}: сдвиг без факта")
    return errors


def _context(program: OKRProgram, result: PlanResult) -> _Ctx:
    levers = adjustments_of(result)
    compiled = compile_program(program, levers)
    horizon = len(compiled.axis)
    tasks = {task.id: task for task in program.tasks}
    active = [row for row in result.tasks if row.task_id in compiled.windows]
    leads = changeover_leads(compiled, {row.task_id: (row.start_index, row.end_index) for row in active})
    needs: dict[str, dict[str, int]] = {}
    load: dict[str, list[int]] = {}
    users: dict[str, list[TaskPlan]] = defaultdict(list)
    for row in active:
        books = compiled.table.books(tasks[row.task_id].demands_for(row.mode_code), row.bound)
        # Without a reserve a group is never short while each of its people has room.
        needs[row.task_id] = {
            key: units for key, units in books.items() if key.startswith("res:") or compiled.table.reserved
        }
        first = max(0, row.start_index - leads.get(row.task_id, 0))
        for key, units in needs[row.task_id].items():
            users[key].append(row)
            days = load.setdefault(key, [0] * horizon)
            for day in range(first, min(horizon, row.end_index)):
                days[day] += units
    return _Ctx(
        program=program,
        compiled=compiled,
        rows={row.task_id: row for row in result.tasks},
        needs=needs,
        load=load,
        users=users,
        links=between_decided(program.dependencies, compiled),
        wanted=levers.due_override or {},
        tasks=tasks,
        names={task.id: task.name for task in program.tasks},
        projects={task.id: task.project_id for task in program.tasks},
        leads=leads,
        articles={article.resource_id for article in program.articles},
    )


# Causes that name another task to look at next: the chain follows them to the root cause.
_CHAINED = ("DEPENDENCY", "CROSS_PROJECT_DEPENDENCY", "SUCCESSOR", "CROSS_PROJECT_SUCCESSOR", "MAX_LAG_HOLD")


def _chain(ctx: _Ctx, task_id: str, later: bool, depth: int = 40) -> list[str]:
    chain = [task_id]
    for _ in range(depth):
        cause = _cause(ctx, chain[-1], later)
        following = cause.refs[0] if cause.code in _CHAINED and cause.refs else None
        if following is None or following in chain or following not in ctx.compiled.windows:
            break
        chain.append(following)
    return chain


def _cause(ctx: _Ctx, task_id: str, later: bool = False) -> _Cause:
    """What holds the task where it is: why it does not start earlier or, with ``later``, not later."""
    known = ctx.cache.get((task_id, later))
    if known is not None:
        return known
    row = ctx.rows[task_id]
    answer = (
        _fixed_cause(ctx, row)
        or _link_cause(ctx, row, later)
        or _window_cause(ctx, row, later)
        or _changeover_cause(ctx, row, later)
        or _resource_cause(ctx, row, later)
        or _stand_queue_cause(ctx, row, later)
        or _max_lag_cause(ctx, row, later)
        or _Cause(
            code="OPTIMIZER_CHOICE",
            refs=[],
            text="дату выбрал оптимизатор ради общей цели, ни одно ограничение её не держит",
            kind=CauseKind.OPTIMIZER_CHOICE,
        )
    )
    ctx.cache[(task_id, later)] = answer
    return answer


def _fixed_cause(ctx: _Ctx, row: TaskPlan) -> _Cause | None:
    window = ctx.compiled.windows[row.task_id]
    if not window.fixed:
        return None
    reason = next(item for item in reversed(window.reasons_lo) if item in _EARLIEST)
    kind, text = _EARLIEST[reason]
    return _Cause(code=f"WINDOW_{reason.upper()}", refs=[], text=text, kind=kind)


def _gap(ctx: _Ctx, edge: Dependency) -> int:
    """Working days between the two dates the link compares, as its lag counts them."""
    src, dst = ctx.rows[edge.src_task_id], ctx.rows[edge.dst_task_id]
    return (
        (dst.end_index if anchor_is_end_dst(edge.type) else dst.start_index)
        - (src.end_index if anchor_is_end_src(edge.type) else src.start_index)
        - event_day(edge, ctx.tasks[edge.src_task_id], ctx.tasks[edge.dst_task_id])
    )


def _link_cause(ctx: _Ctx, row: TaskPlan, later: bool) -> _Cause | None:
    """A link at its minimum lag: from a task this one waits for, or to one that waits for it."""
    tight: list[tuple[str, str, Dependency]] = []
    for edge in ctx.links:
        mine, other = (edge.src_task_id, edge.dst_task_id) if later else (edge.dst_task_id, edge.src_task_id)
        if mine == row.task_id and _gap(ctx, edge) == edge.lag_wd:
            tight.append((other, edge.type.value, edge))
    if not tight:
        return None
    other, _type, edge = min(tight, key=lambda item: item[:2])
    foreign = ctx.projects[other] != row.project_id
    lag = f" с лагом {edge.lag_wd:+d}\u00a0р.д." if edge.lag_wd else ""
    link = f"связь «{LINK_WORDS[edge.type.value]}»{lag}"
    if foreign:
        link += f", {_project_code(ctx, ctx.projects[other])}"
    code = "SUCCESSOR" if later else "DEPENDENCY"
    return _Cause(
        code=f"CROSS_PROJECT_{code}" if foreign else code,
        refs=[other],
        text=f"{'её ждёт' if later else 'ждёт'} «{ctx.names[other]}» ({link})",
        kind=CauseKind.MAX_LAG if edge.max_lag_wd == edge.lag_wd else CauseKind.PRECEDENCE,
        blocker_task_id=other,
        dates=(ctx.rows[other].start.isoformat(),),
    )


def _window_cause(ctx: _Ctx, row: TaskPlan, later: bool) -> _Cause | None:
    """The bound of the task's own window: a date of the program, a lever, or finished and started work."""
    window = ctx.compiled.windows[row.task_id]
    duration = row.end_index - row.start_index
    if later:
        if row.end_index != window.last_end(duration):
            return None
        reason = window.reasons_hi[-1]
    else:
        if row.start_index != window.first_start(duration):
            return None
        reason = window.reasons_lo[-1]
    where, _, src = reason.partition(":")
    if src:
        name = ctx.names.get(src, src)
        most = where == "maxlag"
        return _Cause(
            code="MAX_LAG_HOLD" if most else "DEPENDENCY_DONE",
            refs=[src],
            text=(
                f"держит максимальный лаг от выполненной или начатой работы «{name}»"
                if most
                else f"ждёт выполненную или начатую работу «{name}»"
            ),
            kind=CauseKind.MAX_LAG if most else CauseKind.PRECEDENCE,
            blocker_task_id=src,
        )
    kind, text = (_LATEST if later else _EARLIEST).get(reason, (CauseKind.OPTIMIZER_CHOICE, reason))
    return _Cause(code=f"WINDOW_{reason.upper()}", refs=[], text=text, kind=kind)


def _stand_neighbour(ctx: _Ctx, row: TaskPlan, later: bool) -> tuple[TaskPlan, int] | None:
    """The job right before (after) this one on its changeover stand, and the changeover between them.

    Only when they stand as close as that changeover allows.
    """
    places = ctx.compiled.stand_task
    place = places.get(row.task_id)
    if place is None:
        return None
    for other_id in sorted(places):
        other = ctx.rows[other_id]
        if other_id == row.task_id or places[other_id][0] != place[0] or other.end_index == other.start_index:
            continue
        before, after = (row, other) if later else (other, row)
        days = ctx.compiled.changeover_wd.get(
            (place[0], places[before.task_id][1], places[after.task_id][1]), 0
        )
        if after.start_index - before.end_index == days:
            return other, days
    return None


def _changeover_cause(ctx: _Ctx, row: TaskPlan, later: bool) -> _Cause | None:
    found = _stand_neighbour(ctx, row, later)
    if found is None or found[1] == 0:
        return None
    other, days = found
    places = ctx.compiled.stand_task
    before, after = (row, other) if later else (other, row)
    stand = places[row.task_id][0]
    return _Cause(
        code=CauseKind.SETUP_TRANSITION.value,
        refs=[other.task_id],
        text=(
            f"переналадка стенда «{_resource_name(ctx, stand)}» с {places[before.task_id][1]} "
            f"на {places[after.task_id][1]}, {days}\u00a0р.д."
        ),
        kind=CauseKind.SETUP_TRANSITION,
        resource_id=stand,
        blocker_task_id=other.task_id,
        dates=((other.start if later else other.finish).isoformat(),),
    )


def _stand_queue_cause(ctx: _Ctx, row: TaskPlan, later: bool) -> _Cause | None:
    """A stand with a changeover matrix runs one job at a time, whatever its capacity."""
    found = _stand_neighbour(ctx, row, later)
    if found is None:
        return None
    other, _days = found
    stand = ctx.compiled.stand_task[row.task_id][0]
    foreign = ctx.projects[other.task_id] != row.project_id
    when = f"с {other.start:%d.%m.%Y}" if later else f"по {other.finish:%d.%m.%Y}"
    return _Cause(
        code="RESOURCE_CONTENTION" if foreign else "RESOURCE_BUSY",
        refs=[stand, other.task_id],
        text=(
            f"стенд «{_resource_name(ctx, stand)}» с переналадкой ведёт одну работу за раз и занят "
            f"{when} работой «{ctx.names[other.task_id]}»"
            + (f" ({_project_code(ctx, ctx.projects[other.task_id])})" if foreign else "")
        ),
        kind=_load_kind(ctx, stand, False),
        resource_id=stand,
        blocker_task_id=other.task_id,
        dates=((other.start if later else other.finish).isoformat(),),
    )


def _max_lag_cause(ctx: _Ctx, row: TaskPlan, later: bool) -> _Cause | None:
    """A maximum lag to a successor (from a predecessor) that something else holds where it is."""
    for edge in ctx.links:
        mine, other = (edge.dst_task_id, edge.src_task_id) if later else (edge.src_task_id, edge.dst_task_id)
        if mine != row.task_id or edge.max_lag_wd is None or _gap(ctx, edge) != edge.max_lag_wd:
            continue
        rest = "" if later else ": начать раньше нельзя, пока не готова та работа"
        return _Cause(
            code="MAX_LAG_HOLD",
            refs=[other],
            text=(
                f"между ней и «{ctx.names[other]}» допустимо не больше {edge.max_lag_wd}\u00a0р.д. "
                f"(связь «{LINK_WORDS[edge.type.value]}»){rest}"
            ),
            kind=CauseKind.MAX_LAG,
            blocker_task_id=other,
            dates=(ctx.rows[other].start.isoformat(),),
        )
    return None


def _resource_name(ctx: _Ctx, resource_id: str) -> str:
    for resource in ctx.program.resources:
        if resource.id == resource_id:
            return resource.name
    return resource_id


def _project_code(ctx: _Ctx, project_id: str) -> str:
    for project in ctx.program.projects:
        if project.id == project_id:
            return project.code
    return project_id


def _closure_kind(ctx: _Ctx, resource_id: str, day: int, skill: bool) -> CauseKind:
    if resource_id in ctx.articles:
        return CauseKind.TEST_ARTICLE
    if skill:
        return CauseKind.SKILL_CAPACITY
    day_date = ctx.compiled.axis.days[day]
    for item in ctx.program.capacity_exceptions:
        if (
            item.resource_id == resource_id
            and item.start <= day_date <= item.end
            and item.reason.value == "MAINTENANCE"
        ):
            return CauseKind.MAINTENANCE
    return CauseKind.CALENDAR


def _load_kind(ctx: _Ctx, resource_id: str, skill: bool) -> CauseKind:
    if resource_id in ctx.articles:
        return CauseKind.TEST_ARTICLE
    return CauseKind.SKILL_CAPACITY if skill else CauseKind.RESOURCE_CAPACITY


def _resource_cause(ctx: _Ctx, row: TaskPlan, later: bool) -> _Cause | None:
    """The capacity that is short when the task is put one day earlier (later), changeover included.

    A person or a stand itself first; what a capacity reserve leaves of them, or of a group, after.
    A person named for a skill holds the task only when nobody else can take it on those days;
    otherwise the reason says who can.
    """
    start = row.start_index + (1 if later else -1)
    first = max(start - ctx.leads.get(row.task_id, 0), 0)
    days = range(first, min(start + row.end_index - row.start_index, len(ctx.compiled.axis)))
    replaceable: _Cause | None = None
    for key in sorted(ctx.needs[row.task_id], key=lambda key: not key.startswith("res:")):
        day = _short_day(ctx, row, key, ctx.needs[row.task_id][key], days)
        if day is None:
            continue
        if not key.startswith("res:"):
            return _reserve_cause(ctx, row, key, day)
        rid = key.removeprefix("res:")
        cause = _busy_cause(ctx, row, rid, day)
        if rid not in row.bound.values():
            return cause
        others = _other_people(ctx, row, days)
        if others is None:
            return cause
        if not others:
            return replace(cause, text=f"{cause.text}, заменить некем")
        names = joined([f"«{_resource_name(ctx, person)}»" for person in others])
        can = "мог бы взять" if len(others) == 1 else "могли бы взять"
        when = "позже" if later else "раньше"
        replaceable = replaceable or replace(cause, text=f"{cause.text}; на день {when} её {can} {names}")
    return replaceable


def _short_day(ctx: _Ctx, row: TaskPlan, key: str, needed: int, days: range) -> int | None:
    """The first of ``days`` on which the row of capacity has less than ``needed`` left for the task."""
    units = ctx.compiled.table.units(key)
    load, own = ctx.load.get(key), ctx.needs[row.task_id].get(key, 0)
    for day in days:
        others = 0 if load is None else load[day] - (own if ctx.books(row, day) else 0)
        if others + needed > units[day]:
            return day
    return None


def _other_people(ctx: _Ctx, row: TaskPlan, days: range) -> list[str] | None:
    """Who else could do the task on ``days``: the people to name in place of those the plan names.

    Empty when no choice of people can, None when there are too many choices to look through.
    """
    demands = ctx.program.task(row.task_id).demands_for(row.mode_code)
    table = ctx.compiled.table
    skills = sorted(row.bound)
    pools = [table.members.get(skill, []) for skill in skills]
    if math.prod(map(len, pools)) > MAX_WAYS_PER_TASK:
        return None
    for people in product(*pools):
        books = table.books(demands, dict(zip(skills, people, strict=True)))
        if all(
            _short_day(ctx, row, key, units, days) is None
            for key, units in books.items()
            if key.startswith("res:")
        ):
            return sorted(
                {new for new, old in zip(people, map(row.bound.get, skills), strict=True) if new != old}
            )
    return []


def _occupants(ctx: _Ctx, row: TaskPlan, key: str, day: int) -> list[str]:
    return [
        other.task_id for other in ctx.users[key] if other.task_id != row.task_id and ctx.books(other, day)
    ]


def _busy_cause(ctx: _Ctx, row: TaskPlan, rid: str, day: int) -> _Cause:
    """A person or a stand that other work holds on ``day``, or that its calendar closes."""
    skill = rid in row.bound.values()
    name, when = _resource_name(ctx, rid), f"{ctx.compiled.axis.days[day]:%d.%m.%Y}"
    occupants = _occupants(ctx, row, f"res:{rid}", day)
    if not occupants:
        return _Cause(
            code="CALENDAR_CLOSURE",
            refs=[rid],
            text=f"ресурс «{name}» недоступен {when}: отпуск, ремонт или календарь ресурса",
            kind=_closure_kind(ctx, rid, day, skill),
            resource_id=rid,
        )
    others = sorted({ctx.projects[item] for item in occupants} - {row.project_id})
    shown = [f"«{ctx.names[item]}»" for item in occupants[:3]]
    works = ("работой " if len(shown) == 1 else "работами ") + joined(shown)
    foreign = ", ".join(_project_code(ctx, item) for item in others)
    return _Cause(
        code="RESOURCE_CONTENTION" if others else "RESOURCE_BUSY",
        refs=[rid, *occupants],
        text=f"ресурс «{name}» занят {when} {works}" + (f" ({foreign})" if foreign else ""),
        kind=_load_kind(ctx, rid, skill),
        resource_id=rid,
        blocker_task_id=occupants[0],
        dates=(ctx.rows[occupants[0]].start.isoformat(),),
    )


def _reserve_cause(ctx: _Ctx, row: TaskPlan, key: str, day: int) -> _Cause:
    """Units there are, but not to book: the variant keeps them as a reserve."""
    kind, _, ref = key.partition(":")
    needed = ctx.needs[row.task_id][key]
    taken = ctx.load[key][day] - (needed if ctx.books(row, day) else 0)
    availability, when = ctx.compiled.availability, f"{ctx.compiled.axis.days[day]:%d.%m.%Y}"
    if kind == "named":
        resource = next(item for item in ctx.program.resources if item.id == ref)
        whose, rid, whole = f"у ресурса «{resource.name}»", ref, availability[ref][day]
        amount = fte_share if in_shares(resource) else str
    else:
        skill = next((item.name for item in ctx.program.skills if item.id == ref), ref)
        members = ctx.compiled.skill_members[ref]
        whose, amount = f"у группы «{skill}»", fte_share
        whole = sum(availability[member][day] for member in members)
        named = {demand.resource_id for demand in ctx.program.task(row.task_id).demands_for(row.mode_code)}
        rid = row.bound.get(ref) or next(member for member in members if member in named)
    busy = f", из них занято {amount(taken)}" if taken else ""
    return _Cause(
        code="CAPACITY_RESERVE",
        refs=[ref, *_occupants(ctx, row, key, day)],
        text=(
            f"{whose} резерв варианта оставил {amount(ctx.compiled.table.units(key)[day])} "
            f"из {amount(whole)}{busy}, а работе нужно {amount(needed)} ({when})"
        ),
        kind=_load_kind(ctx, rid, rid in row.bound.values()),
        resource_id=rid,
    )


# ---------- counterfactuals ----------


def counterfactual(
    program: OKRProgram, result: PlanResult, task_id: str, config: SolveConfig | None = None
) -> dict[str, Any]:
    """Re-solve with ``task_id`` kept at its approved start; report KPI deltas.

    The re-solve is the plan's own: its objective and solver settings (with a 10 s limit unless
    ``config`` is given) and its levers, so the difference comes from keeping the task, not from a
    change of objective, capacity reserve or finish caps. The one task is held to its approved
    dates exactly, whatever the levers ask of it.

    ``scope`` says what a proof of INFEASIBLE is about: the program (and the tasks the planner has
    moved by hand), or only the variant, with its reserve and finish caps.
    """
    config = config or _stored_config(result)
    row = result.task(task_id)
    compiled = compile_program(program)
    if row.shift_wd is None or task_id not in compiled.windows:
        return {"task_id": task_id, "applicable": False}
    ref = row.start_index - row.shift_wd
    # In the execution mode the plan chose: "kept" is the start and the way of doing the work.
    end = ref + row.end_index - row.start_index
    levers = adjustments_of(result)

    def kept(under: Adjustments) -> PlanResult:
        """The plan with the task held to its approved dates, instead of what ``under`` asks of it."""
        exact = replace(
            under,
            extra_lo={**under.extra_lo, task_id: ref},
            extra_hi={**under.extra_hi, task_id: end},
            last_start={**under.last_start, task_id: ref},
            hold={key: value for key, value in under.hold.items() if key != task_id},
        )
        return plan(program, config, scenario_id=f"cf:{task_id}", label="контрфакт", adjustments=exact)

    alt = kept(levers)
    out: dict[str, Any] = {
        "task_id": task_id,
        "applicable": True,
        "feasible": alt.outcome.ok,
        "claim": alt.outcome.claim.value,
        "fact_kind": CauseKind.COUNTERFACTUAL.value,
    }
    if alt.outcome.ok and alt.kpi and result.kpi and alt.kpi.program_finish and result.kpi.program_finish:
        axis = compiled.axis
        out["program_finish_delta_wd"] = axis.boundary_after(alt.kpi.program_finish) - axis.boundary_after(
            result.kpi.program_finish
        )
        out["late_milestones_delta"] = alt.kpi.late_count - result.kpi.late_count
        out["tardiness_delta_wd"] = alt.kpi.tardiness_wd - result.kpi.tardiness_wd
        moved = sorted(
            (r.task_id for r in alt.tasks if r.start_index != result.task(r.task_id).start_index),
        )
        out["other_tasks_moved"] = len([t for t in moved if t != task_id])
        out["text"] = (
            f"Если оставить «{row.name}» на утверждённых датах: окончание программы "
            f"{out['program_finish_delta_wd']:+d}\u00a0р.д., "
            f"просроченных вех {out['late_milestones_delta']:+d}, "
            f"сдвинется других работ: {out['other_tasks_moved']}"
        )
        return out
    way = f" в режиме {row.mode_code}" if row.mode_code is not None else ""
    refused = f"Оставить «{row.name}» на утверждённых датах{way} нельзя"
    if alt.outcome.claim is not Claim.INFEASIBLE:
        out["text"] = (
            f"Плана с «{row.name}» на утверждённых датах не найдено за {config.time_limit_s} с "
            "(невыполнимость не доказана)"
        )
        return out
    edits = _edits_only(levers)
    bare = kept(edits) if edits != replace(levers, hold={}) else alt
    out["scope"] = "program" if bare.outcome.claim is Claim.INFEASIBLE else "variant"
    if out["scope"] == "program":
        out["text"] = f"{refused}: доказано, что план невыполним"
    elif bare.outcome.ok:
        out["text"] = f"{refused} в условиях этого варианта; без его резерва и пределов такой план есть"
    else:
        out["text"] = (
            f"{refused} в условиях этого варианта; есть ли такой план без его резерва и пределов, "
            f"за {config.time_limit_s} с не выяснено"
        )
    return out


def _edits_only(levers: Adjustments) -> Adjustments:
    """The levers without the reserve, caps and holds of the variant: the planner's own edits stay."""
    moved = levers.last_start.keys()
    return replace(
        levers,
        extra_lo={key: value for key, value in levers.extra_lo.items() if key in moved},
        extra_hi={key: value for key, value in levers.extra_hi.items() if key in moved},
        hold={},
        capacity_scale={},
    )


def _stored_config(result: PlanResult) -> SolveConfig:
    """The solver settings stored with ``result``, with the 10 s counterfactual limit."""
    config = result.evidence.get("config")
    solve = config.get("solve") if isinstance(config, dict) else None
    if not isinstance(solve, dict):
        return SolveConfig(time_limit_s=10)
    known = {name for name in SolveConfig.__dataclass_fields__ if name != "time_limit_s"}
    try:
        return SolveConfig(time_limit_s=10, **{key: value for key, value in solve.items() if key in known})
    except (TypeError, ValueError):
        return SolveConfig(time_limit_s=10)


def attach_counterfactuals(
    program: OKRProgram, result: PlanResult, *, top: int = 3, config: SolveConfig | None = None
) -> None:
    for item in result.explanations[:top]:
        if item.shift_wd > 0:
            item.counterfactual = counterfactual(program, result, item.task_id, config)


# ---------- infeasibility witness ----------


@dataclass(frozen=True)
class Requirement:
    kind: str
    ref: str
    text: str


_LATEST_SUFFIX = "#latest_finish"
_ABSENCE = {
    "VACATION": "отпуск",
    "MAINTENANCE": "ремонт",
    "BOOKED_EXTERNAL": "внешняя бронь",
    "OTHER": "прочее",
}


def relaxable_requirements(program: OKRProgram) -> list[Requirement]:
    out: list[Requirement] = []
    for task in program.tasks:
        if task.status is TaskStatus.DONE:
            continue
        # Each bound is its own requirement: relaxing one must not relax the other.
        if task.deadline is not None:
            out.append(
                Requirement("deadline", task.id, f"директивный срок «{task.name}» {task.deadline:%d.%m.%Y}")
            )
        if task.latest_finish is not None:
            out.append(
                Requirement(
                    "deadline",
                    f"{task.id}{_LATEST_SUFFIX}",
                    f"окончание не позже {task.latest_finish:%d.%m.%Y} у «{task.name}»",
                )
            )
        if task.pinned:
            out.append(Requirement("pinned", task.id, f"закрепление «{task.name}»"))
        if task.shift_limit_wd is not None:
            out.append(
                Requirement(
                    "shift_limit", task.id, f"лимит сдвига «{task.name}» {task.shift_limit_wd}\u00a0р.д."
                )
            )
        if task.earliest_start is not None:
            out.append(
                Requirement(
                    "earliest_start", task.id, f"«не раньше» {task.earliest_start:%d.%m.%Y} у «{task.name}»"
                )
            )
    for project in program.projects:
        if project.deadline is not None:
            out.append(
                Requirement(
                    "project_deadline", project.id, f"срок ОКР {project.code} {project.deadline:%d.%m.%Y}"
                )
            )
    if program.freeze.freeze_until is not None:
        out.append(
            Requirement("freeze", "freeze", f"заморозка плана до {program.freeze.freeze_until:%d.%m.%Y}")
        )
    names = {resource.id: resource.name for resource in program.resources}
    for index, row in enumerate(program.capacity_exceptions):
        out.append(
            Requirement(
                "capacity_exception",
                str(index),
                f"недоступность «{names.get(row.resource_id, row.resource_id)}» "
                f"{row.start:%d.%m.%Y}–{row.end:%d.%m.%Y} "
                f"({_ABSENCE.get(row.reason.value, row.reason.value)})",
            )
        )
    for edge in program.dependencies:
        if edge.hard and edge.max_lag_wd is not None:
            out.append(
                Requirement(
                    "max_lag",
                    f"{edge.src_task_id}>{edge.dst_task_id}",
                    f"максимальный лаг {edge.max_lag_wd}\u00a0р.д. между "
                    f"«{program.task(edge.src_task_id).name}» и «{program.task(edge.dst_task_id).name}»",
                )
            )
    return out


def relax(program: OKRProgram, dropped: list[Requirement]) -> OKRProgram:
    data = program.model_dump()
    by_kind: dict[str, set[str]] = defaultdict(set)
    for item in dropped:
        by_kind[item.kind].add(item.ref)
    for task in data["tasks"]:
        if task["id"] in by_kind["deadline"]:
            task["deadline"] = None
        if f"{task['id']}{_LATEST_SUFFIX}" in by_kind["deadline"]:
            task["latest_finish"] = None
        if task["id"] in by_kind["pinned"]:
            task["pinned"] = False
        if task["id"] in by_kind["shift_limit"]:
            task["shift_limit_wd"] = None
        if task["id"] in by_kind["earliest_start"]:
            task["earliest_start"] = None
    for project in data["projects"]:
        if project["id"] in by_kind["project_deadline"]:
            project["deadline"] = None
    if by_kind["freeze"]:
        data["freeze"]["freeze_until"] = None
    data["capacity_exceptions"] = [
        row
        for index, row in enumerate(data["capacity_exceptions"])
        if str(index) not in by_kind["capacity_exception"]
    ]
    for edge in data["dependencies"]:
        if f"{edge['src_task_id']}>{edge['dst_task_id']}" in by_kind["max_lag"]:
            edge["max_lag_wd"] = None
    return OKRProgram.model_validate(data)


def _status(program: OKRProgram, config: SolveConfig) -> str:
    return _known(plan(program, config, any_plan=True).outcome)


def _known(outcome: Outcome) -> str:
    """``infeasible`` needs a proof over every choice of people; ``feasible`` a plan checked twice."""
    if outcome.ok:
        return "feasible"
    return "infeasible" if outcome.claim is Claim.INFEASIBLE else "unknown"


def infeasibility_witness(
    program: OKRProgram, *, time_limit_s: int = 8, max_probes: int = 200
) -> dict[str, Any]:
    """Deletion filter (chunked) over relaxable hard requirements.

    Every kept requirement is necessary for infeasibility under the probe
    budget: removing it alone from the witness makes the program feasible or
    unknown. ``unknown`` probes keep the requirement and mark the witness
    ``minimal=False``.

    The witness is one minimal set of requirements that cannot all hold, not
    the cause: the program can hold other such sets, so relaxing this one alone
    may leave it infeasible. The text says so unless the solver checked that
    relaxing one requirement of the set is enough (``alone_sufficient``), and
    drops the word "minimal" when a probe did not finish (``minimal=False``).
    """
    config = SolveConfig(time_limit_s=time_limit_s, objective="due")
    requirements = relaxable_requirements(program)
    if _status(program, config) != "infeasible":
        return {"infeasible": False}
    if started := started_overloads(program):
        rows = [
            {"kind": "started_overload", "ref": item.resource_id or "", "text": item.message}
            for item in started
        ]
        return {
            "infeasible": True,
            "fact_kind": CauseKind.INFEASIBILITY_CONFLICT.value,
            "witness": rows,
            "minimal": len(rows) == 1,
            "text": "; ".join(row["text"] for row in rows) + ". Сроки и закрепления тут ни при чём",
            "advice": "Уменьшите загрузку одной из начатых работ, дайте ей другой ресурс или отложите её "
            "остаток: сделанное отметьте выполненным, а остаток заведите новой работой",
        }
    bare = plan(relax(program, requirements), config, any_plan=True).outcome
    if _known(bare) == "infeasible":
        why = "; ".join(reasons(bare.detail, program)) or "не хватает горизонта планирования или ресурсов"
        return {
            "infeasible": True,
            "fact_kind": CauseKind.INFEASIBILITY_CONFLICT.value,
            "witness": [],
            "minimal": True,
            "text": f"Даже без директивных сроков и закреплений план не строится: {why}",
        }
    kept = list(requirements)
    probes, minimal = 0, True
    index, chunk = 0, max(1, len(kept) // 2)
    while index < len(kept) and probes < max_probes:
        rest = kept[:index] + kept[index + chunk :]
        probes += 1
        status = _status(relax(program, [r for r in requirements if r not in rest]), config)
        if status == "infeasible":
            kept = rest
            chunk = max(1, min(chunk, len(kept) - index))
        elif chunk > 1:
            chunk //= 2
        else:
            minimal = minimal and status == "feasible"
            index += 1
    if index < len(kept):
        minimal = False
    witness = [_needed_relaxation(program, item, config) for item in kept[:5]] + [
        {"kind": item.kind, "ref": item.ref, "text": item.text} for item in kept[5:]
    ]
    return {
        "infeasible": True,
        "fact_kind": CauseKind.INFEASIBILITY_CONFLICT.value,
        "witness": witness,
        "minimal": minimal,
        "probes": probes,
        "text": _witness_text(witness, minimal=minimal),
        "advice": _witness_advice(witness),
    }


def _witness_advice(witness: list[dict[str, Any]]) -> str:
    """What relaxing a single requirement does, where the solver has checked it."""
    flags = [item.get("alone_sufficient") for item in witness]
    if len(witness) == 1:
        if flags == [False]:
            return "Снять только это требование недостаточно: план всё равно не строится"
        return ""
    if any("alone_sufficient" not in item for item in witness):
        return ""
    if all(flag is True for flag in flags):
        return "Достаточно ослабить любое из них"
    if all(flag is False for flag in flags):
        return "Ослабления любого одного из них недостаточно: план всё равно не строится"
    return ""


def _witness_scope(witness: list[dict[str, Any]], *, minimal: bool = True) -> str:
    """The witness is one minimal set; say when relaxing only it may not be enough."""
    flags = [item.get("alone_sufficient") for item in witness]
    scope = f"Это один {'минимальный ' if minimal else ''}набор несовместимых требований"
    if any(flag is True for flag in flags):
        # One requirement of the set relaxed alone already gives a plan, so the whole set does too.
        return scope
    if any(flag is False for flag in flags):
        # A requirement whose relaxation alone leaves no plan: another set without it blocks the plan.
        others = f"{scope}, у программы есть и другие"
        return others if len(witness) == 1 else f"{others}, и ослабления только этого набора может не хватить"
    return f"{scope}, не обязательно единственный: если ослабить только его, план может не строиться и дальше"


def _witness_text(witness: list[dict[str, Any]], *, minimal: bool = True) -> str:
    lead = (
        "Требование, из-за которого план не строится"
        if len(witness) == 1
        else "Требования, которые нельзя выполнить вместе"
    )
    text = f"{lead}: " + "; ".join(str(item.get("text") or item.get("ref")) for item in witness)
    note = "" if minimal else "Набор может быть не минимальным: не все проверки уложились в лимит"
    parts = (text, _witness_scope(witness, minimal=minimal), note, _witness_advice(witness))
    return ". ".join(part for part in parts if part)


def _earliest_finish(
    program: OKRProgram, config: SolveConfig, *, task_id: str = "", project_id: str = ""
) -> date | None:
    """The earliest finish of a task or of an OKR the solver finds when it is the whole objective.

    Every other soft date is dropped and this finish is due at the status date, so the kernel's
    tardiness is the finish itself; hard constraints stay. The earliest possible finish when the
    solve is OPTIMAL, otherwise a date the solver reached. ``None`` without an accepted plan.
    """
    data = program.model_dump()
    for row in data["tasks"]:
        row["due_date"] = None
    for row in data["projects"]:
        row["due_date"] = program.program.planning_start if row["id"] == project_id else None
    found = plan(
        OKRProgram.model_validate(data),
        SolveConfig(time_limit_s=config.time_limit_s, objective="due"),
        adjustments=Adjustments(due_override={task_id: 0} if task_id else None),
    )
    if not found.outcome.ok:
        return None
    return max(row.finish for row in found.tasks if task_id == row.task_id or project_id == row.project_id)


def _needed_relaxation(program: OKRProgram, item: Requirement, config: SolveConfig) -> dict[str, Any]:
    out: dict[str, Any] = {"kind": item.kind, "ref": item.ref, "text": item.text}
    if item.kind not in ("deadline", "project_deadline"):
        return out
    without = relax(program, [item])
    relaxed = plan(without, SolveConfig(time_limit_s=config.time_limit_s, objective="due"))
    if not relaxed.outcome.ok:
        out["alone_sufficient"] = False if relaxed.outcome.claim.value == "INFEASIBLE" else None
        return out
    if item.kind == "deadline":
        task_id = item.ref.removesuffix(_LATEST_SUFFIX)
        finish: date = relaxed.task(task_id).finish
        earliest = _earliest_finish(without, config, task_id=task_id)
        bound = program.task(task_id)
        target = bound.latest_finish if item.ref.endswith(_LATEST_SUFFIX) else bound.deadline
    else:
        finish = max(r.finish for r in relaxed.tasks if r.project_id == item.ref)
        earliest = _earliest_finish(without, config, project_id=item.ref)
        target = next(p.deadline for p in program.projects if p.id == item.ref)
    # That plan weighs every other date, not this one: the finish asked for on its own may be earlier.
    if earliest is not None and earliest < finish:
        finish = earliest
    out["alone_sufficient"] = True
    out["achievable_date"] = finish.isoformat()
    if target is not None:
        axis = compile_program(program).axis
        out["relax_by_wd"] = max(0, axis.boundary_after(finish) - axis.boundary_after(target))
        out["suggestion"] = f"перенести срок на {finish:%d.%m.%Y} (+{out['relax_by_wd']}\u00a0р.д.)"
    return out
