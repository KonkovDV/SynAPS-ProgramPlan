"""Import / export: canonical JSON, MS Project XML (MSPDI)."""

from __future__ import annotations

import hashlib
import math
import os
import secrets
import stat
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


# What XML 1.0 cannot hold: C0 controls other than tab (9), line feed (10) and carriage
# return (13), lone surrogates, U+FFFE and U+FFFF. openpyxl refuses such a cell and an XML
# file with one is malformed, so a name imported with one would stop the Excel and MS Project
# exports. Each becomes U+FFFD.
_NOT_XML = dict.fromkeys(
    [
        *range(0x00, 0x09),
        0x0B,
        0x0C,
        *range(0x0E, 0x20),
        *range(0xD800, 0xE000),
        0xFFFE,
        0xFFFF,
    ],
    "\ufffd",
)


def xml_text(value: str) -> str:
    """``value`` with every character XML cannot hold replaced by U+FFFD."""
    return value.translate(_NOT_XML)


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_program(path: Path) -> OKRProgram:
    return OKRProgram.model_validate_json(path.read_text(encoding="utf-8"))


def save_program(program: OKRProgram, path: Path) -> None:
    path.write_text(program.model_dump_json(indent=1, exclude_defaults=True), encoding="utf-8")


def load_plan(path: Path) -> PlanResult:
    return PlanResult.model_validate_json(path.read_text(encoding="utf-8"))


def save_plan(plan: PlanResult, path: Path) -> None:
    """Write the plan whole or not at all: a save cut short leaves the previous file.

    A plan that is not accepted is written with its verdict and findings and without its
    dates: a script that reads the file and skips ``outcome.ok`` finds nothing to use.
    """
    if not plan.outcome.ok:
        bare: dict[str, object] = {"tasks": [], "kpi": None, "explanations": []}
        plan = plan.model_copy(update={**bare, "evidence": dict(plan.evidence)})
    _write_whole(path, sealed_json(plan, indent=1))


def _write_whole(path: Path, text: str) -> None:
    """Replace the file a path leads to: through a link, and with the rights the file has."""
    target = path.resolve()
    temporary = target.with_name(f".{target.name}.{secrets.token_hex(4)}.tmp")
    handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            if target.exists():  # before the content is there: a closed file never opens up
                os.chmod(temporary, stat.S_IMODE(target.stat().st_mode))
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
