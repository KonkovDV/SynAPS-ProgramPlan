"""Accepted plan as an Excel workbook for people and for BI.

MS Project and Primavera read the plan from MSPDI. Excel is for everyone else:
the planning and economic departments, reports to management, the transfer to
1C through its Excel loading, and Power Query or BI. So every sheet is a flat
table with one header row and no merged cells, laid out as an Excel table, with
dates as dates and numbers as numbers.

Sheets: План (one row per task), Вехи, Готовность КЭ, Загрузка, Компетенции,
Замечания (empty sheets are left out) and Сведения (verdict, hashes, versions).
Text from imported plans goes through ``append_text_safe``, so a task name
cannot turn into a formula.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table, TableStyleInfo

from synaps_programplan.io.excel import append_text_safe
from synaps_programplan.model import Demand, OKRProgram, Resource, ResourceKind, Skill, TaskStatus
from synaps_programplan.readiness import readiness_map
from synaps_programplan.result import PlanResult, Severity, TaskPlan
from synaps_programplan.stages import stage_catalog

DATE_FORMAT = "DD.MM.YYYY"

_STATUS = {
    TaskStatus.PLANNED: "запланирована",
    TaskStatus.IN_PROGRESS: "выполняется",
    TaskStatus.DONE: "выполнена",
}
_KIND = {
    ResourceKind.PERSON: "человек",
    ResourceKind.GROUP: "группа",
    ResourceKind.STAND: "стенд",
    ResourceKind.LAB: "лаборатория",
    ResourceKind.EQUIPMENT: "оборудование",
    ResourceKind.SOFTWARE: "ПО",
}
_CLAIM = {
    "OPTIMAL": "доказан оптимум цели расчёта",
    "FEASIBLE": "допустимый план, найден в лимите времени",
    "HEURISTIC_FEASIBLE": "допустимый план жадного диспетчера",
}
_SEVERITY = {Severity.KPI: "показатель", Severity.WARNING: "предупреждение", Severity.HARD: "жёсткое"}

_PLAN_COLUMNS: list[tuple[str, float]] = [
    ("ОКР", 10),
    ("Наименование ОКР", 28),
    ("Пакет работ", 26),
    ("Этап ОКР", 22),
    ("Код работы", 16),
    ("Работа", 44),
    ("Веха", 6),
    ("Начало", 12),
    ("Окончание", 12),
    ("Длительность, р.д.", 12),
    ("Утв. начало", 12),
    ("Утв. окончание", 12),
    ("Сдвиг, р.д.", 10),
    ("Критическая", 11),
    ("Резерв, р.д.", 10),
    ("Директивный срок", 13),
    ("Плановый срок", 13),
    ("Опоздание, р.д.", 11),
    ("Состояние", 14),
    ("Выполнено, %", 11),
    ("Ресурсы", 36),
    ("Режим", 10),
    ("КЭ", 16),
    ("УГТ", 6),
    ("Причина сдвига", 60),
]


def write_plan_excel(program: OKRProgram, plan: PlanResult, path: Path) -> None:
    """Write an accepted plan. The caller checks it at the publication gate first."""
    if not plan.outcome.ok:
        raise ValueError("only an accepted plan (outcome.ok) can be exported")
    book = Workbook()
    book.remove(book.active)
    _sheet(book, "План", "Plan", _PLAN_COLUMNS, _plan_rows(program, plan))
    kpi = plan.kpi
    rows: list[list[Any]]
    if kpi is not None and kpi.milestones:
        tasks = {task.id: task for task in program.tasks}
        projects = {project.id: project for project in program.projects}
        rows = [
            [
                projects[tasks[m.task_id].project_id].code,
                m.task_id,
                m.name,
                m.date,
                m.target,
                None if m.target is None else ("директивный" if m.hard else "плановый"),
                m.lateness_wd,
            ]
            for m in kpi.milestones
        ]
        columns = [
            ("ОКР", 10),
            ("Код", 16),
            ("Веха или работа со сроком", 50),
            ("Дата по плану", 13),
            ("Срок", 12),
            ("Вид срока", 12),
            ("Опоздание, р.д.", 11),
        ]
        _sheet(book, "Вехи", "Milestones", columns, rows)
    steps = readiness_map(program, plan)
    if steps:
        columns = [
            ("КЭ", 18),
            ("УГТ", 6),
            ("Достигается", 13),
            ("Срок", 12),
            ("Вид срока", 12),
            ("Запас (+) или опоздание (−), р.д.", 16),
            ("Порядок уровней", 16),
            ("Контрольные события", 60),
        ]
        rows = [
            [
                step.element,
                step.level,
                step.reached,
                step.target,
                None if step.target is None else ("директивный" if step.hard else "плановый"),
                step.margin_wd,
                "раньше нижнего уровня" if step.out_of_order else "по порядку",
                "; ".join(step.names),
            ]
            for step in steps
        ]
        _sheet(book, "Готовность КЭ", "Readiness", columns, rows)
    if kpi is not None and kpi.resources:
        resources = {resource.id: resource for resource in program.resources}
        columns = [
            ("Ресурс", 16),
            ("Наименование", 32),
            ("Вид", 14),
            ("Подразделение", 18),
            ("Пик загрузки, %", 12),
            ("Средняя загрузка, %", 12),
            ("Дней перегрузки", 12),
        ]
        rows = [
            [
                resources[r.resource_id].code,
                resources[r.resource_id].name,
                _KIND[resources[r.resource_id].kind],
                resources[r.resource_id].org_unit,
                r.peak_pct,
                r.mean_pct,
                r.overload_days,
            ]
            for r in kpi.resources
            if r.resource_id in resources
        ]
        _sheet(book, "Загрузка", "Load", columns, rows)
    if kpi is not None and kpi.pools:
        skills = {skill.id: skill for skill in program.skills}
        columns = [
            ("Компетенция", 16),
            ("Наименование", 32),
            ("Пик загрузки, %", 12),
            ("Средняя загрузка, %", 12),
            ("Дней без запаса", 12),
        ]
        rows = [
            [
                skills[p.skill_id].code if p.skill_id in skills else p.skill_id,
                skills[p.skill_id].name if p.skill_id in skills else None,
                p.peak_pct,
                p.mean_pct,
                p.limit_days,
            ]
            for p in kpi.pools
        ]
        _sheet(book, "Компетенции", "Pools", columns, rows)
    notes = [v for v in plan.violations if v.severity is not Severity.HARD]
    if notes:
        columns = [("Важность", 14), ("Код", 24), ("Работы", 30), ("Описание", 80)]
        rows = [[_SEVERITY[v.severity], v.code, ", ".join(v.task_ids), v.message] for v in notes]
        _sheet(book, "Замечания", "Notes", columns, rows)
    _about(book, program, plan)
    book.save(path)


def _plan_rows(program: OKRProgram, plan: PlanResult) -> list[list[Any]]:
    tasks = {task.id: task for task in program.tasks}
    projects = {project.id: project for project in program.projects}
    wbs = {node.id: node for node in program.wbs}
    resources = {resource.id: resource for resource in program.resources}
    skills = {skill.id: skill for skill in program.skills}
    stages = {stage.code: stage.name for stage in stage_catalog()}
    reasons = {item.task_id: item.text for item in plan.explanations}
    lateness = {m.task_id: m.lateness_wd for m in (plan.kpi.milestones if plan.kpi else [])}
    project_order = {project.id: index for index, project in enumerate(program.projects)}
    task_order = {task.id: index for index, task in enumerate(program.tasks)}
    rows: list[list[Any]] = []
    for row in sorted(
        plan.tasks,
        key=lambda r: (project_order.get(r.project_id, len(project_order)), task_order.get(r.task_id, 0)),
    ):
        task = tasks[row.task_id]
        project = projects[row.project_id]
        node = wbs.get(task.wbs_id) if task.wbs_id else None
        rows.append(
            [
                project.code,
                project.name,
                node.name if node else None,
                stages.get(task.okr_stage, task.okr_stage) if task.okr_stage else None,
                row.task_id,
                row.name,
                "да" if row.is_milestone else None,
                row.start,
                row.finish,
                row.duration_wd,
                row.reference_start,
                row.reference_finish,
                row.shift_wd,
                "да" if row.critical else "нет",
                row.total_float_wd,
                task.hard_finish,
                task.due_date,
                lateness.get(row.task_id),
                _STATUS[row.status],
                task.progress_percent(),
                _who(row, task.demands_for(row.mode_code), resources, skills),
                row.mode_code,
                task.critical_element,
                task.trl_level,
                reasons.get(row.task_id),
            ]
        )
    return rows


def _who(
    row: TaskPlan, demands: list[Demand], resources: dict[str, Resource], skills: dict[str, Skill]
) -> str | None:
    names: list[str] = []
    for demand in demands:
        if demand.resource_id is not None:
            resource = resources.get(demand.resource_id)
            names.append(resource.name if resource else demand.resource_id)
            continue
        person = row.bound.get(demand.skill_id or "")
        if person is not None:
            resource = resources.get(person)
            names.append(resource.name if resource else person)
        elif demand.skill_id is not None:
            skill = skills.get(demand.skill_id)
            names.append(f"{skill.name if skill else demand.skill_id} (пул)")
    unique = list(dict.fromkeys(names))
    return "; ".join(unique) if unique else None


def _about(book: Workbook, program: OKRProgram, plan: PlanResult) -> None:
    kpi = plan.kpi
    evidence = plan.evidence
    claim = plan.outcome.claim.value
    rows: list[list[Any]] = [
        ["Программа", program.program.name],
        ["Вариант", plan.label or plan.scenario_id],
        ["Дата статуса", program.program.planning_start],
        ["Вердикт", f"{claim}: {_CLAIM.get(claim, claim)}"],
        ["Проверка ядра", "пройдена" if plan.outcome.kernel_verified else "не пройдена"],
        ["Жёстких нарушений по независимой проверке", plan.outcome.domain_hard_violations],
        ["Окончание программы", kpi.program_finish if kpi else None],
        ["Просрочка плановых сроков, р.д.", kpi.tardiness_wd if kpi else None],
        ["Работ и вех со сроком, нарушенным в плане", kpi.late_count if kpi else None],
        ["Сдвинуто работ относительно утверждённого плана", kpi.moved_count if kpi else None],
        ["Пик загрузки пулов компетенций, %", kpi.pool_peak_pct if kpi else None],
        ["plan_hash", evidence.get("plan_hash")],
        ["input_hash", evidence.get("input_hash")],
        ["config_hash", evidence.get("config_hash")],
        ["Версия", f"{evidence.get('name', '')} {evidence.get('version', '')}".strip()],
        ["Коммит ядра SynAPS", evidence.get("synaps_commit")],
        ["Происхождение данных", evidence.get("data_provenance")],
        [
            "Как пользоваться",
            "Даты взяты из принятого плана: он прошёл решатель, проверку ядра и независимую "
            "проверку. Правка дат в этой книге план не меняет: правьте в рабочем месте или "
            "в исходном плане и пересчитайте.",
        ],
    ]
    sheet = book.create_sheet("Сведения")
    append_text_safe(sheet, ["Показатель", "Значение"])
    for values in rows:
        append_text_safe(sheet, values)
    _format(sheet, [("Показатель", 46), ("Значение", 70)])
    sheet.freeze_panes = "A2"


def _sheet(
    book: Workbook,
    title: str,
    table: str,
    columns: Sequence[tuple[str, float]],
    rows: Sequence[list[Any]],
) -> None:
    sheet = book.create_sheet(title)
    append_text_safe(sheet, [name for name, _width in columns])
    for values in rows:
        append_text_safe(sheet, values)
    _format(sheet, columns)
    sheet.freeze_panes = "A2"
    if rows:
        ref = f"A1:{get_column_letter(len(columns))}{len(rows) + 1}"
        item = Table(displayName=table, ref=ref)
        item.tableStyleInfo = TableStyleInfo(name="TableStyleLight9", showRowStripes=True)
        sheet.add_table(item)


def _format(sheet: Any, columns: Sequence[tuple[str, float]]) -> None:
    for index, (_name, width) in enumerate(columns, start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    for row in sheet.iter_rows(min_row=2):
        for cell in row:
            if isinstance(cell.value, date):
                cell.number_format = DATE_FORMAT
