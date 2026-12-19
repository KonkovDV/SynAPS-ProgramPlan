"""The deck cites the evidence record, and the PDF next to it has the same slides."""

from __future__ import annotations

import importlib.util
import json
import re
import zipfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DECK = ROOT / "SynAPS-ProgramPlan_ODK.pptx"
PDF = ROOT / "SynAPS-ProgramPlan_ODK.pdf"
EVIDENCE = json.loads((ROOT / "evidence.json").read_text(encoding="utf-8"))
DEMO = EVIDENCE["demo"]


def _lint():
    spec = importlib.util.spec_from_file_location("lint_claims", ROOT / "scripts" / "lint_claims.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


TEXT = _lint().text_of(DECK)
LINES = TEXT.split("\n")


def _ru(iso: str) -> str:
    return date.fromisoformat(iso).strftime("%d.%m.%Y")


def _has_row(cells: list[str]) -> bool:
    return any(LINES[i : i + len(cells)] == cells for i in range(len(LINES) - len(cells) + 1))


def test_the_variant_table_is_the_demo_record() -> None:
    for plan_id, row in DEMO["plans"].items():
        cells = [
            _ru(row["finish"]),
            str(row["tardiness_wd"]),
            str(row["moved_tasks"]),
            f"{row['pool_peak_pct']:g} %",
            str(row["pool_limit_days"]),
        ]
        assert _has_row(cells), (plan_id, cells)


def test_the_slides_cite_the_demo_record() -> None:
    plans = DEMO["plans"]
    removed = plans["A"]["tardiness_wd"] - plans["E1"]["tardiness_wd"]
    runs = DEMO["risk_runs"]
    for needle in (
        f"Второй стенд снимает {removed} р.д.",
        f"{sum(DEMO['conflicts'].values())} конфликта",
        f"всех {plans['A']['moved_tasks']} переносов",
        f"Просрочка {plans['A']['tardiness_wd']} р.д.",
        f"{round(DEMO['deadlines_met_share'] * runs)} из {runs}",
        _ru(DEMO["risk_p80"]),
        _ru(DEMO["infeasible_dates"][0]),
    ):
        assert needle in TEXT, needle


def test_the_test_count_in_the_deck_is_the_evidence_record() -> None:
    found = {int(n) for n in re.findall(r"(\d+)\s+автотест", TEXT)}
    assert found == {EVIDENCE["tests"]["passed"]}


def test_the_pdf_has_the_slides_of_the_deck() -> None:
    with zipfile.ZipFile(DECK) as deck:
        slides = [n for n in deck.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)]
    pages = re.findall(rb"/Type\s*/Page(?![A-Za-z])", PDF.read_bytes())
    assert len(pages) == len(slides)
