"""Russian wording of the independent check's findings for the planner's screens.

The checker writes short English messages and keeps them as they are: they are
part of the plan hash, so a new wording there would turn every saved plan into a
tampered one. The report, the workbench and the edit check show the wording
built here instead, with task names in place of ids and dates as the planner
reads them. A message this module does not recognise is shown unchanged.

The helpers that name tasks, resources, skills and link types are shared with
the conflict analysis of the source plans, so both read the same way.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date

from synaps_programplan.calendar import DayCounter, WorkCalendar
from synaps_programplan.model import FTE_UNITS, OKRProgram, ResourceKind
from synaps_programplan.result import REFUTED_PROOF, Claim, Outcome, Violation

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
                return f"«{resource.name}»", resource.kind is ResourceKind.PERSON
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
        first, last = self._counter.date_of(start), self._counter.date_of(end - 1)
        if first == last:
            return f" ({first:%d.%m.%Y})"
        return f" ({first:%d.%m.%Y}–{last:%d.%m.%Y})"


_UNPROVEN = "что его нет, не доказано"
# The verdict of a program without an accepted plan, by its claim or by the solver's status.
_NO_PLAN = {
    Claim.REJECTED.value: "расчёт дал план с нарушениями, проверка его не приняла",
    Claim.UNSUPPORTED_MODEL.value: "быстрый метод не выбирает режимы исполнения работ: нужен точный расчёт",
    "timeout": f"план не найден за отведённое время; {_UNPROVEN}",
    "infeasible": f"план не найден; {_UNPROVEN}",
}


def verdict(outcome: Outcome, *, published: bool = True) -> str:
    """What the verdict says to the planner. ``Outcome.detail`` is its reason in technical terms.

    ``published`` is False when the outcome claims acceptance and the publish gate refuses the plan.
    """
    if outcome.ok and not published:
        return "план не прошёл проверку перед публикацией и не принят"
    says = _verdict_says(outcome)
    if outcome.ok and outcome.detail == REFUTED_PROOF:
        return f"{says}; один из расчётов ошибся: он «доказал», что такого плана нет, и его вывод не учтён"
    return says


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
        # An upper bound: rounded up, so the figure on the screen never promises more than was proven.
        tenths = -(-round(outcome.gap * 10_000) // 10)
        return (
            "доказано: лучший план может быть лучше этого не больше чем на "
            f"{tenths // 10},{tenths % 10} % по цели расчёта"
        )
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


def _capacity(m: dict[str, str], n: Names, v: Violation) -> str:
    if v.resource_id is not None and v.resource_id in n.resources:
        name = n.resource(v.resource_id)
        person = n.resources[v.resource_id].kind is ResourceKind.PERSON
    else:
        name, person = n.resource_by_code(m["code"])
    used, free = int(m["used"]), int(m["free"])
    load = (
        f"загрузка {fte_share(used)} при доступных {fte_share(free)}"
        if person
        else f"занято {used} при ёмкости {free}"
    )
    return f"{name}: {load}, перегрузка {m['days']} р.д.{n.period(v)}"


def _pool(m: dict[str, str], n: Names, v: Violation) -> str:
    return (
        f"Компетенция {n.skill(m['skill'])}: спрос {fte_share(int(m['used']))} ставки "
        f"при доступных {fte_share(int(m['free']))}, перегрузка {m['days']} р.д.{n.period(v)}"
    )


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
