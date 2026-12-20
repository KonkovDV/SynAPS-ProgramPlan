"""Import / export: canonical JSON, MS Project XML (MSPDI)."""

from __future__ import annotations

import hashlib
import math
import os
from pathlib import Path

from synaps_programplan.model import OKRProgram
from synaps_programplan.result import PlanResult
from synaps_programplan.signing import sealed_json


def number(value: object, field: str) -> float:
    """A finite number read from a file; anything else is an input error naming the field.

    ``float`` alone lets ``inf``, ``nan`` and ``1e309`` through, and they break the
    arithmetic further on instead of being reported as a bad value in the file.
    A comma is read as the decimal separator.
    """
    try:
        result = float(str(value).strip().replace(",", "."))
    except ValueError:
        raise ValueError(f"{field}: {value!r} is not a number") from None
    if not math.isfinite(result):
        raise ValueError(f"{field}: {value!r} is not a finite number")
    return result


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_program(path: Path) -> OKRProgram:
    return OKRProgram.model_validate_json(path.read_text(encoding="utf-8"))


def save_program(program: OKRProgram, path: Path) -> None:
    path.write_text(program.model_dump_json(indent=1, exclude_defaults=True), encoding="utf-8")


def load_plan(path: Path) -> PlanResult:
    return PlanResult.model_validate_json(path.read_text(encoding="utf-8"))


def save_plan(plan: PlanResult, path: Path) -> None:
    """Write the plan whole or not at all: a save cut short leaves the previous file."""
    temporary = path.with_name(f".{path.name}.tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        handle.write(sealed_json(plan, indent=1))
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
