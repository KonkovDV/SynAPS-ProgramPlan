"""Why was a task moved (requirement F5) and why is a program infeasible.

Explanations are computed from the FINAL verified plan, never invented:

* binding cause of every start: window bound (status date, earliest start,
  shift limit, pinned, scenario), a tight dependency, or a resource that is
  full the day before (with its occupants and their OKR projects), or a
  calendar closure (vacation, maintenance);
* a causal chain that follows tight dependencies up to the root cause;
* counterfactuals: re-solve with the task kept at its approved dates;
* infeasibility witness: a deletion-minimal set of relaxable hard requirements
  (deadlines, pins, freeze, shift limits, capacity exceptions, max lags) that
  together make the program infeasible, each with the relaxation it needs.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from synaps_programplan.compiler import (
    Compiled,
    anchor_is_end_dst,
    anchor_is_end_src,
    changeover_leads,
    compile_program,
)
from synaps_programplan.evidence import fingerprint
from synaps_programplan.model import (
    DependencyType,
    OKRProgram,
    ResourceKind,
    Task,
    TaskStatus,
    required_changeover,
)
from synaps_programplan.planner import (
    Adjustments,
    SolveConfig,
    adjustments_of,
    plan,
    plan_hash,
    plan_levers,
)
from synaps_programplan.result import CauseKind, Claim, Explanation, ExplanationFact, PlanResult, TaskPlan
from synaps_programplan.wording import LINK_WORDS, fte_share, joined, plural

_WINDOW_TEXT = {
    "status_date": "не может начаться раньше даты статуса программы",
    "earliest_start": "ограничение «не раньше» в исходном плане",
    "shift_limit": "достигнут допустимый лимит сдвига",
    "pinned": "работа закреплена",
    "frozen": "работа в зоне заморозки плана",
    "in_progress": "работа уже выполняется",
    "scenario": (
        "ограничение варианта: не раньше утверждённых дат, закрепление при ручной правке "
        "или пересчёт с минимумом перестановок"
    ),
}


@dataclass(frozen=True)
class _Cause:
    code: str
    refs: list[str]
    text: str
    kind: CauseKind
    resource_id: str | None = None
    blocker_task_id: str | None = None
    dates: tuple[str, ...] = ()


_WINDOW_KIND = {
    "status_date": CauseKind.STATUS_DATE,
    "earliest_start": CauseKind.EARLIEST_START,
    "shift_limit": CauseKind.BASELINE,
    "pinned": CauseKind.BASELINE,
    "frozen": CauseKind.FREEZE_WINDOW,
    "in_progress": CauseKind.IN_PROGRESS,
    "scenario": CauseKind.BASELINE,
}

_RESERVED: frozenset[CauseKind] = frozenset()


@dataclass
class _Ctx:
    program: OKRProgram
    compiled: Compiled
    rows: dict[str, TaskPlan]
    load: dict[str, list[int]]
    avail: dict[str, list[int]]
    users: dict[str, list[TaskPlan]]
    names: dict[str, str]
    projects: dict[str, str]
    # Working days of changeover a job books its resources over before it starts.
    leads: dict[str, int] = field(default_factory=dict)
    articles: set[str] = field(default_factory=set)
    cache: dict[str, _Cause] = field(default_factory=dict)

    def books(self, row: TaskPlan, day: int) -> bool:
        """The job holds its resources on ``day``: its work or the changeover right before it."""
        return row.start_index - self.leads.get(row.task_id, 0) <= day < row.end_index


def explain(
    program: OKRProgram,
    result: PlanResult,
    *,
    adjustments: Adjustments | None = None,
    limit: int | None = None,
) -> list[Explanation]:
    """Explanations for every moved task and every late milestone of an accepted plan."""
    if not result.outcome.ok:
        return []
    if adjustments is None:
        adjustments = plan_levers(program, result)
    ctx = _context(program, result, adjustments)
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
        cause = _cause(ctx, row.task_id)
        chain = _chain(ctx, row.task_id)
        shift = row.shift_wd or 0
        head = f"«{row.name}»"
        if shift > 0:
            head += f" сдвинута на {shift}\u00a0р.д. позже"  # the number stays with its unit
        elif shift < 0:
            head += f" перенесена на {-shift}\u00a0р.д. раньше"
        root = ""
        if len(chain) > 1:
            root_cause = _cause(ctx, chain[-1])
            if root_cause.code not in (*_CHAINED, "CYCLE_GUARD"):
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
            mode_text = f"выбран режим {chosen.code}, {chosen.duration_wd} р.д."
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
    # Tasks a link can hold this one by: predecessors, and successors with a maximum lag.
    linked: dict[str, set[str]] = defaultdict(set)
    for edge in program.dependencies:
        linked[edge.dst_task_id].add(edge.src_task_id)
        if edge.max_lag_wd is not None:
            linked[edge.src_task_id].add(edge.dst_task_id)
    errors: list[str] = []
    covered: set[str] = set()
    for item in result.explanations:
        fact = item.fact
        if fact is None:
            errors.append(f"{item.task_id}: у причины нет факта")
            continue
        covered.add(item.task_id)
        if fact.kind in _RESERVED:
            errors.append(
                f"{item.task_id}: тип {fact.kind.value} зарезервирован и в этом плане не проверяется"
            )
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


def _context(program: OKRProgram, result: PlanResult, adjustments: Adjustments) -> _Ctx:
    compiled = compile_program(
        program,
        extra_lo=adjustments.extra_lo,
        extra_hi=adjustments.extra_hi,
        last_start=adjustments.last_start,
        capacity_scale=adjustments.capacity_scale,
        due_override=adjustments.due_override,
        ignore_due_projects=adjustments.ignore_due_projects,
    )
    horizon = len(compiled.axis)
    rows = {row.task_id: row for row in result.tasks}
    tasks = {task.id: task for task in program.tasks}
    load = {resource.id: [0] * horizon for resource in program.resources}
    users: dict[str, list[TaskPlan]] = defaultdict(list)
    active = [row for row in result.tasks if row.status is not TaskStatus.DONE]
    leads = changeover_leads(compiled, {row.task_id: (row.start_index, row.end_index) for row in active})
    for row in active:
        first = max(0, row.start_index - leads.get(row.task_id, 0))
        for rid, (units, _skill) in _booked(tasks[row.task_id], row).items():
            users[rid].append(row)
            for day in range(first, min(horizon, row.end_index)):
                load[rid][day] += units
    avail: dict[str, list[int]] = {}
    for resource in program.resources:
        cap = max(1, int(resource.capacity_units * adjustments.capacity_scale.get(resource.id, 1.0)))
        avail[resource.id] = [min(cap, units) for units in compiled.availability[resource.id]]
    return _Ctx(
        program=program,
        compiled=compiled,
        rows=rows,
        load=load,
        avail=avail,
        users=users,
        names={task.id: task.name for task in program.tasks},
        projects={task.id: task.project_id for task in program.tasks},
        leads=leads,
        articles={article.resource_id for article in program.articles},
    )


def _booked(task: Task, row: TaskPlan) -> dict[str, tuple[int, bool]]:
    """Resource -> (units, demanded as a skill) of one row: demands on one person are one sum."""
    out: dict[str, tuple[int, bool]] = {}
    for demand in task.demands_for(row.mode_code):
        rid = demand.resource_id or row.bound.get(demand.skill_id or "")
        if rid is None:
            continue
        units, skill = out.get(rid, (0, demand.skill_id is not None))
        out[rid] = (units + demand.units, skill)
    return out


def _edge_bounds(ctx: _Ctx, task_id: str) -> list[tuple[int, str, str]]:
    """(bound on start, source task, relation text) for incoming hard dependencies."""
    out: list[tuple[int, str, str]] = []
    # The days this plan gives the task: with execution modes the window knows only the shortest.
    duration = ctx.rows[task_id].end_index - ctx.rows[task_id].start_index
    for edge in ctx.program.dependencies:
        if edge.dst_task_id != task_id or not edge.hard or edge.src_task_id not in ctx.rows:
            continue
        value = _source_anchor(ctx, edge.src_task_id, edge.type)
        bound = value + edge.lag_wd - (duration if anchor_is_end_dst(edge.type) else 0)
        lag = f" с лагом {edge.lag_wd:+d} р.д." if edge.lag_wd else ""
        out.append((bound, edge.src_task_id, f"«{LINK_WORDS[edge.type.value]}»{lag}"))
    return out


def _source_anchor(ctx: _Ctx, src: str, kind: DependencyType) -> int:
    """Axis index of the end or start of ``src`` that a link of type ``kind`` counts from.

    Finished work and the start of started work are fixed anchors before the
    status date, as the compiler reads them (``Compiled.fixed_anchor``); the row
    of started work starts at index 0 of the axis, not at its actual start.
    """
    end = anchor_is_end_src(kind)
    anchor = ctx.compiled.fixed_anchor.get(src)
    if anchor is not None:
        fixed = anchor[1] if end else anchor[0]
        if fixed is not None:
            return fixed
    row = ctx.rows[src]
    return row.end_index if end else row.start_index


def _window_cause(reason: str) -> _Cause:
    return _Cause(
        code=f"WINDOW_{reason.upper()}",
        refs=[],
        text=_WINDOW_TEXT.get(reason, reason),
        kind=_WINDOW_KIND.get(reason, CauseKind.OPTIMIZER_CHOICE),
    )


def _max_lag_holds(ctx: _Ctx, task_id: str, src: str, start: int) -> bool:
    duration = ctx.rows[task_id].end_index - ctx.rows[task_id].start_index
    for edge in ctx.program.dependencies:
        if edge.dst_task_id != task_id or edge.src_task_id != src or not edge.hard or edge.max_lag_wd is None:
            continue
        value = _source_anchor(ctx, src, edge.type)
        bound = value + edge.max_lag_wd - (duration if anchor_is_end_dst(edge.type) else 0)
        if bound == start:
            return True
    return False


def _cause(ctx: _Ctx, task_id: str) -> _Cause:
    if task_id in ctx.cache:
        return ctx.cache[task_id]
    ctx.cache[task_id] = _Cause("CYCLE_GUARD", [], "", CauseKind.PRECEDENCE)
    row = ctx.rows[task_id]
    window = ctx.compiled.windows[task_id]
    start = row.start_index
    # Finished work is a bound of the window (``DEPENDENCY_DONE`` below), not a link to follow:
    # it has no window and no cause of its own.
    tight = [
        (src, rel)
        for bound, src, rel in _edge_bounds(ctx, task_id)
        if bound == start and ctx.rows[src].status is not TaskStatus.DONE
    ]
    if window.fixed:
        answer = _window_cause(window.reasons_lo[-1])
    elif tight:
        src, rel = sorted(tight)[0]
        cross = ctx.projects[src] != ctx.projects[task_id]
        answer = _Cause(
            code="CROSS_PROJECT_DEPENDENCY" if cross else "DEPENDENCY",
            refs=[src],
            text=(
                f"ждёт «{ctx.names[src]}» (связь {rel}"
                + (f", {_project_code(ctx, ctx.projects[src])}" if cross else "")
                + ")"
            ),
            kind=CauseKind.MAX_LAG if _max_lag_holds(ctx, task_id, src, start) else CauseKind.PRECEDENCE,
            blocker_task_id=src,
            dates=(ctx.rows[src].start.isoformat(),),
        )
    elif start == window.first_start(row.end_index - start):
        reason = window.reasons_lo[-1]
        if reason.startswith("dep:"):
            src = reason[4:]
            answer = _Cause(
                code="DEPENDENCY_DONE",
                refs=[src],
                text=f"ждёт выполненную или начатую работу «{ctx.names.get(src, src)}»",
                kind=CauseKind.PRECEDENCE,
                blocker_task_id=src,
            )
        else:
            answer = _window_cause(reason)
    else:
        answer = (
            _changeover_cause(ctx, row)
            or _resource_cause(ctx, row)
            or _stand_queue_cause(ctx, row)
            or _max_lag_cause(ctx, row)
            or _Cause(
                code="OPTIMIZER_CHOICE",
                refs=[],
                text="дату выбрал оптимизатор ради общей цели, ни одно ограничение её не держит",
                kind=CauseKind.OPTIMIZER_CHOICE,
            )
        )
    ctx.cache[task_id] = answer
    return answer


def _stand_queue_cause(ctx: _Ctx, row: TaskPlan) -> _Cause | None:
    """A stand with a changeover matrix runs one job at a time, whatever its capacity."""
    place = ctx.compiled.stand_task.get(row.task_id)
    if place is None:
        return None
    for other in sorted(ctx.users.get(place[0], []), key=lambda item: item.task_id):
        named = ctx.compiled.stand_task.get(other.task_id)
        if other.task_id == row.task_id or named is None or named[0] != place[0]:
            continue
        if other.end_index != row.start_index or other.end_index == other.start_index:
            continue
        foreign = ctx.projects[other.task_id] != row.project_id
        return _Cause(
            code="RESOURCE_CONTENTION" if foreign else "RESOURCE_BUSY",
            refs=[place[0], other.task_id],
            text=(
                f"стенд «{_resource_name(ctx, place[0])}» с переналадкой ведёт одну работу за раз и занят "
                f"по {other.finish:%d.%m.%Y} работой «{ctx.names[other.task_id]}»"
                + (f" ({_project_code(ctx, ctx.projects[other.task_id])})" if foreign else "")
            ),
            kind=_load_kind(ctx, place[0], False),
            resource_id=place[0],
            blocker_task_id=other.task_id,
            dates=(other.finish.isoformat(),),
        )
    return None


def _max_lag_cause(ctx: _Ctx, row: TaskPlan) -> _Cause | None:
    """A maximum lag to a successor that waits for something else holds this task back."""
    for edge in ctx.program.dependencies:
        if edge.src_task_id != row.task_id or not edge.hard or edge.max_lag_wd is None:
            continue
        dst = ctx.rows.get(edge.dst_task_id)
        if dst is None or dst.status is TaskStatus.DONE:
            continue
        end_dst = anchor_is_end_dst(edge.type)
        if dst.status is TaskStatus.IN_PROGRESS and not end_dst:
            continue
        gap = (dst.end_index if end_dst else dst.start_index) - (
            row.end_index if anchor_is_end_src(edge.type) else row.start_index
        )
        if gap != edge.max_lag_wd:
            continue
        return _Cause(
            code="MAX_LAG_HOLD",
            refs=[dst.task_id],
            text=(
                f"между ней и «{ctx.names[dst.task_id]}» допустимо не больше {edge.max_lag_wd}\u00a0р.д. "
                f"(связь «{LINK_WORDS[edge.type.value]}»): начать раньше нельзя, пока не готова та работа"
            ),
            kind=CauseKind.MAX_LAG,
            blocker_task_id=dst.task_id,
            dates=(dst.start.isoformat(),),
        )
    return None


def _changeover_cause(ctx: _Ctx, row: TaskPlan) -> _Cause | None:
    task = ctx.program.task(row.task_id)
    if not task.stand_state_id or not ctx.program.changeovers:
        return None
    states = {item.id: item for item in ctx.program.stand_states}
    named = states.get(task.stand_state_id)
    if named is None:
        return None
    start = row.start_index
    best: tuple[int, str] | None = None
    for other in ctx.rows.values():
        if other.task_id == row.task_id or other.end_index > start:
            continue
        previous = ctx.program.task(other.task_id)
        if previous.stand_state_id is None:
            continue
        previous_state = states.get(previous.stand_state_id)
        if previous_state is None or previous_state.resource_id != named.resource_id:
            continue
        required = required_changeover(
            ctx.program, named.resource_id, previous.stand_state_id, task.stand_state_id
        )
        if required <= 0 or other.end_index + required != start:
            continue
        if best is None or other.end_index > best[0]:
            best = (other.end_index, other.task_id)
    if best is None:
        return None
    previous_id = best[1]
    previous = ctx.program.task(previous_id)
    required = required_changeover(
        ctx.program, named.resource_id, previous.stand_state_id or "", task.stand_state_id
    )
    return _Cause(
        code=CauseKind.SETUP_TRANSITION.value,
        refs=[previous_id],
        text=(
            f"переналадка стенда «{_resource_name(ctx, named.resource_id)}» с {previous.stand_state_id} "
            f"на {task.stand_state_id}, {required} р.д."
        ),
        kind=CauseKind.SETUP_TRANSITION,
        resource_id=named.resource_id,
        blocker_task_id=previous_id,
        dates=(ctx.rows[previous_id].finish.isoformat(),),
    )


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


def _resource_cause(ctx: _Ctx, row: TaskPlan) -> _Cause | None:
    """The resource that is not free when the task is put one day earlier, changeover included."""
    task = ctx.program.task(row.task_id)
    lead = ctx.leads.get(row.task_id, 0)
    probe = row.start_index - 1
    last = min(probe + row.duration_wd, len(ctx.compiled.axis))
    reserve: _Cause | None = None
    for rid, (needed, skill) in _booked(task, row).items():
        if rid not in ctx.avail:
            continue
        for day in range(max(probe - lead, 0), last):
            own = needed if ctx.books(row, day) else 0
            if ctx.load[rid][day] - own + needed <= ctx.avail[rid][day]:
                continue
            resource = next(item for item in ctx.program.resources if item.id == rid)
            occupants = [
                other.task_id
                for other in ctx.users[rid]
                if other.task_id != row.task_id and ctx.books(other, day)
            ]
            when = f"{ctx.compiled.axis.days[day]:%d.%m.%Y}"
            raw = ctx.compiled.availability[rid][day]
            amount = fte_share if resource.kind is ResourceKind.PERSON else str
            if not occupants and raw > 0:
                if reserve is None:
                    reserve = _Cause(
                        code="CAPACITY_RESERVE",
                        refs=[rid],
                        text=(
                            f"у ресурса «{resource.name}» резерв варианта оставил "
                            f"{amount(ctx.avail[rid][day])} из {amount(raw)}, "
                            f"а работе нужно {amount(needed)} ({when})"
                        ),
                        kind=_load_kind(ctx, rid, skill),
                        resource_id=rid,
                    )
                continue
            if not occupants:
                return _Cause(
                    code="CALENDAR_CLOSURE",
                    refs=[rid],
                    text=f"ресурс «{resource.name}» недоступен {when}: отпуск, ремонт или календарь ресурса",
                    kind=_closure_kind(ctx, rid, day, skill),
                    resource_id=rid,
                )
            others = sorted({ctx.projects[item] for item in occupants} - {row.project_id})
            shown = [f"«{ctx.names[item]}»" for item in occupants[:3]]
            works = ("работой " if len(shown) == 1 else "работами ") + joined(shown)
            foreign = ", ".join(_project_code(ctx, item) for item in others)
            blocker = occupants[0]
            return _Cause(
                code="RESOURCE_CONTENTION" if others else "RESOURCE_BUSY",
                refs=[rid, *occupants],
                text=f"ресурс «{resource.name}» занят {when} {works}" + (f" ({foreign})" if foreign else ""),
                kind=_load_kind(ctx, rid, skill),
                resource_id=rid,
                blocker_task_id=blocker,
                dates=(ctx.rows[blocker].start.isoformat(),),
            )
    return reserve


# Causes that name another task to look at next: the chain follows them to the root cause.
_CHAINED = ("DEPENDENCY", "CROSS_PROJECT_DEPENDENCY", "MAX_LAG_HOLD")


def _chain(ctx: _Ctx, task_id: str, depth: int = 40) -> list[str]:
    chain = [task_id]
    current = task_id
    for _ in range(depth):
        cause = _cause(ctx, current)
        if cause.code not in _CHAINED or not cause.refs or cause.refs[0] in chain:
            break
        current = cause.refs[0]
        chain.append(current)
    return chain


# ---------- counterfactuals ----------


def counterfactual(
    program: OKRProgram, result: PlanResult, task_id: str, config: SolveConfig | None = None
) -> dict[str, Any]:
    """Re-solve with ``task_id`` kept at its approved start; report KPI deltas.

    The re-solve is the plan's own: its objective and solver settings (with a
    10 s limit unless ``config`` is given) and its scenario levers, so the
    difference comes from keeping the task, not from a change of objective,
    capacity reserve or finish caps.
    """
    config = config or _stored_config(result)
    row = result.task(task_id)
    compiled = compile_program(program)
    if row.shift_wd is None or task_id not in compiled.windows:
        return {"task_id": task_id, "applicable": False}
    ref = row.start_index - row.shift_wd
    levers = adjustments_of(result)
    # In the execution mode the plan chose: "kept" is the start and the way of doing the work.
    end = ref + row.end_index - row.start_index
    keep = Adjustments(
        extra_lo={**levers.extra_lo, task_id: max(ref, levers.extra_lo.get(task_id, ref))},
        extra_hi={**levers.extra_hi, task_id: min(end, levers.extra_hi.get(task_id, end))},
        last_start={**levers.last_start, task_id: min(ref, levers.last_start.get(task_id, ref))},
        capacity_scale=dict(levers.capacity_scale),
        due_override=levers.due_override,
        ignore_due_projects=levers.ignore_due_projects,
    )
    alt = plan(program, config, scenario_id=f"cf:{task_id}", label="контрфакт", adjustments=keep)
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
            f"{out['program_finish_delta_wd']:+d} р.д., "
            f"просроченных вех {out['late_milestones_delta']:+d}, "
            f"сдвинется других работ: {out['other_tasks_moved']}"
        )
    elif alt.outcome.claim.value == "INFEASIBLE":
        way = f" в режиме {row.mode_code}" if row.mode_code is not None else ""
        out["text"] = (
            f"Оставить «{row.name}» на утверждённых датах{way} нельзя: доказано, что план невыполним"
        )
    else:
        out["text"] = (
            f"Плана с «{row.name}» на утверждённых датах не найдено за {config.time_limit_s} с "
            "(невыполнимость не доказана)"
        )
    return out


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
                Requirement("shift_limit", task.id, f"лимит сдвига «{task.name}» {task.shift_limit_wd} р.д.")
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
                    f"максимальный лаг {edge.max_lag_wd} р.д. между «{program.task(edge.src_task_id).name}» "
                    f"и «{program.task(edge.dst_task_id).name}»",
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
    """``infeasible`` needs a CP-SAT proof on the pooled model (a relaxation of
    named staffing); ``feasible`` needs a fully verified plan."""
    outcome = plan(program, config).outcome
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
    if _status(relax(program, requirements), config) == "infeasible":
        return {
            "infeasible": True,
            "fact_kind": CauseKind.INFEASIBILITY_CONFLICT.value,
            "witness": [],
            "minimal": True,
            "text": "Даже без директивных сроков и закреплений план не строится: "
            "не хватает горизонта планирования или ресурсов (резерв ресурса < требования работы)",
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


def _earliest_finish(program: OKRProgram, task_id: str, config: SolveConfig) -> date | None:
    """The earliest finish of ``task_id`` the solver finds when that finish is the whole objective.

    Every soft date is dropped and the task gets a due date at the status date,
    so the kernel's tardiness is the task's own finish; hard constraints stay.
    The earliest possible finish when the solve is OPTIMAL, otherwise a date
    the solver reached. ``None`` without an accepted plan.
    """
    data = program.model_dump()
    for row in data["tasks"]:
        row["due_date"] = None
    for row in data["projects"]:
        row["due_date"] = None
    bare = OKRProgram.model_validate(data)
    found = plan(
        bare,
        SolveConfig(time_limit_s=config.time_limit_s, objective="due"),
        adjustments=Adjustments(due_override={task_id: 0}),
    )
    return found.task(task_id).finish if found.outcome.ok else None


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
        # That plan weighs every other date, not this task's: ask for the task's own earliest finish.
        earliest = _earliest_finish(without, task_id, config)
        if earliest is not None and earliest < finish:
            finish = earliest
        bound = program.task(task_id)
        target = bound.latest_finish if item.ref.endswith(_LATEST_SUFFIX) else bound.deadline
    else:
        finish = max(r.finish for r in relaxed.tasks if r.project_id == item.ref)
        target = next(p.deadline for p in program.projects if p.id == item.ref)
    out["alone_sufficient"] = True
    out["achievable_date"] = finish.isoformat()
    if target is not None:
        axis = compile_program(program).axis
        out["relax_by_wd"] = max(0, axis.boundary_after(finish) - axis.boundary_after(target))
        out["suggestion"] = f"перенести срок на {finish:%d.%m.%Y} (+{out['relax_by_wd']} р.д.)"
    return out
