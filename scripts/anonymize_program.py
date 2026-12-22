"""Replace every identifier and every text with a code and shift every date by a constant.

The customer runs this on their own machine, and the result must not be
committed. Numbers, link types, statuses and the shape of the program stay, so
the copy loads and plans like the original.

    python scripts/anonymize_program.py program.json --shift-days 364 --out anonymized.json

The mapping is not written unless ``--key-out key.csv`` asks for it. The key is
for the customer's expert, who reads the conflict register and the explanations
of the copy in the real names: it stays inside the customer's perimeter and is
never handed over with the copy. Its rows are ``kind, code, original`` and the
first row gives the shift in days. A value that starts with ``=``, ``+``, ``-``
or ``@`` is written with a leading apostrophe, so a spreadsheet does not run it
as a formula.

- Identifiers of every kind (program, calendars, projects, WBS, tasks,
  resources, skills, products, configurations, test articles, stand states,
  risk drivers, the baseline, mode codes) become codes such as ``T042``, and
  every reference to them follows.
- Text (names, codes, customer, enterprise, stage, deliverable, acceptance
  document, critical element, department, risk owner and group, who approved
  the baseline) becomes codes such as ``C0007``. Equal texts get equal codes,
  so grouping by enterprise, critical element or risk group stays.
- Domain attributes keep numbers and true/false; their keys and texts become
  codes, their dates move.
- Provenance says ``customer_anonymized``, with no source and no file hash.
- Every date and time moves by ``--shift-days``.

Codes keep the order of what they replace, so sorting by identifier, which
breaks ties in the planner, sorts the copy the same way. A shift by whole weeks
keeps weekdays. Holidays of the production calendar (RU_PRODUCTION) stay where
they are, so a copy of such a program may plan a few days differently; a
program on FIVE_DAY or SEVEN_DAY plans the same.

What the copy still gives away. One constant shift does not hide the dates:
work is planned on working days, and on the production calendar usually only
one shift puts every date of the copy on a working day, so whoever holds the
copy and the calendar gets the real dates back. The order of codes is the
alphabetical order of the names they replace. The copy hides names and texts,
not the calendar position of the programme; dates that must stay secret need
a copy with relative dates, which this script does not make.

A field this script does not know stops it, so a new field of the program
model is never copied through unseen.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from collections.abc import Callable
from datetime import date, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from synaps_programplan.model import (
    PROGRAM_SCHEMA,
    Baseline,
    BaselineDates,
    Calendar,
    CalendarBase,
    CapacityException,
    Changeover,
    Demand,
    Dependency,
    DependencySource,
    DependencyType,
    ExceptionReason,
    ExecutionMode,
    FreezePolicy,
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
    StandState,
    Task,
    TaskKind,
    TaskStatus,
    TestArticle,
    WBSKind,
    WBSNode,
)

# What happens to each field: (kind, argument).
_Rule = tuple[str, Any]


def _id(space: str) -> _Rule:
    """An identifier, or a reference to one, in ``space``; replaced by its code."""
    return ("id", space)


def _ids(space: str) -> _Rule:
    return ("ids", space)


def _enum(kind: type[StrEnum]) -> _Rule:
    return ("enum", kind)


def _one(model: type[BaseModel]) -> _Rule:
    return ("one", model)


def _many(model: type[BaseModel]) -> _Rule:
    return ("many", model)


_TEXT: _Rule = ("text", None)
_DATE: _Rule = ("date", None)
_DATES: _Rule = ("dates", None)
_MOMENT: _Rule = ("moment", None)
_NUMBER: _Rule = ("number", None)
_FLAG: _Rule = ("flag", None)
_ATTRIBUTES: _Rule = ("attributes", None)
_DROP: _Rule = ("drop", None)

# Every field of the program model. ``_check_rules`` stops the run when the
# model has a field that is missing here.
_FIELDS: dict[type[BaseModel], dict[str, _Rule]] = {
    OKRProgram: {
        "schema_version": ("version", None),
        "program": _one(Program),
        "calendars": _many(Calendar),
        "projects": _many(Project),
        "wbs": _many(WBSNode),
        "tasks": _many(Task),
        "dependencies": _many(Dependency),
        "resources": _many(Resource),
        "skills": _many(Skill),
        "products": _many(Product),
        "configurations": _many(ProductConfiguration),
        "articles": _many(TestArticle),
        "stand_states": _many(StandState),
        "changeovers": _many(Changeover),
        "capacity_exceptions": _many(CapacityException),
        "baseline": _one(Baseline),
        "freeze": _one(FreezePolicy),
        "risk_drivers": _many(RiskDriver),
        "provenance": _one(Provenance),
    },
    Program: {
        "id": _id("program"),
        "name": _TEXT,
        "calendar_id": _id("calendar"),
        "horizon_start": _DATE,
        "horizon_end": _DATE,
        "status_date": _DATE,
        "control_dates": _DATES,
    },
    Calendar: {
        "id": _id("calendar"),
        "base": _enum(CalendarBase),
        "extra_holidays": _DATES,
        "extra_workdays": _DATES,
    },
    Project: {
        "id": _id("project"),
        "code": _TEXT,
        "name": _TEXT,
        "priority": _NUMBER,
        "customer": _TEXT,
        "enterprise": _TEXT,
        "due_date": _DATE,
        "deadline": _DATE,
        "domain_attributes": _ATTRIBUTES,
    },
    WBSNode: {
        "id": _id("wbs"),
        "project_id": _id("project"),
        "parent_id": _id("wbs"),
        "code": _TEXT,
        "name": _TEXT,
        "kind": _enum(WBSKind),
    },
    Task: {
        "id": _id("task"),
        "project_id": _id("project"),
        "wbs_id": _id("wbs"),
        "name": _TEXT,
        "duration_wd": _NUMBER,
        "kind": _enum(TaskKind),
        "demands": _many(Demand),
        "modes": _many(ExecutionMode),
        "stand_state_id": _id("stand_state"),
        "earliest_start": _DATE,
        "latest_finish": _DATE,
        "due_date": _DATE,
        "deadline": _DATE,
        "shift_limit_wd": _NUMBER,
        "pinned": _FLAG,
        "status": _enum(TaskStatus),
        "remaining_wd": _NUMBER,
        "percent_complete": _NUMBER,
        "actual_start": _DATE,
        "actual_finish": _DATE,
        "planned_start": _DATE,
        "planned_finish": _DATE,
        "baseline_start": _DATE,
        "baseline_finish": _DATE,
        "starts_at": _MOMENT,
        "ends_at": _MOMENT,
        "okr_stage": _TEXT,
        "product_id": _id("product"),
        "configuration_id": _id("configuration"),
        "test_article_id": _id("article"),
        "deliverable": _TEXT,
        "acceptance_doc": _TEXT,
        "critical_element": _TEXT,
        "trl_level": _NUMBER,
        "domain_attributes": _ATTRIBUTES,
    },
    Demand: {"resource_id": _id("resource"), "skill_id": _id("skill"), "units": _NUMBER},
    ExecutionMode: {"code": _id("mode"), "duration_wd": _NUMBER, "demands": _many(Demand)},
    Dependency: {
        "src_task_id": _id("task"),
        "dst_task_id": _id("task"),
        "type": _enum(DependencyType),
        "lag_wd": _NUMBER,
        "max_lag_wd": _NUMBER,
        "hard": _FLAG,
        "source": _enum(DependencySource),
    },
    Resource: {
        "id": _id("resource"),
        "kind": _enum(ResourceKind),
        "code": _TEXT,
        "name": _TEXT,
        "capacity_units": _NUMBER,
        "units_per_piece": _NUMBER,
        "calendar_id": _id("calendar"),
        "skills": _ids("skill"),
        "org_unit": _TEXT,
    },
    Skill: {"id": _id("skill"), "code": _TEXT, "name": _TEXT},
    Product: {"id": _id("product"), "project_id": _id("project"), "code": _TEXT, "name": _TEXT},
    ProductConfiguration: {
        "id": _id("configuration"),
        "product_id": _id("product"),
        "code": _TEXT,
        "name": _TEXT,
    },
    TestArticle: {
        "id": _id("article"),
        "configuration_id": _id("configuration"),
        "code": _TEXT,
        "name": _TEXT,
        "resource_id": _id("resource"),
    },
    StandState: {
        "id": _id("stand_state"),
        "resource_id": _id("resource"),
        "code": _TEXT,
        "configuration_id": _id("configuration"),
    },
    Changeover: {
        "resource_id": _id("resource"),
        "from_state_id": _id("stand_state"),
        "to_state_id": _id("stand_state"),
        "duration_wd": _NUMBER,
    },
    CapacityException: {
        "resource_id": _id("resource"),
        "start": _DATE,
        "end": _DATE,
        "units_available": _NUMBER,
        "reason": _enum(ExceptionReason),
    },
    Baseline: {
        "id": _id("baseline"),
        "approved_at": _MOMENT,
        "approved_by": _TEXT,
        "task_dates": ("task_dates", None),
    },
    BaselineDates: {"start": _DATE, "finish": _DATE},
    FreezePolicy: {"freeze_until": _DATE, "freeze_pinned": _FLAG},
    RiskDriver: {
        "id": _id("risk_driver"),
        "name": _TEXT,
        "probability": _NUMBER,
        "low": _NUMBER,
        "mode": _NUMBER,
        "high": _NUMBER,
        "task_ids": _ids("task"),
        "owner": _TEXT,
        "group": _TEXT,
    },
    # Replaced as a whole (``anonymize``); its kind is still checked.
    Provenance: {
        "kind": _enum(ProvenanceKind),
        "source": _DROP,
        "source_file_hash": _DROP,
        "imported_at": _MOMENT,
    },
}

_PREFIX = {
    "program": "PRG",
    "calendar": "CAL",
    "project": "P",
    "wbs": "W",
    "task": "T",
    "mode": "M",
    "resource": "R",
    "skill": "S",
    "product": "PRD",
    "configuration": "CFG",
    "article": "ART",
    "stand_state": "SS",
    "risk_driver": "RD",
    "baseline": "BL",
}
_TEXT_PREFIX = "C"
# What the model reads as true or false besides JSON true and false, 0 and 1.
_FLAG_WORDS = frozenset({"0", "1", "f", "t", "n", "y", "no", "on", "off", "yes", "true", "false"})

_Visit = Callable[[_Rule, Any, str], Any]


class _Codes:
    """Codes that sort as the values they replace: ``T07`` before ``T12``."""

    def __init__(self, prefix: str) -> None:
        self.prefix = prefix
        self.seen: set[str] = set()
        self.codes: dict[str, str] = {}

    def assign(self) -> None:
        ordered = sorted(self.seen)
        width = len(str(len(ordered)))
        self.codes = {value: f"{self.prefix}{index:0{width}d}" for index, value in enumerate(ordered, 1)}


class _Anonymizer:
    """Two passes over the program: the first collects, the second replaces."""

    def __init__(self, shift_days: int) -> None:
        self.shift = timedelta(days=shift_days)
        self.spaces = {space: _Codes(prefix) for space, prefix in _PREFIX.items()}
        self.texts = _Codes(_TEXT_PREFIX)

    def collect(self, rule: _Rule, value: Any, path: str) -> Any:
        kind, space = rule
        if value is None:
            return value
        if kind == "id":
            self.spaces[space].seen.add(_string(value, path))
            return value
        text = kind == "text" or (kind == "loose" and _moved(value, self.shift) is None)
        if text and _string(value, path):
            self.texts.seen.add(value)
        return value

    def replace(self, rule: _Rule, value: Any, path: str) -> Any:
        kind, argument = rule
        if kind == "id":
            return None if value is None else self.spaces[argument].codes[value]
        if kind == "text":
            return value if not value else self.texts.codes[value]
        if kind == "loose":
            moved = _moved(value, self.shift)
            return moved if moved is not None else self.texts.codes[value]
        if kind in ("date", "moment"):
            return None if value is None else _shifted(value, self.shift, kind, path)
        if kind == "dates":
            return [_shifted(day, self.shift, "date", f"{path}[{index}]") for index, day in enumerate(value)]
        if kind == "number":
            return _number(value, path)
        if kind == "flag":
            return _flag(value, path)
        if kind == "enum":
            if value not in {member.value for member in argument}:
                raise ValueError(f"{path}: expected one of {', '.join(member.value for member in argument)}")
            return value
        if kind == "version":
            if value != PROGRAM_SCHEMA:
                raise ValueError(f"{path}: expected {PROGRAM_SCHEMA}")
            return value
        if kind == "drop":
            return None
        raise AssertionError(kind)


def anonymize(payload: dict[str, Any], shift_days: int) -> dict[str, Any]:
    """Return a new document. ``shift_days`` must not be zero.

    A program that loads must still load after the change; otherwise this
    raises ``ValueError`` (a shift that moves the horizon past the calendar,
    for one). A document that does not load is changed all the same: its
    problems stay, and no text of it is left.
    """
    return anonymize_with_key(payload, shift_days)[0]


def anonymize_with_key(payload: dict[str, Any], shift_days: int) -> tuple[dict[str, Any], list[list[str]]]:
    """The anonymized document and its key: ``[kind, code, original]`` rows.

    The first row is ``["shift_days", "", N]``; then identifiers by kind and
    texts (kind ``text``), each in code order.
    """
    if shift_days == 0:
        raise ValueError("shift-days must not be 0")
    if not isinstance(payload, dict):
        raise ValueError("program JSON must be an object")
    _check_rules()
    worker = _Anonymizer(shift_days)
    _walk(OKRProgram, payload, "", worker.collect)
    for codes in (*worker.spaces.values(), worker.texts):
        codes.assign()
    result = _walk(OKRProgram, payload, "", worker.replace)
    imported = (result.get("provenance") or {}).get("imported_at")
    result["provenance"] = {
        "kind": ProvenanceKind.CUSTOMER_ANONYMIZED.value,
        "source": "",
        "source_file_hash": None,
        "imported_at": imported,
    }
    if loads(payload):
        try:
            OKRProgram.model_validate(result)
        except ValidationError as exc:
            message = f"the anonymized program does not load; try another --shift-days:\n{exc}"
            raise ValueError(message) from exc
    key = [["shift_days", "", str(shift_days)]]
    for kind, codes in (*worker.spaces.items(), ("text", worker.texts)):
        ordered = sorted(codes.codes.items(), key=lambda item: item[1])
        key.extend([kind, code, value] for value, code in ordered)
    return result, key


def write_key(rows: list[list[str]], path: Path) -> None:
    """Write the key as CSV that opens in a spreadsheet as text, not formulas.

    The key undoes the anonymization, so only its owner may read it (0600).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    if hasattr(os, "fchmod"):
        os.fchmod(descriptor, 0o600)  # a key file that was there already keeps no wider rights
    with open(descriptor, "w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["kind", "code", "original"])
        writer.writerows([kind, code, _inert(value)] for kind, code, value in rows)


def _inert(value: str) -> str:
    return f"'{value}" if value[:1] in ("=", "+", "-", "@") else value


def loads(payload: dict[str, Any]) -> bool:
    """True when ``payload`` is a program this build reads."""
    try:
        OKRProgram.model_validate(payload)
    except ValidationError:
        return False
    return True


def _check_rules() -> None:
    for model, rules in _FIELDS.items():
        unknown = sorted(set(model.model_fields) - set(rules))
        if unknown:
            names = ", ".join(f"{model.__name__}.{name}" for name in unknown)
            raise RuntimeError(f"anonymize_program.py does not know {names}; add a rule before using it")


def _walk(model: type[BaseModel], node: Any, path: str, visit: _Visit) -> dict[str, Any]:
    if not isinstance(node, dict):
        raise ValueError(f"{path or 'program'}: expected an object")
    rules = _FIELDS[model]
    out: dict[str, Any] = {}
    for key, value in node.items():
        where = f"{path}.{key}" if path else str(key)
        rule = rules.get(key)
        if rule is None:
            raise ValueError(f"{where}: the program model has no such field; remove it first")
        out[key] = _apply(rule, value, where, visit)
    return out


def _apply(rule: _Rule, value: Any, path: str, visit: _Visit) -> Any:
    kind, argument = rule
    if kind == "one":
        return None if value is None else _walk(argument, value, path, visit)
    if kind in ("many", "ids", "dates"):
        if not isinstance(value, list):
            raise ValueError(f"{path}: expected a list")
        if kind == "many":
            return [_walk(argument, item, f"{path}[{index}]", visit) for index, item in enumerate(value)]
        if kind == "ids":
            return [visit(_id(argument), item, f"{path}[{index}]") for index, item in enumerate(value)]
        return visit(rule, value, path)
    if kind == "task_dates":
        if not isinstance(value, dict):
            raise ValueError(f"{path}: expected an object")
        dates: dict[Any, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            where = f"{path}[{index}]"
            dates[visit(_id("task"), key, f"{where} key")] = _walk(BaselineDates, item, where, visit)
        return dates
    if kind == "attributes":
        if not isinstance(value, dict):
            raise ValueError(f"{path}: expected an object")
        return _attributes(value, path, visit)
    return visit(rule, value, path)


def _attributes(node: Any, path: str, visit: _Visit) -> Any:
    """Free attributes: keys and text become codes, dates move, numbers stay."""
    if isinstance(node, dict):
        out: dict[Any, Any] = {}
        for index, (key, item) in enumerate(node.items()):
            where = f"{path}[{index}]"
            out[visit(_TEXT, _string(key, f"{where} key"), f"{where} key")] = _attributes(item, where, visit)
        return out
    if isinstance(node, list):
        return [_attributes(item, f"{path}[{index}]", visit) for index, item in enumerate(node)]
    if isinstance(node, str):
        return visit(("loose", None), node, path)
    if node is None or isinstance(node, (bool, int, float)):
        return node
    raise ValueError(f"{path}: unexpected value")


def _string(value: Any, path: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{path}: expected a string")
    return value


def _flag(value: Any, path: str) -> Any:
    if isinstance(value, bool) or (isinstance(value, int) and value in (0, 1)):
        return value
    if isinstance(value, str) and value.lower() in _FLAG_WORDS:
        return value
    raise ValueError(f"{path}: expected true or false")


def _number(value: Any, path: str) -> Any:
    if value is None or isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        try:
            float(value)
        except ValueError:
            pass
        else:
            return value
    raise ValueError(f"{path}: expected a number")


def _shifted(value: Any, shift: timedelta, kind: str, path: str) -> str:
    moved = _moved(value, shift) if isinstance(value, str) else None
    if moved is None or (kind == "date" and "T" in moved):
        expected = "an ISO date (YYYY-MM-DD)" if kind == "date" else "an ISO date and time"
        raise ValueError(f"{path}: expected {expected}")
    return moved


def _moved(text: str, shift: timedelta) -> str | None:
    """``text`` as an ISO date or date and time, moved by ``shift``; None when it is neither."""
    if len(text) == 10:
        try:
            return (date.fromisoformat(text) + shift).isoformat()
        except ValueError:
            return None
    if len(text) < 16 or text[10] not in "T ":
        return None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (moment + shift).isoformat()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("program", type=Path)
    parser.add_argument("--shift-days", type=int, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--key-out",
        type=Path,
        help="CSV with codes and the real values; it stays with the customer and is never handed over",
    )
    args = parser.parse_args(argv)
    if args.key_out is not None and args.key_out.resolve() in (args.out.resolve(), args.program.resolve()):
        raise SystemExit("--key-out must be a separate file")
    payload = json.loads(args.program.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise SystemExit("program JSON must be an object")
    try:
        result, key = anonymize_with_key(payload, args.shift_days)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    if not loads(payload):
        print(
            "the program does not load in this build; the anonymized copy keeps the same problems",
            file=sys.stderr,
        )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    if args.key_out is not None:
        write_key(key, args.key_out)
        note = f"key written to {args.key_out}: keep it inside the perimeter, apart from the copy"
        print(note, file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
