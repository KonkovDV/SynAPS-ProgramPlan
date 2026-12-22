"""The code tables of the documents and of the screens name the codes the program gives, all and only them."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from synaps_programplan.conflicts import ConflictKind
from synaps_programplan.explanations import _EARLIEST, _LATEST
from synaps_programplan.result import CauseKind, Claim

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "src" / "synaps_programplan"
READERS = [*sorted((PACKAGE / "io").glob("*.py")), PACKAGE / "merge.py", PACKAGE / "availability.py"]


def _calls(paths: list[Path], name: str) -> Iterator[tuple[ast.Call, dict[str, ast.expr]]]:
    """Every call of a function or a method of this name with its named arguments."""
    for path in paths:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            called = getattr(node, "func", None)
            if isinstance(node, ast.Call) and name in (
                getattr(called, "attr", ""),
                getattr(called, "id", ""),
            ):
                yield node, {word.arg: word.value for word in node.keywords if word.arg}


def _words(node: ast.expr | None) -> set[str]:
    """The strings an expression can give: both of ``"a" if x else "b"``."""
    found = ast.walk(node) if node is not None else []
    return {item.value for item in found if isinstance(item, ast.Constant) and isinstance(item.value, str)}


def _table(document: str, heading: str) -> dict[str, str]:
    """Codes of the tables under a heading -> the second cell of their rows."""
    text = (ROOT / document).read_text(encoding="utf-8")
    level = heading.split(" ")[0]
    part = text.split(f"\n{heading}\n", 1)[1]
    part = re.split(rf"^#{{1,{len(level)}}} ", part, maxsplit=1, flags=re.MULTILINE)[0]
    rows = {}
    for row in re.finditer(r"^\| ((?:`\w+`(?:, )?)+) \| ([^|]+)", part, re.MULTILINE):
        rows.update(dict.fromkeys(re.findall(r"`(\w+)`", row[1]), row[2]))
    return rows


def _screen(name: str) -> set[str]:
    """Codes of a dictionary of the page."""
    page = (PACKAGE / "report_template.html").read_text(encoding="utf-8")
    line = next(line for line in page.splitlines() if line.startswith(f"const {name}={{"))
    return set(re.findall(r"[{,](\w+):\"", line))


def test_every_loss_of_an_import_is_in_the_table_with_what_is_done() -> None:
    given: dict[str, set[str]] = {}
    for call, named in _calls(READERS, "note"):
        code, action = named.get("code"), named.get("action")
        if len(call.args) == 4:  # the readers of MS Project: code, action, object, text
            code, action = call.args[:2]
        for name in _words(code):
            given.setdefault(name, set()).update(_words(action) or {"info"})
    for name in ("DURATION_ROUNDED", "UNITS_ROUNDED"):  # through ``ImportReport.rounded``
        given.setdefault(name, set()).add("approximated")
    table = _table("docs/data-format.md", "## Коды потерь импорта")
    assert {code: set(re.findall(r"`(\w+)`", action)) for code, action in table.items()} == given


def _causes() -> set[str]:
    """Codes of ``explanations._Cause``; a cause of a window is named after the bound that holds it."""
    codes = {"MODE_SELECTION", "SETUP_TRANSITION"}
    codes |= {f"WINDOW_{reason.upper()}" for reason in {*_EARLIEST, *_LATEST}}
    codes |= {f"{prefix}{code}" for prefix in ("", "CROSS_PROJECT_") for code in ("DEPENDENCY", "SUCCESSOR")}
    for _, named in _calls([PACKAGE / "explanations.py"], "_Cause"):
        codes |= {word for word in _words(named.get("code")) if word.isupper() and not word.endswith("_")}
    return codes


def _checks() -> set[str]:
    codes = {f"PRECEDENCE_{kind}_BROKEN" for kind in ("FS", "SS", "FF", "SF")}
    codes |= {"PINNED_MOVED", "FROZEN_MOVED"}
    for _, named in _calls([PACKAGE / "checker.py", PACKAGE / "planner.py"], "Violation"):
        codes |= {word for word in _words(named.get("code")) if not {word[0], word[-1]} & {"_"}}
    return codes


def _quality() -> set[str]:
    codes = set()
    for call, _ in _calls([PACKAGE / "quality.py"], "QualityIssue"):
        codes |= _words(call.args[0])
    return codes


REFERENCE = "docs/reference-codes.md"
TABLES = {
    "## Вердикт плана (`outcome.claim`)": lambda: {claim.value for claim in Claim},
    "## Нарушения независимой проверки": lambda: _checks() | {"SKILL_BINDING_ADVISORY"},
    "## Конфликты исходных планов": lambda: {kind.value for kind in ConflictKind},
    "## Качество данных": _quality,
    "## Причины переносов (`explanations[].cause_code`)": lambda: (
        _causes() | {kind.value for kind in CauseKind} - {"INFEASIBILITY_CONFLICT", "COUNTERFACTUAL"}
    ),
}


@pytest.mark.parametrize("heading", TABLES)
def test_the_reference_names_every_code(heading: str) -> None:
    assert set(_table(REFERENCE, heading)) == TABLES[heading]()


def test_the_page_words_every_code() -> None:
    assert _screen("KIND_SAYS") == {kind.value for kind in ConflictKind}
    assert _screen("QUALITY_SAYS") == _quality()
    assert _screen("CAUSE_SAYS") == _causes()
