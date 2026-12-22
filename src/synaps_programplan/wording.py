"""Russian wording of the independent check's findings for the planner's screens.

The checker writes short English messages and keeps them as they are: they are
part of the plan hash, so a new wording there would turn every saved plan into a
tampered one. The report, the workbench and the edit check show the wording
built here instead, with task names in place of ids and dates as the planner
reads them. A message this module does not recognise is shown unchanged.

The same goes for the reasons why no plan is possible, which the compiler finds
before the solver starts (``Outcome.detail``): ``verdict`` says them in Russian.

The helpers that name tasks, resources, skills and link types are shared with
the conflict analysis of the source plans, so both read the same way.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date
from typing import TYPE_CHECKING

from synaps_programplan.calendar import DayCounter, WorkCalendar
from synaps_programplan.model import FTE_UNITS, OKRProgram, Resource
from synaps_programplan.result import REFUTED_PROOF, Claim, Outcome, Violation

if TYPE_CHECKING:
    from synaps_programplan.second_model import PlanProof

_ID = r"(?P<{}>\S+?)"
_DAY = r"(?P<{}>\d{{4}}-\d{{2}}-\d{{2}})"


def _p(template: str) -> re.Pattern[str]:
    """Pattern from a template where {t:x} is an id and {d:x} a date named x."""
    pattern = re.escape(template)
    pattern = re.sub(r"\\\{t:(\w+)\\\}", lambda m: _ID.format(m.group(1)), pattern)
    pattern = re.sub(r"\\\{d:(\w+)\\\}", lambda m: _DAY.format(m.group(1)), pattern)
    pattern = re.sub(r"\\\{n:(\w+)\\\}", lambda m: f"(?P<{m.group(1)}>-?\\d+)", pattern)
    pattern = re.sub(r"\\\{s:(\w+)\\\}", lambda m: f"(?P<{m.group(1)}>.+?)", pattern)
    return re.compile(pattern + "$")


def listed(items: list[str], most: int = 5) -> str:
    """The first ``most`` of the items and how many more there are."""
    more = f" и ещё {len(items) - most}" if len(items) > most else ""
    return ", ".join(items[:most]) + more


class Names:
    def __init__(self, program: OKRProgram) -> None:
        self.projects = {p.id: p.code for p in program.projects}
        self.tasks = {t.id: t for t in program.tasks}
        self.resources = {r.id: r for r in program.resources}
        self.skills = {s.id: s.name for s in program.skills}
        self._program = program
        self._counter: DayCounter | None = None

    def project(self, project_id: str) -> str:
        return self.projects.get(project_id) or project_id

    def task(self, task_id: str) -> str:
        task = self.tasks.get(task_id)
        if task is None:
            return task_id
        project = self.projects.get(task.project_id)
        return f"«{task.name}» ({project})" if project else f"«{task.name}»"

    def resource(self, resource_id: str) -> str:
        resource = self.resources.get(resource_id)
        return f"«{resource.name}»" if resource else resource_id

    def resource_by_code(self, code: str) -> tuple[str, bool]:
        for resource in self.resources.values():
            if resource.code == code:
                return f"«{resource.name}»", in_shares(resource)
        return code, False

    def skill(self, skill_id: str) -> str:
        return f"«{self.skills[skill_id]}»" if skill_id in self.skills else skill_id

    def period(self, violation: Violation) -> str:
        """' (ДД.ММ.ГГГГ–ДД.ММ.ГГГГ)' of an overload the checker numbered in working days, or ''.

        Two overloads of one resource read alike without their dates.
        """
        start = violation.details.get("start_ordinal")
        end = violation.details.get("end_ordinal")
        if not isinstance(start, int) or not isinstance(end, int) or not 0 <= start < end:
            return ""
        if self._counter is None:
            program = self._program
            cal = next((c for c in program.calendars if c.id == program.program.calendar_id), None)
            if cal is None:
                return ""
            # The checker's counter: the same calendar and the same origin give the same ordinals.
            self._counter = DayCounter(WorkCalendar.from_model(cal))
        return f" ({said_range(self._counter.date_of(start), self._counter.date_of(end - 1))})"


def said_range(first: date, last: date) -> str:
    return f"{first:%d.%m.%Y}" if first == last else f"{first:%d.%m.%Y}–{last:%d.%m.%Y}"


_UNPROVEN = "что его нет, не доказано"
# The verdict of a program without an accepted plan, by its claim or by the solver's status.
_NO_PLAN = {
    Claim.REJECTED.value: "расчёт дал план с нарушениями, проверка его не приняла",
    Claim.UNSUPPORTED_MODEL.value: "быстрый метод не выбирает режимы исполнения работ: нужен точный расчёт",
    "timeout": f"план не найден за отведённое время; {_UNPROVEN}",
    "infeasible": f"план не найден; {_UNPROVEN}",
}


def verdict(outcome: Outcome, program: OKRProgram, *, published: bool = True, variant: bool = False) -> str:
    """What the verdict says to the planner. ``Outcome.detail`` is its reason in technical terms.

    ``published`` is False when the outcome claims acceptance and the publish gate refuses the plan.
    ``variant`` when the plan had to keep more than its program asks for (``on_terms_of_its_own``):
    what is proven is proven about such plans only.
    """
    if outcome.ok and not published:
        return "план не прошёл проверку перед публикацией и не принят"
    says = _verdict_says(outcome)
    if variant and says.startswith("доказано"):
        says = f"в условиях этого варианта {says}"
    if outcome.ok and outcome.detail == REFUTED_PROOF:
        return f"{says}; один из расчётов ошибся: он «доказал», что такого плана нет, и его вывод не учтён"
    if outcome.claim is Claim.INFEASIBLE:
        return ". ".join([says, *reasons(outcome.detail, program)])
    return says


def proven_again(proof: PlanProof) -> str:
    """What the second model says about a saved plan (``second_model.prove``)."""
    if proof.bound > proof.value:
        return "повторный расчёт не признаёт этот план: проверка и расчёт поняли правила по-разному"
    if proof.better is not None:
        tenths = 1000 * (proof.value - proof.better) // proof.value  # at least so much
        by = f"на {tenths // 10},{tenths % 10} %" if tenths else "меньше чем на 0,1 %"
        return f"повторный расчёт нашёл план лучше: {by} по цели расчёта"
    if not proof.gap:
        return "повторный расчёт доказал: по цели расчёта лучшего плана нет"
    return (
        "повторный расчёт не нашёл плана лучше: такой план, если он есть, "
        f"лучше не больше чем на {_percent(proof.gap)} по цели расчёта"
    )


def _percent(gap: float) -> str:
    """An upper bound is rounded up: the figure on the screen never promises more than was proven."""
    tenths = -(-round(gap * 10_000) // 10)
    return f"{tenths // 10},{tenths % 10} %"


def _verdict_says(outcome: Outcome) -> str:
    claim = outcome.claim
    by = "двумя независимыми расчётами" if outcome.proofs == 2 else "одним из двух независимых расчётов"
    if claim is Claim.OPTIMAL:
        return f"доказано {by}: по цели расчёта лучшего плана нет"
    if claim is Claim.INFEASIBLE:
        return f"доказано {by}: плана, который выполняет все требования, нет"
    if claim is Claim.HEURISTIC_FEASIBLE:
        return "план построен быстрым методом, оценки «насколько можно лучше» нет"
    if claim is Claim.FEASIBLE and outcome.gap is None:
        return "план проверен, но насколько он хуже лучшего, расчёт не оценил"
    if claim is Claim.FEASIBLE and outcome.gap is not None:
        best = _percent(outcome.gap)
        return f"доказано: лучший план может быть лучше этого не больше чем на {best} по цели расчёта"
    says = _NO_PLAN.get(claim.value) or _NO_PLAN.get(outcome.solver_status)
    return says or f"расчёт не выполнен: {outcome.detail}"


def _day(text: str) -> str:
    return date.fromisoformat(text).strftime("%d.%m.%Y")


def fte_share(units: int) -> str:
    return f"{units * 100 // FTE_UNITS} %"


def joined(items: list[str]) -> str:
    """«А», «А и Б», «А, Б и В»."""
    if len(items) < 2:
        return "".join(items)
    return f"{', '.join(items[:-1])} и {items[-1]}"


def plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return one
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return few
    return many


LINK_WORDS = {
    "FS": "окончание — начало",
    "SS": "начало — начало",
    "FF": "окончание — окончание",
    "SF": "начало — окончание",
}

Render = Callable[[dict[str, str], Names, Violation], str]


def _precedence(m: dict[str, str], n: Names, _v: Violation) -> str:
    short = int(m["lag"]) - int(m["gap"])
    return f"Связь «{LINK_WORDS[m['kind']]}» {n.task(m['a'])} → {n.task(m['b'])}: не хватает {short} р.д."


def _max_lag(m: dict[str, str], n: Names, _v: Violation) -> str:
    over = int(m["gap"]) - int(m["max"])
    return f"Связь {n.task(m['a'])} → {n.task(m['b'])}: превышен максимальный лаг на {over} р.д."


def resource_load(names: Names, resource_id: str, used: int, free: int) -> str:
    resource = names.resources.get(resource_id)
    return _load(names.resource(resource_id), used, free, shares=in_shares(resource))


def in_shares(resource: Resource | None) -> bool:
    """Whether its units are tenths: of a full-time rate, or of a stand that work takes a part of."""
    return resource is not None and resource.units_in_one == FTE_UNITS


def said_amount(resource: Resource, units: int) -> str:
    """«1 ставка», «0,5 ставки», «2 шт.»."""
    number = f"{units / resource.units_in_one:g}".replace(".", ",")
    if not resource.is_people:
        return f"{number} шт."
    whole, part = divmod(abs(units), resource.units_in_one)
    return f"{number} {'ставки' if part else plural(whole, 'ставка', 'ставки', 'ставок')}"


def _load(name: str, used: int, free: int, *, shares: bool) -> str:
    """Of people in shares of a full-time rate, of a stand in its units."""
    if shares:
        return f"{name}: загрузка {fte_share(used)} при доступных {fte_share(free)}"
    return f"{name}: занято {used} при ёмкости {free}"


def skill_load(names: Names, skill_id: str, used: int, free: int) -> str:
    return (
        f"Компетенция {names.skill(skill_id)}: спрос {fte_share(used)} ставки при доступных {fte_share(free)}"
    )


def _capacity(m: dict[str, str], n: Names, v: Violation) -> str:
    used, free = int(m["used"]), int(m["free"])
    if v.resource_id is not None and v.resource_id in n.resources:
        load = resource_load(n, v.resource_id, used, free)
    else:
        name, shares = n.resource_by_code(m["code"])
        load = _load(name, used, free, shares=shares)
    return f"{load}, перегрузка {m['days']} р.д.{n.period(v)}"


def _pool(m: dict[str, str], n: Names, v: Violation) -> str:
    load = skill_load(n, m["skill"], int(m["used"]), int(m["free"]))
    return f"{load}, перегрузка {m['days']} р.д.{n.period(v)}"


def _advisory(m: dict[str, str], _n: Names, _v: Violation) -> str:
    count = int(m["count"])
    noun = plural(count, "потребность", "потребности", "потребностей")
    planned = "запланирована" if noun == "потребность" else "запланированы"
    return (
        f"{count} {noun} в компетенциях {planned} на общую ёмкость подразделения без поимённого "
        "исполнителя: расставить людей на эти даты без накладок нельзя"
    )


def _deadline(m: dict[str, str], n: Names, _v: Violation) -> str:
    what = "директивного срока" if m["label"] == "deadline" else "срока ОКР"
    return f"{n.task(m['t'])} заканчивается {_day(m['finish'])}, позже {what} {_day(m['bound'])}"


def _moved(m: dict[str, str], n: Names, v: Violation) -> str:
    if v.code == "FROZEN_MOVED":
        return f"{n.task(m['t'])} в замороженном горизонте сдвинута с утверждённой даты"
    return f"Закреплённая работа {n.task(m['t'])} сдвинута с утверждённой даты"


_RULES: dict[str, list[tuple[re.Pattern[str], Render]]] = {
    "READINESS_ORDER": [
        (
            _p(
                "critical element {s:element}: level {n:level} is reached on {d:when}, "
                "before level {n:low} on {d:low_when}"
            ),
            lambda m, n, v: (
                f"КЭ «{m['element']}»: уровень {m['level']} набран {_day(m['when'])}, "
                f"раньше уровня {m['low']} ({_day(m['low_when'])})"
            ),
        )
    ],
    "UNKNOWN_TASK": [
        (
            _p("plan has unknown task {t:t}"),
            lambda m, n, v: f"В плане есть работа {m['t']}, которой нет в программе",
        )
    ],
    "DUPLICATE_TASK": [
        (_p("task {t:t} planned twice"), lambda m, n, v: f"{n.task(m['t'])} стоит в плане дважды")
    ],
    "MISSING_TASK": [(_p("task {t:t} is not planned"), lambda m, n, v: f"{n.task(m['t'])} не запланирована")],
    "DONE_MOVED": [
        (
            _p("completed task {t:t} must keep its actual dates"),
            lambda m, n, v: f"Выполненная работа {n.task(m['t'])} должна остаться на фактических датах",
        )
    ],
    "STARTED_MOVED": [
        (
            _p("started task {t:t} must keep actual_start"),
            lambda m, n, v: f"Начатая работа {n.task(m['t'])} должна сохранить фактическое начало",
        )
    ],
    "FORECAST_BEFORE_STATUS": [
        (
            _p("task {t:t} forecast finish {d:d} is before the status date"),
            lambda m, n, v: f"Прогноз окончания {n.task(m['t'])}, {_day(m['d'])}, раньше даты статуса",
        )
    ],
    "CALENDAR_BROKEN": [
        (
            _p("task {t:t} starts on a non-working day {d:d}"),
            lambda m, n, v: f"{n.task(m['t'])} начинается в нерабочий день {_day(m['d'])}",
        ),
        (
            _p("task {t:t} finishes on a non-working day {d:d}"),
            lambda m, n, v: f"{n.task(m['t'])} заканчивается в нерабочий день {_day(m['d'])}",
        ),
    ],
    "DURATION_MISMATCH": [
        (
            _p("task {t:t} remaining work is {n:got} wd, expected {n:want}"),
            lambda m, n, v: f"Остаток {n.task(m['t'])} — {m['got']} р.д., по данным должно быть {m['want']}",
        ),
        (
            _p("task {t:t} spans {n:got} wd, expected {n:want}"),
            lambda m, n, v: (
                f"{n.task(m['t'])} занимает {m['got']} р.д., по длительности должно быть {m['want']}"
            ),
        ),
    ],
    "MODE_UNKNOWN": [
        (_p("task {t:t} has no mode {s:mode}"), lambda m, n, v: f"У {n.task(m['t'])} нет режима {m['mode']}")
    ],
    "MODE_DEMAND": [
        (
            _p("task {t:t} mode {t:mode} demands {s:want}, plan lists {s:got}"),
            lambda m, n, v: (
                f"Режим {m['mode']} работы {n.task(m['t'])} требует другие ресурсы, чем записаны в плане"
            ),
        )
    ],
    "HORIZON_BROKEN": [
        (
            _p("task {t:t} starts before the status date"),
            lambda m, n, v: f"{n.task(m['t'])} начинается раньше даты статуса",
        ),
        (
            _p("task {t:t} finishes after the program horizon"),
            lambda m, n, v: f"{n.task(m['t'])} заканчивается за горизонтом программы",
        ),
    ],
    "WINDOW_BROKEN": [
        (
            _p("task {t:t} starts before earliest_start {d:d}"),
            lambda m, n, v: f"{n.task(m['t'])} начинается раньше допустимого начала {_day(m['d'])}",
        )
    ],
    "DEADLINE_MISSED": [
        (_p("task {t:t} finishes {d:finish} after its {s:label} {d:bound}"), _deadline),
    ],
    "DUE_MISSED": [
        (
            _p("task {t:t} is {n:late} wd past its due date {d:due}"),
            lambda m, n, v: f"{n.task(m['t'])} позже планового срока {_day(m['due'])} на {m['late']} р.д.",
        ),
        (
            _p("task {t:t} is {n:late} wd past the due date {d:due} of its OKR"),
            lambda m, n, v: (
                f"{n.task(m['t'])} позже планового срока ОКР {_day(m['due'])} на {m['late']} р.д."
            ),
        ),
    ],
    "PINNED_MOVED": [(_p("task {t:t} moved from its fixed date"), _moved)],
    "FROZEN_MOVED": [(_p("task {t:t} moved from its fixed date"), _moved)],
    "SHIFT_LIMIT_EXCEEDED": [
        (
            _p("task {t:t} moved {n:moved} wd (limit {n:limit})"),
            lambda m, n, v: f"{n.task(m['t'])} сдвинута на {m['moved']} р.д. при лимите {m['limit']}",
        )
    ],
    "PRECEDENCE_FS_BROKEN": [(_p("{t:kind} {t:a} -> {t:b}: gap {n:gap} wd < lag {n:lag}"), _precedence)],
    "PRECEDENCE_SS_BROKEN": [(_p("{t:kind} {t:a} -> {t:b}: gap {n:gap} wd < lag {n:lag}"), _precedence)],
    "PRECEDENCE_FF_BROKEN": [(_p("{t:kind} {t:a} -> {t:b}: gap {n:gap} wd < lag {n:lag}"), _precedence)],
    "PRECEDENCE_SF_BROKEN": [(_p("{t:kind} {t:a} -> {t:b}: gap {n:gap} wd < lag {n:lag}"), _precedence)],
    "MAX_LAG_BROKEN": [(_p("{t:kind} {t:a} -> {t:b}: gap {n:gap} wd > max lag {n:max}"), _max_lag)],
    "CHANGEOVER_SHORT": [
        (
            _p("stand {t:r} needs {n:need} wd between {t:a} and {t:b}, gap is {n:gap}"),
            lambda m, n, v: (
                f"Стенд {n.resource(m['r'])}: между {n.task(m['a'])} и {n.task(m['b'])} нужна "
                f"переналадка {m['need']} р.д., а зазор {m['gap']} р.д."
            ),
        )
    ],
    "CHANGEOVER_OVERLAP": [
        (
            _p("changeover on {t:r} after {t:a} overlaps work {t:b}"),
            lambda m, n, v: (
                f"Стенд {n.resource(m['r'])}: переналадка после {n.task(m['a'])} "
                f"накладывается на {n.task(m['b'])}"
            ),
        )
    ],
    "CAPACITY_EXCEEDED": [(_p("{s:code}: {n:used} units used, {n:free} available, {n:days} wd"), _capacity)],
    "SKILL_UNBOUND": [
        (
            _p("task {t:t} skill {t:s} has no named person"),
            lambda m, n, v: f"{n.task(m['t'])}: для компетенции {n.skill(m['s'])} не назначен исполнитель",
        )
    ],
    "SKILL_MISMATCH": [
        (
            _p("task {t:t}: {t:p} cannot cover skill {t:s}"),
            lambda m, n, v: (
                f"{n.task(m['t'])}: {n.resource(m['p'])} не закрывает компетенцию {n.skill(m['s'])}"
            ),
        )
    ],
    "SKILL_BINDING_ADVISORY": [
        (
            _p(
                "{n:count} skill demands are planned on department capacity without a named person "
                "(no clash-free naming exists for these dates)"
            ),
            _advisory,
        )
    ],
    "SKILL_POOL_EXCEEDED": [
        (_p("skill {t:skill}: {n:used} units used, {n:free} available, {n:days} wd"), _pool)
    ],
}

CODES = frozenset(_RULES)


# ---------- why no plan is possible (``Outcome.detail`` of an INFEASIBLE verdict) ----------

# What bounds the days a task can take (``TaskWindow.reasons_lo`` and ``reasons_hi``).
_NO_EARLIER = {
    "status_date": "не раньше даты статуса",
    "earliest_start": "не раньше заданной даты",
    "in_progress": "с даты статуса, потому что работа уже идёт",
    "dep": "после работы {}",
    "shift_limit": "не раньше, чем разрешает предел сдвига",
    "pinned": "в закреплённый день",
    "frozen": "в замороженный день",
    "edit": "по ручной правке",
    "scenario": "по условию варианта",
}
_NO_LATER = {
    "horizon": "не позже конца горизонта планирования",
    "deadline": "не позже жёсткого срока работы",
    "project_deadline": "не позже срока ОКР",
    "in_progress": "когда кончится её остаток",
    "maxlag": "не позже наибольшего лага после работы {}",
    "shift_limit": "не позже, чем разрешает предел сдвига",
    "pinned": "по закреплённому дню начала",
    "frozen": "по замороженному дню начала",
    "edit": "по ручной правке",
    "scenario": "по условию варианта",
}


def _bound(reason: str, words: dict[str, str], names: Names) -> str:
    kind, _, task_id = reason.partition(":")
    return words[kind].format(names.task(task_id))


def _no_room(m: dict[str, str], n: Names) -> str:
    need, room = int(m["need"]), max(0, int(m["hi"]) - int(m["lo"]))
    bounds = f"начало — {_bound(m['by_lo'], _NO_EARLIER, n)}, окончание — {_bound(m['by_hi'], _NO_LATER, n)}"
    if not need:
        return f"{n.task(m['t'])}: даты несовместимы: {bounds}"
    return f"{n.task(m['t'])}: нужно {need}\u00a0р.д., а помещается {room}: {bounds}"


def _no_one(m: dict[str, str], n: Names) -> str:
    asked = f"нужен один человек с компетенцией {n.skill(m['s'])} на {fte_share(int(m['need']))} ставки"
    if m.get("best") is None:
        return f"{asked}, а такой компетенции нет ни у кого"
    return f"{asked}, а у каждого не больше {fte_share(int(m['best']))}"


def started_overload(
    names: Names, key: str, used: int, free: int, first: date, last: date, days: int, task_ids: list[str]
) -> str:
    """Work under way that by itself takes more of a row of capacity (``Compiled.rows``) than there is."""
    kind, _, ref = key.partition(":")
    load = skill_load if kind == "skill" else resource_load
    works = listed([names.task(task_id) for task_id in task_ids])
    who = f"начатая работа {works} идёт" if len(task_ids) == 1 else f"начатые работы {works} идут"
    return (
        f"{load(names, ref, used, free)} ({said_range(first, last)}, {days}\u00a0р.д.): "
        f"{who} с даты статуса без перерыва"
    )


def _work_under_way(m: dict[str, str], n: Names) -> str:
    first, last = date.fromisoformat(m["first"]), date.fromisoformat(m["last"])
    used, free, days = int(m["used"]), int(m["free"]), int(m["days"])
    return started_overload(n, m["key"], used, free, first, last, days, m["tasks"].split(", "))


_NO_ONE = "skill {t:s} needs {n:need} units from one person, no one with it has more than {n:best}"
_NO_SKILL = "skill {t:s} needs {n:need} units from one person, no resource has it"
_WHY: list[tuple[re.Pattern[str], Callable[[dict[str, str], Names], str]]] = [
    (
        _p(
            "{t:t}: window [{n:lo}, {n:hi}) cannot hold {n:need} working days "
            "(start bound: {t:by_lo}, end bound: {t:by_hi})"
        ),
        _no_room,
    ),
    (
        _p(
            "{t:key}: work under way takes {n:used} units, {n:free} available, "
            "{d:first} to {d:last}, {n:days} wd ({s:tasks})"
        ),
        _work_under_way,
    ),
    *(
        (_p(f"{{t:t}}: {text}"), lambda m, n: f"{n.task(m['t'])}: {_no_one(m, n)}")
        for text in (_NO_ONE, _NO_SKILL)
    ),
    *(
        (
            _p(f"{{t:t}}: no mode can be staffed ({text})"),
            lambda m, n: f"{n.task(m['t'])}: ни один режим не укомплектовать людьми: {_no_one(m, n)}",
        )
        for text in (_NO_ONE, _NO_SKILL)
    ),
    (
        _p("{t:t}: no choice of people covers its demands"),
        lambda m, n: f"{n.task(m['t'])}: никакая расстановка людей не закрывает все её потребности",
    ),
]


def reasons(detail: str, program: OKRProgram) -> list[str]:
    """The reasons of the compiler in Russian; what this module does not know is left out."""
    said, names = [], Names(program)
    for text in detail.split("; "):
        for pattern, render in _WHY:
            if match := pattern.match(text):
                said.append(render(match.groupdict(), names))
                break
    return said


def describe(violation: Violation, program: OKRProgram, names: Names | None = None) -> str:
    """The finding in Russian, or its own message when the wording is unknown."""
    names = names or Names(program)
    for pattern, render in _RULES.get(violation.code, []):
        match = pattern.match(violation.message)
        if match:
            try:
                return render(match.groupdict(), names, violation)
            except (KeyError, ValueError):
                break
    return violation.message


def described(violations: list[Violation], program: OKRProgram) -> list[dict[str, object]]:
    """Violations as the screens get them: the stored fields plus ``text`` in Russian."""
    names = Names(program)
    return [dict(v.model_dump(mode="json"), text=describe(v, program, names)) for v in violations]
