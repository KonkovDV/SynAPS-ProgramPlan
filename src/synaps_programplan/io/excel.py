"""Excel workbook for one consolidated program (plan section T1.3).

Sheets: Program, Projects, WBS, Tasks, Demands, Dependencies, Resources, Skills,
Exceptions, Risks, Products, Configurations, Articles (the last four are optional).
The columns ``critical_element`` and ``trl_level`` of Tasks are optional too:
older workbooks without them are read as before.
Dates are ISO ``YYYY-MM-DD``. Several skills in one cell are
separated by ``;``. An empty id cell or a row whose first cell starts with
``#`` is skipped, so the template can carry a comment row.
"""

from __future__ import annotations

import zipfile
import zlib
from datetime import date, datetime
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from synaps_programplan.io import number, xml_text
from synaps_programplan.model import (
    Calendar,
    CalendarBase,
    CapacityException,
    Demand,
    Dependency,
    DependencySource,
    DependencyType,
    ExceptionReason,
    OKRProgram,
    Product,
    ProductConfiguration,
    Program,
    Project,
    Provenance,
    ProvenanceKind,
    Resource,
    ResourceKind,
    RiskDriver,
    Skill,
    Task,
    TaskKind,
    TaskStatus,
    TestArticle,
    WBSKind,
    WBSNode,
)

MAX_XLSX_FILES = 64
MAX_XLSX_UNCOMPRESSED = 32 * 1024 * 1024
MAX_XLSX_RATIO = 100
# Rows with a key read from one sheet: more than the largest table the model takes (400 000 links).
MAX_SHEET_ROWS = 500_000
# The last row Excel has. openpyxl fills the gap up to the row number a file writes, whatever it is.
LAST_ROW = 1_048_576
# Columns read from one sheet: the widest sheet has 25, the rest of a row is never looked at.
MAX_SHEET_COLUMNS = 64


def _refuse_expanding_workbook(path: Path) -> None:
    """Stop a zip bomb before openpyxl unpacks it."""
    try:
        archive = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, NotImplementedError) as exc:  # not a zip, or a zip version Python cannot read
        raise ValueError(f"{path.name} is not an Excel workbook") from exc
    with archive:
        parts = archive.infolist()
        if len(parts) > MAX_XLSX_FILES:
            raise ValueError(f"{path.name} contains too many parts to be read")
        expanded = sum(part.file_size for part in parts)
        packed = sum(part.compress_size for part in parts) or 1
        if expanded > MAX_XLSX_UNCOMPRESSED or expanded / packed > MAX_XLSX_RATIO:
            raise ValueError(f"{path.name} expands too far to be read")


_SHEETS: dict[str, list[str]] = {
    "Program": ["id", "name", "horizon_start", "horizon_end", "status_date"],
    "Projects": ["id", "code", "name", "priority", "due_date", "deadline", "enterprise"],
    "WBS": ["id", "project_id", "parent_id", "code", "name", "kind"],
    "Tasks": [
        "id",
        "project_id",
        "wbs_id",
        "name",
        "duration_wd",
        "kind",
        "status",
        "earliest_start",
        "latest_finish",
        "due_date",
        "deadline",
        "shift_limit_wd",
        "pinned",
        "remaining_wd",
        "percent_complete",
        "actual_start",
        "actual_finish",
        "planned_start",
        "planned_finish",
        "okr_stage",
        "product_id",
        "configuration_id",
        "test_article_id",
        "critical_element",
        "trl_level",
    ],
    "Products": ["id", "project_id", "code", "name"],
    "Configurations": ["id", "product_id", "code", "name"],
    "Articles": ["id", "configuration_id", "code", "name", "resource_id"],
    "Demands": ["task_id", "resource_id", "skill_id", "units"],
    "Dependencies": ["src_task_id", "dst_task_id", "type", "lag_wd", "max_lag_wd", "hard", "source"],
    "Resources": ["id", "kind", "code", "name", "capacity_units", "units_per_piece", "skills", "org_unit"],
    "Skills": ["id", "code", "name"],
    "Exceptions": ["resource_id", "start", "end", "units_available", "reason"],
    "Risks": ["id", "name", "probability", "low", "mode", "high", "task_ids", "owner", "group"],
}


TEMPLATE_SHEETS: tuple[str, ...] = tuple(_SHEETS)


def write_template(path: Path) -> None:
    """Header row plus one commented example, so a planner sees every column."""
    book = Workbook()
    first = True
    for title, headers in _SHEETS.items():
        sheet = book.active if first else book.create_sheet(title)
        first = False
        sheet.title = title
        sheet.append(headers)
        sheet.append([f"# {headers[0]}"] + [None] * (len(headers) - 1))
        sheet.freeze_panes = "A2"
    book.save(path)


def write_excel(program: OKRProgram, path: Path) -> None:
    book = Workbook()
    book.remove(book.active)
    rows = _rows(program)
    for title, headers in _SHEETS.items():
        sheet = book.create_sheet(title)
        sheet.append(headers)
        for row in rows[title]:
            append_text_safe(sheet, [row.get(header) for header in headers])
        sheet.freeze_panes = "A2"
    book.save(path)


# A cell that starts with one of these is read by Excel as a formula when it is
# typed or edited; "\t" and "\r" hide such a start from the eye.
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def append_text_safe(sheet: Any, values: list[Any]) -> None:
    """Append a row whose text stays text.

    Names and codes come from imported plans. openpyxl stores a string that
    starts with ``=`` as a formula, and Excel treats ``+``, ``-`` and ``@`` the
    same way once the cell is edited. Such a cell is written as a string with a
    quote prefix, so ``=HYPERLINK(...)`` in a task name stays a name. A control
    character a cell cannot hold becomes U+FFFD (``xml_text``).
    """
    sheet.append([xml_text(value) if isinstance(value, str) else value for value in values])
    for cell in sheet[sheet.max_row]:
        if isinstance(cell.value, str) and cell.value.startswith(_FORMULA_START):
            cell.data_type = "s"
            cell.quotePrefix = True


def read_excel(path: Path, *, provenance: Provenance | None = None) -> OKRProgram:
    _refuse_expanding_workbook(path)
    try:
        book = load_workbook(path, data_only=True, read_only=True)
        try:
            tables = {name: _table(book, name) for name in _SHEETS}
        finally:
            book.close()
    # A damaged part, an unsupported compression or zip encryption: zipfile says so
    # with NotImplementedError or RuntimeError rather than BadZipFile.
    except (
        zipfile.BadZipFile,
        zlib.error,
        EOFError,
        NotImplementedError,
        RuntimeError,
        InvalidFileException,
    ) as exc:
        raise ValueError(f"{path.name}: the workbook is damaged ({type(exc).__name__}: {exc})") from exc
    if not tables["Program"]:
        raise ValueError(f"{path.name}: sheet Program has no data row")
    header = tables["Program"][0]
    demands: dict[str, list[Demand]] = {}
    for row in tables["Demands"]:
        demands.setdefault(_text(row, "task_id"), []).append(
            Demand(
                resource_id=_opt(row, "resource_id"),
                skill_id=_opt(row, "skill_id"),
                units=_int(row, "units", default=1),
            )
        )
    tasks = []
    for row in tables["Tasks"]:
        duration = _int(row, "duration_wd")
        kind = TaskKind(_opt(row, "kind") or ("MILESTONE" if duration == 0 else "WORK"))
        tasks.append(
            Task(
                id=_text(row, "id"),
                project_id=_text(row, "project_id"),
                wbs_id=_opt(row, "wbs_id"),
                name=_text(row, "name"),
                duration_wd=duration,
                kind=kind,
                demands=demands.get(_text(row, "id"), []),
                earliest_start=_date(row, "earliest_start"),
                latest_finish=_date(row, "latest_finish"),
                due_date=_date(row, "due_date"),
                deadline=_date(row, "deadline"),
                shift_limit_wd=_optional_int(row, "shift_limit_wd"),
                pinned=_bool(row, "pinned"),
                status=TaskStatus(_opt(row, "status") or "PLANNED"),
                remaining_wd=_optional_int(row, "remaining_wd"),
                percent_complete=_optional_int(row, "percent_complete"),
                actual_start=_date(row, "actual_start"),
                actual_finish=_date(row, "actual_finish"),
                planned_start=_date(row, "planned_start"),
                planned_finish=_date(row, "planned_finish"),
                okr_stage=_opt(row, "okr_stage"),
                product_id=_opt(row, "product_id"),
                configuration_id=_opt(row, "configuration_id"),
                test_article_id=_opt(row, "test_article_id"),
                critical_element=_opt(row, "critical_element"),
                trl_level=_optional_int(row, "trl_level"),
            )
        )
    return OKRProgram(
        program=Program(
            id=_text(header, "id"),
            name=_text(header, "name"),
            calendar_id="ru",
            horizon_start=_date(header, "horizon_start") or date.today(),
            horizon_end=_date(header, "horizon_end") or date.today(),
            status_date=_date(header, "status_date"),
        ),
        calendars=[Calendar(id="ru", base=CalendarBase.RU_PRODUCTION)],
        projects=[
            Project(
                id=_text(row, "id"),
                code=_opt(row, "code") or _text(row, "id"),
                name=_text(row, "name"),
                priority=_int(row, "priority", default=500),
                due_date=_date(row, "due_date"),
                deadline=_date(row, "deadline"),
                enterprise=_opt(row, "enterprise"),
            )
            for row in tables["Projects"]
        ],
        wbs=[
            WBSNode(
                id=_text(row, "id"),
                project_id=_text(row, "project_id"),
                parent_id=_opt(row, "parent_id"),
                code=_opt(row, "code") or _text(row, "id"),
                name=_text(row, "name"),
                kind=WBSKind(_opt(row, "kind") or "PACKAGE"),
            )
            for row in tables["WBS"]
        ],
        tasks=tasks,
        dependencies=[
            Dependency(
                src_task_id=_text(row, "src_task_id"),
                dst_task_id=_text(row, "dst_task_id"),
                type=DependencyType(_opt(row, "type") or "FS"),
                lag_wd=_int(row, "lag_wd", default=0),
                max_lag_wd=_optional_int(row, "max_lag_wd"),
                hard=_bool(row, "hard", default=True),
                source=DependencySource(_opt(row, "source") or "IMPORTED"),
            )
            for row in tables["Dependencies"]
        ],
        resources=[
            Resource(
                id=_text(row, "id"),
                kind=ResourceKind(_text(row, "kind")),
                code=_opt(row, "code") or _text(row, "id"),
                name=_text(row, "name"),
                capacity_units=_int(row, "capacity_units", default=1),
                units_per_piece=_optional_int(row, "units_per_piece"),
                skills=[part for part in (_opt(row, "skills") or "").split(";") if part],
                org_unit=_opt(row, "org_unit"),
            )
            for row in tables["Resources"]
        ],
        skills=[
            Skill(id=_text(row, "id"), code=_opt(row, "code") or _text(row, "id"), name=_text(row, "name"))
            for row in tables["Skills"]
        ],
        capacity_exceptions=[
            CapacityException(
                resource_id=_text(row, "resource_id"),
                start=_date(row, "start") or date.today(),
                end=_date(row, "end") or date.today(),
                units_available=_int(row, "units_available", default=0),
                reason=ExceptionReason(_opt(row, "reason") or "OTHER"),
            )
            for row in tables["Exceptions"]
        ],
        risk_drivers=[
            RiskDriver(
                id=_text(row, "id"),
                name=_text(row, "name"),
                probability=_float(row, "probability"),
                low=_float(row, "low", default=1.0),
                mode=_float(row, "mode", default=1.2),
                high=_float(row, "high", default=1.5),
                task_ids=[part.strip() for part in _text(row, "task_ids").split(";") if part.strip()],
                owner=_opt(row, "owner") or "",
                group=_opt(row, "group"),
            )
            for row in tables["Risks"]
        ],
        products=[
            Product(
                id=_text(row, "id"),
                project_id=_text(row, "project_id"),
                code=_opt(row, "code") or _text(row, "id"),
                name=_text(row, "name"),
            )
            for row in tables["Products"]
        ],
        configurations=[
            ProductConfiguration(
                id=_text(row, "id"),
                product_id=_text(row, "product_id"),
                code=_opt(row, "code") or _text(row, "id"),
                name=_text(row, "name"),
            )
            for row in tables["Configurations"]
        ],
        articles=[
            TestArticle(
                id=_text(row, "id"),
                configuration_id=_text(row, "configuration_id"),
                code=_opt(row, "code") or _text(row, "id"),
                name=_text(row, "name"),
                resource_id=_text(row, "resource_id"),
            )
            for row in tables["Articles"]
        ],
        provenance=provenance or Provenance(kind=ProvenanceKind.EXPERIMENT, source=path.name),
    )


def _rows(program: OKRProgram) -> dict[str, list[dict[str, Any]]]:
    return {
        "Program": [
            {
                "id": program.program.id,
                "name": program.program.name,
                "horizon_start": program.program.horizon_start,
                "horizon_end": program.program.horizon_end,
                "status_date": program.program.status_date,
            }
        ],
        "Projects": [
            {
                "id": p.id,
                "code": p.code,
                "name": p.name,
                "priority": p.priority,
                "due_date": p.due_date,
                "deadline": p.deadline,
                "enterprise": p.enterprise,
            }
            for p in program.projects
        ],
        "WBS": [
            {
                "id": n.id,
                "project_id": n.project_id,
                "parent_id": n.parent_id,
                "code": n.code,
                "name": n.name,
                "kind": n.kind.value,
            }
            for n in program.wbs
        ],
        "Tasks": [
            {
                "id": t.id,
                "project_id": t.project_id,
                "wbs_id": t.wbs_id,
                "name": t.name,
                "duration_wd": t.duration_wd,
                "kind": t.kind.value,
                "status": t.status.value,
                "earliest_start": t.earliest_start,
                "latest_finish": t.latest_finish,
                "due_date": t.due_date,
                "deadline": t.deadline,
                "shift_limit_wd": t.shift_limit_wd,
                "pinned": t.pinned,
                "remaining_wd": t.remaining_wd,
                "percent_complete": t.percent_complete,
                "actual_start": t.actual_start,
                "actual_finish": t.actual_finish,
                "planned_start": t.planned_start,
                "planned_finish": t.planned_finish,
                "okr_stage": t.okr_stage,
                "product_id": t.product_id,
                "configuration_id": t.configuration_id,
                "test_article_id": t.test_article_id,
                "critical_element": t.critical_element,
                "trl_level": t.trl_level,
            }
            for t in program.tasks
        ],
        "Demands": [
            {"task_id": t.id, "resource_id": d.resource_id, "skill_id": d.skill_id, "units": d.units}
            for t in program.tasks
            for d in t.demands
        ],
        "Dependencies": [
            {
                "src_task_id": e.src_task_id,
                "dst_task_id": e.dst_task_id,
                "type": e.type.value,
                "lag_wd": e.lag_wd,
                "max_lag_wd": e.max_lag_wd,
                "hard": e.hard,
                "source": e.source.value,
            }
            for e in program.dependencies
        ],
        "Resources": [
            {
                "id": r.id,
                "kind": r.kind.value,
                "code": r.code,
                "name": r.name,
                "capacity_units": r.capacity_units,
                "units_per_piece": r.units_per_piece,
                "skills": ";".join(r.skills),
                "org_unit": r.org_unit,
            }
            for r in program.resources
        ],
        "Skills": [{"id": s.id, "code": s.code, "name": s.name} for s in program.skills],
        "Exceptions": [
            {
                "resource_id": e.resource_id,
                "start": e.start,
                "end": e.end,
                "units_available": e.units_available,
                "reason": e.reason.value,
            }
            for e in program.capacity_exceptions
        ],
        "Risks": [
            {
                "id": r.id,
                "name": r.name,
                "probability": r.probability,
                "low": r.low,
                "mode": r.mode,
                "high": r.high,
                "task_ids": ";".join(r.task_ids),
                "owner": r.owner,
                "group": r.group,
            }
            for r in program.risk_drivers
        ],
        "Products": [
            {"id": row.id, "project_id": row.project_id, "code": row.code, "name": row.name}
            for row in program.products
        ],
        "Configurations": [
            {"id": row.id, "product_id": row.product_id, "code": row.code, "name": row.name}
            for row in program.configurations
        ],
        "Articles": [
            {
                "id": row.id,
                "configuration_id": row.configuration_id,
                "code": row.code,
                "name": row.name,
                "resource_id": row.resource_id,
            }
            for row in program.articles
        ],
    }


def _table(book: Any, name: str) -> list[dict[str, Any]]:
    """Rows of one sheet as header -> value, the rows without a key in the first column left out.

    The size a sheet declares (``<dimension>``) is the file's own claim, and
    openpyxl pads every row to it: a 12 KB file can ask for a million rows of
    16 384 columns. The claim is dropped, at most ``MAX_SHEET_COLUMNS`` columns
    are read, and more than ``MAX_SHEET_ROWS`` rows with a key are refused. A row
    without one costs nothing but the look at it: a colour left at the bottom of
    a sheet makes every row above it a row of the file.
    """
    if name not in book.sheetnames:
        return []
    sheet = book[name]
    sheet.reset_dimensions()
    rows = sheet.iter_rows(max_col=MAX_SHEET_COLUMNS, values_only=True)
    try:
        header = [str(cell).strip() if cell is not None else "" for cell in next(rows)]
    except StopIteration:
        return []
    while header and not header[-1]:
        header.pop()
    if not header or not header[0]:
        return []
    out: list[dict[str, Any]] = []
    for row_number, values in enumerate(rows, start=2):
        if row_number > LAST_ROW:
            raise ValueError(f"sheet {name} has a row past {LAST_ROW}, the last one Excel has")
        marker = values[0] if values else None
        if marker is None or str(marker).strip() == "" or str(marker).startswith("#"):
            continue
        if len(out) == MAX_SHEET_ROWS:
            raise ValueError(f"sheet {name} has more than {MAX_SHEET_ROWS} rows")
        out.append(
            {header[i]: values[i] if i < len(values) else None for i in range(len(header)) if header[i]}
        )
    return out


def _raw(row: dict[str, Any], key: str) -> Any:
    value = row.get(key)
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return value


def _text(row: dict[str, Any], key: str) -> str:
    value = _raw(row, key)
    if value is None:
        raise ValueError(f"column {key} is empty")
    return str(value)


def _opt(row: dict[str, Any], key: str) -> str | None:
    value = _raw(row, key)
    return None if value is None else str(value)


def _optional_int(row: dict[str, Any], key: str) -> int | None:
    """A whole number; ``2.7`` days is an error rather than ``2``, and ``inf`` is not a number."""
    value = _raw(row, key)
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"column {key}: {value!r} is not a number")
    if isinstance(value, int):
        return value
    exact = number(value, f"column {key}")
    if not exact.is_integer():
        raise ValueError(f"column {key}: {value!r} is not a whole number")
    return int(exact)


def _int(row: dict[str, Any], key: str, default: int = 0) -> int:
    value = _optional_int(row, key)
    return default if value is None else value


def _float(row: dict[str, Any], key: str, default: float | None = None) -> float:
    value = _raw(row, key)
    if value is None:
        if default is None:
            raise ValueError(f"column {key} is empty")
        return default
    if isinstance(value, bool):
        raise ValueError(f"column {key}: {value!r} is not a number")
    return number(value, f"column {key}")


def _bool(row: dict[str, Any], key: str, default: bool = False) -> bool:
    value = _raw(row, key)
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).lower() in {"1", "true", "yes", "да"}


def _date(row: dict[str, Any], key: str) -> date | None:
    value = _raw(row, key)
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])
