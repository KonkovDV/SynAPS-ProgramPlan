"""Схема стенда ТС-1 нарисована из данных демонстрации, а не руками.

На картинке нет пометок, которые видел бы lint_claims.py, поэтому её числа
сторожит этот тест. Он рисует схему заново и сравнивает с файлами в docs/img:
устаревшая картинка (другие даты, другой план) роняет тест. PNG для слайда
сверяется по отпечатку светлого SVG, а презентация — по самим байтам PNG.
"""

from __future__ import annotations

import hashlib
import zipfile
from pathlib import Path

import pytest
from scripts import render_figures as rf

ROOT = Path(__file__).resolve().parents[1]


LAYOUTS = [rf.WIDE, rf.NARROW]


@pytest.mark.parametrize("key", sorted(rf.FIGURES))
def test_svg_is_drawn_from_the_demo_data(key):
    theme, layout = rf.FIGURES[key]
    committed = rf.svg_path(key).read_text(encoding="utf-8")
    fresh = rf.render(rf.load(), theme, layout)
    assert committed == fresh, "запустите python scripts/render_figures.py --png"


def test_png_for_the_deck_is_drawn_from_the_current_svg():
    svg = rf.render(rf.load(), "light")
    png = rf.png_path().read_bytes()
    assert rf.png_text(png).get(rf.PNG_KEY) == hashlib.sha256(svg.encode("utf-8")).hexdigest(), (
        "запустите python scripts/render_figures.py --png"
    )
    width, height = rf.svg_size(svg)
    assert rf.png_size(png) == (2 * width, 2 * height)


def test_figure_tells_the_conflict_from_the_register():
    data = rf.report_data()
    record = next(
        c for c in data["conflicts"] if c["kind"] == "SHARED_CONTENTION" and c["resource_id"] == rf.STAND
    )
    fig = rf.load()
    days = fig.overload("ref")
    assert fig.capacity == record["available_units"]
    assert fig.peak("ref") == record["peak_units"]
    assert (days[0].isoformat(), days[-1].isoformat()) == (record["start"], record["end"])
    assert f"{len(days)} р.д." in record["message"].replace("\xa0", " ")
    assert len(fig.works) == len(record["tasks"])
    assert not fig.overload("plan"), "в принятом плане стенд не перегружен"
    for layout in LAYOUTS:
        svg = rf.render(fig, "light", layout)
        assert f"{len(days)} р.д. перегрузки" in svg
        assert f"пик {record['peak_units']}" in svg


@pytest.mark.parametrize("layout", LAYOUTS, ids=["wide", "narrow"])
def test_shift_labels_follow_the_plan(layout):
    fig = rf.load()
    svg = rf.render(fig, "light", layout)
    for lane in range(len(fig.lanes)):
        shifts = {w.shift for w in fig.works if w.lane == lane}
        label = fig.shifts(lane)
        assert str(min(shifts)) in label and str(max(shifts)) in label
        assert f">{label}</text>" in svg


def test_deck_site_and_readme_show_the_figure():
    png = rf.png_path().read_bytes()
    with zipfile.ZipFile(ROOT / "SynAPS-ProgramPlan_ODK.pptx") as deck:
        media = [deck.read(n) for n in deck.namelist() if n.startswith("ppt/media/")]
    assert png in media, "в презентации старая схема: вставьте docs/img/stand-ts1.png заново"
    site = (ROOT / "site" / "index.html").read_text(encoding="utf-8")
    assert 'src="img/stand-ts1.svg"' in site
    assert 'srcset="img/stand-ts1-narrow.svg"' in site, "на телефоне сайт показывает узкую схему"
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "docs/img/stand-ts1-light.svg" in readme and "docs/img/stand-ts1-dark.svg" in readme
