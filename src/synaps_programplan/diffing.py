"""What changed between two versions of one programme.

Every field of the model is compared, whatever section it is in: a change nobody lists reads as
"nothing changed", and a moved holiday or a new changeover moves dates as surely as a duration.
"""

from __future__ import annotations

from collections import Counter
from datetime import date
from typing import Any, get_args

from pydantic import BaseModel

from synaps_programplan.model import OKRProgram, Program, Project, Task

# Sections the answer always has; the others are in ``other``, and only when they differ.
_MAIN = ("tasks", "dependencies", "resources", "projects")


def _dates_of(model: type[BaseModel]) -> frozenset[str]:
    return frozenset(
        name
        for name, info in model.model_fields.items()
        if date in (info.annotation, *get_args(info.annotation))
    )


_DATES = {"task": _dates_of(Task), "project": _dates_of(Project), "program": _dates_of(Program)}


def _dump(model: BaseModel | None) -> dict[str, Any]:
    return {} if model is None else model.model_dump(mode="json")


def _changes(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Field -> its two values; for a field that is a mapping (approved dates) only the keys that differ."""
    changed: dict[str, Any] = {}
    for name in [*before, *(key for key in after if key not in before)]:
        left, right = before.get(name), after.get(name)
        if left == right:
            continue
        nested = isinstance(left or {}, dict) and isinstance(right or {}, dict)
        changed[name] = _changes(left or {}, right or {}) if nested else {"before": left, "after": right}
    return changed


def _id_diff(before: list[Any], after: list[Any]) -> dict[str, list[Any]]:
    left, right = ({item.id: item for item in items} for items in (before, after))
    changed = []
    for ident in sorted(set(left) & set(right)):
        fields = _changes(_dump(left[ident]), _dump(right[ident]))
        if fields:
            changed.append({"id": ident, "fields": fields})
    return {
        "added": sorted(set(right) - set(left)),
        "removed": sorted(set(left) - set(right)),
        "changed": changed,
    }


def _row_diff(before: list[Any], after: list[Any]) -> dict[str, list[Any]]:
    """Rows without an identifier (days off, changeovers): the ones only one version has."""
    left, right = (Counter(item.model_dump_json() for item in items) for items in (before, after))
    rows = {item.model_dump_json(): _dump(item) for item in [*before, *after]}
    return {
        "added": [rows[key] for key in sorted((right - left).elements())],
        "removed": [rows[key] for key in sorted((left - right).elements())],
    }


def _link_label(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "src": raw["src_task_id"],
        "dst": raw["dst_task_id"],
        "type": raw["type"],
        "lag_wd": raw["lag_wd"],
    }


def _link_diff(before: list[Any], after: list[Any]) -> dict[str, list[Any]]:
    def grouped(items: list[Any]) -> dict[tuple[str, str, str], list[dict[str, Any]]]:
        buckets: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        for raw in map(_dump, items):
            buckets.setdefault((raw["src_task_id"], raw["dst_task_id"], raw["type"]), []).append(raw)
        return buckets

    left = grouped(before)
    right = grouped(after)
    added: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    changed: list[dict[str, Any]] = []
    for key in sorted(set(left) | set(right)):
        old = left.get(key, [])
        new = right.get(key, [])
        for raw_before, raw_after in zip(old, new, strict=False):
            fields = _changes(raw_before, raw_after)
            if fields:
                changed.append({**_link_label(raw_after), "fields": fields})
        removed += [_link_label(raw) for raw in old[len(new) :]]
        added += [_link_label(raw) for raw in new[len(old) :]]
    added.sort(key=lambda row: (row["src"], row["dst"], row["type"], row["lag_wd"]))
    removed.sort(key=lambda row: (row["src"], row["dst"], row["type"], row["lag_wd"]))
    return {"added": added, "removed": removed, "changed": changed}


def _section(name: str, before: Any, after: Any) -> dict[str, Any]:
    if name == "dependencies":
        return _link_diff(before, after)
    if isinstance(before, list):
        has_id = all(hasattr(item, "id") for item in [*before, *after])
        return _id_diff(before, after) if has_id else _row_diff(before, after)
    if isinstance(before or after, BaseModel):
        return _changes(_dump(before), _dump(after))
    return _changes({name: before}, {name: after})


def _date_rows(entity: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {"entity": entity, "id": row["id"], "field": field, **pair}
        for row in rows
        for field, pair in row["fields"].items()
        if field in _DATES[entity]
    ]


def diff_programs(before: OKRProgram, after: OKRProgram) -> dict[str, Any]:
    """Everything that differs, in a stable order. ``same`` is true when nothing does."""
    found = {
        name: _section(name, getattr(before, name), getattr(after, name)) for name in OKRProgram.model_fields
    }
    dates = [
        *_date_rows("task", found["tasks"]["changed"]),
        *_date_rows("project", found["projects"]["changed"]),
        *_date_rows("program", [{"id": after.program.id, "fields": found["program"]}]),
    ]
    dates.sort(key=lambda row: (row["entity"], row["id"], row["field"]))
    differ = {name for name, section in found.items() if section and any(section.values())}
    return {
        "same": not differ,
        **{name: found[name] for name in _MAIN},
        "dates": dates,
        "other": {name: found[name] for name in found if name in differ and name not in _MAIN},
    }
