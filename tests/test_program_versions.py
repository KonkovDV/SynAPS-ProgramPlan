"""Schema migration, canonical input hash, and a diff of two programme versions."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from enum import StrEnum
from typing import Any, get_args

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import BaseModel, ValidationError
from scripts.random_programs import random_program

from synaps_programplan.cli import main
from synaps_programplan.diffing import diff_programs
from synaps_programplan.evidence import fingerprint
from synaps_programplan.io import load_program
from synaps_programplan.model import PROGRAM_SCHEMA, CapacityException, Demand, ExecutionMode, OKRProgram
from tests.conftest import dep, program, stand, task


def _reorder(value, shift: int):
    if isinstance(value, dict):
        keys = list(value)
        if keys:
            cut = shift % len(keys)
            keys = keys[cut:] + keys[:cut]
        return {key: _reorder(item, shift + 1) for key, item in ((key, value[key]) for key in keys)}
    if isinstance(value, list):
        return [_reorder(item, shift + 1) for item in value]
    return value


def test_a_file_without_schema_version_loads_as_the_current_one(tmp_path) -> None:
    original = program([task("a", 2), task("b", 1)], [dep("a", "b")])
    raw = json.loads(original.model_dump_json())
    raw.pop("schema_version", None)
    path = tmp_path / "legacy.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    loaded = load_program(path)
    assert loaded.schema_version == PROGRAM_SCHEMA
    assert fingerprint(loaded) == fingerprint(original)


def test_an_unknown_schema_version_is_refused(tmp_path) -> None:
    original = program([task("a", 1)])
    raw = json.loads(original.model_dump_json())
    raw["schema_version"] = "SynAPS-ProgramPlan.program.v9"
    path = tmp_path / "future.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValidationError, match="unknown program schema_version"):
        load_program(path)
    assert main(["diff", str(path), str(path)]) == 2


def test_diff_names_changed_tasks_links_resources_and_dates(tmp_path, capsys) -> None:
    before = program(
        [task("a", 2, planned_start=date(2027, 1, 11)), task("b", 1)],
        [dep("a", "b")],
        resources=[stand("st")],
    )
    after = before.model_copy(deep=True)
    after.tasks[0].planned_start = date(2027, 2, 2)
    after.dependencies[0].lag_wd = 4
    after.resources[0].capacity_units = 2
    found = diff_programs(before, after)
    assert found["tasks"]["changed"][0]["id"] == "a"
    assert found["dependencies"]["changed"][0]["lag_wd"] == 4
    assert found["resources"]["changed"][0]["id"] == "st"
    assert found["dates"] == [
        {
            "entity": "task",
            "id": "a",
            "field": "planned_start",
            "before": "2027-01-11",
            "after": "2027-02-02",
        }
    ]
    left = tmp_path / "v1.json"
    right = tmp_path / "v2.json"
    left.write_text(before.model_dump_json(), encoding="utf-8")
    right.write_text(after.model_dump_json(), encoding="utf-8")
    assert main(["diff", str(left), str(right)]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["dates"][0]["field"] == "planned_start"


_FILLED: dict[str, list[Any]] = {
    "demands": [Demand(resource_id="st0", units=1)],
    "modes": [ExecutionMode(code="m", duration_wd=1)],
    "skills": ["s0"],
}


def _another(name: str, value: Any, annotation: Any) -> Any:
    """A value of the same type that differs from ``value``."""
    if value is None:
        [kind] = [kind for kind in get_args(annotation) if kind is not type(None)]
        return {date: date(2026, 1, 1), datetime: datetime(2026, 1, 1), int: 1, str: "x"}[kind]
    if isinstance(value, StrEnum):
        return next(member for member in type(value) if member is not value)
    if isinstance(value, bool):
        return not value
    if isinstance(value, str):
        return value + "x"
    if isinstance(value, int | float):
        return value + 1
    if isinstance(value, date):
        return value + timedelta(days=1)
    if isinstance(value, dict):
        return dict(list(value.items())[1:]) if value else {"key": "value"}
    assert isinstance(value, list), type(value)
    return value[1:] if value else _FILLED.get(name, [date(2026, 1, 1)])


def test_a_change_of_any_field_of_the_model_is_listed() -> None:
    full = random_program(720000, changeover=True, modes=True, refs=True, own_calendar=True)
    data = full.model_dump()
    data["products"] = [{"id": "pr", "project_id": "p0", "code": "PR", "name": "изделие"}]
    data["configurations"] = [{"id": "cf", "product_id": "pr", "code": "CF", "name": "исполнение"}]
    data["articles"] = [
        {"id": "ar", "configuration_id": "cf", "code": "AR", "name": "образец", "resource_id": "st0"}
    ]
    data["wbs"] = [{"id": "w", "project_id": "p0", "code": "1", "name": "этап"}]
    data["risk_drivers"] = [{"id": "r", "name": "риск", "probability": 0.5, "task_ids": ["t0"]}]
    data["capacity_exceptions"] = [
        {"resource_id": "st0", "start": date(2026, 12, 1), "end": date(2026, 12, 2)}
    ]
    data["baseline"] = {
        "id": "b",
        "task_dates": {"t0": {"start": date(2026, 10, 5), "finish": date(2026, 10, 6)}},
    }
    full = OKRProgram.model_validate(data)
    assert diff_programs(full, full.model_copy(deep=True))["same"] is True
    fields = 0
    for name, info in OKRProgram.model_fields.items():
        section = getattr(full, name)
        if not isinstance(section, list | BaseModel):
            changed = full.model_copy(update={name: _another(name, section, info.annotation)})
            assert diff_programs(full, changed)["same"] is False, name
            continue
        assert section, f"the example has no {name}"
        row = section[0] if isinstance(section, list) else section
        for field, about in type(row).model_fields.items():
            other = row.model_copy(update={field: _another(field, getattr(row, field), about.annotation)})
            value = [other, *section[1:]] if isinstance(section, list) else other
            found = diff_programs(full, full.model_copy(update={name: value}))
            assert found["same"] is False, (name, field)
            main = found[name] if name in found else found["other"][name]
            assert any(main.values()), (name, field)
            fields += 1
    assert fields > 90


def test_diff_lists_days_off_calendars_and_the_status_date() -> None:
    before = program([task("a", 2)], resources=[stand("st")])
    after = before.model_copy(deep=True)
    after.program.status_date = date(2026, 10, 12)
    after.calendars[0].extra_holidays = [date(2026, 10, 14)]
    after.capacity_exceptions = [
        CapacityException(resource_id="st", start=date(2026, 10, 20), end=date(2026, 10, 21))
    ]
    found = diff_programs(before, after)
    assert [found[name] for name in ("tasks", "resources", "projects")] == [
        {"added": [], "removed": [], "changed": []}
    ] * 3
    assert found["dates"] == [
        {
            "entity": "program",
            "id": "prog",
            "field": "status_date",
            "before": "2026-10-05",
            "after": "2026-10-12",
        }
    ]
    assert found["other"]["calendars"]["changed"][0]["fields"] == {
        "extra_holidays": {"before": [], "after": ["2026-10-14"]}
    }
    [added] = found["other"]["capacity_exceptions"]["added"]
    assert (added["start"], added["end"]) == ("2026-10-20", "2026-10-21")


@given(st.integers(min_value=0, max_value=30))
@settings(max_examples=25, deadline=None)
def test_key_order_does_not_change_the_input_hash(shift: int) -> None:
    original = program(
        [task("a", 2, planned_start=date(2027, 1, 11)), task("b", 1)],
        [dep("a", "b", lag=2)],
        resources=[stand("st")],
    )
    shuffled = _reorder(json.loads(original.model_dump_json()), shift)
    loaded = load_program_from_mapping(shuffled)
    assert fingerprint(loaded) == fingerprint(original)


def load_program_from_mapping(payload: dict):
    from synaps_programplan.model import OKRProgram

    return OKRProgram.model_validate(payload)
