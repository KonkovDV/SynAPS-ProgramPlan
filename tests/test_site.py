"""The calculators on the site agree with the calendar, the evidence record and the plan of the pilot.

The page script itself is driven in a browser by scripts/check_site.py; these
tests check what the page shows before the script runs and what it is built on.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from datetime import date, timedelta
from pathlib import Path

from synaps_programplan.calendar import WorkCalendar
from synaps_programplan.model import CalendarBase

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "site" / "index.html").read_text(encoding="utf-8")
NB = "\u00a0"
MONTHS = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа")


def _model():
    spec = importlib.util.spec_from_file_location("site_model", ROOT / "scripts" / "site_model.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Its dataclass looks the module up by name.
    sys.modules["site_model"] = module
    spec.loader.exec_module(module)
    return module


model = _model()


def _text(element_id: str) -> str:
    match = re.search(rf'id="{element_id}"[^>]*>([^<]*)<', HTML)
    assert match is not None, element_id
    return match.group(1).replace("&nbsp;", NB)


def _inputs() -> dict[str, tuple[int, int]]:
    """Name -> (example value, limit) of every field of the effect calculator."""
    fields = re.findall(
        r'<input class="mine" id="c-\w+" name="(\w+)"[^>]*value="(\d+)" data-max="(\d+)"', HTML
    )
    return {name: (int(value), int(limit)) for name, value, limit in fields}


def test_the_fields_are_the_ones_the_model_reads() -> None:
    fields = _inputs()
    assert {name: limit for name, (_, limit) in fields.items()} == model.LIMITS


def test_the_example_result_is_what_the_script_computes() -> None:
    example = {name: value for name, (value, _) in _inputs().items()}
    for element_id, text in model.effect(example).items():
        assert _text(element_id) == text, element_id


def test_the_example_delay_is_what_the_second_stand_removed_in_the_demo() -> None:
    plans = json.loads((ROOT / "evidence.json").read_text(encoding="utf-8"))["demo"]["plans"]
    removed = plans["A"]["tardiness_wd"] - plans["E1"]["tardiness_wd"]
    assert _inputs()["n"][0] == removed
    assert f"второй стенд снял {removed}<" in HTML


def test_the_numbers_in_the_hero_are_the_demo_record() -> None:
    demo = json.loads((ROOT / "evidence.json").read_text(encoding="utf-8"))["demo"]
    plans = demo["plans"]
    conflicts = sum(demo["conflicts"].values())
    moved = plans["A"]["moved_tasks"]
    removed = plans["A"]["tardiness_wd"] - plans["E1"]["tardiness_wd"]
    hero = HTML[
        HTML.index('<ul class="proofline"') : HTML.index("</ul>", HTML.index('<ul class="proofline"'))
    ]
    assert f"<b>{conflicts}</b><span>конфликта" in hero
    assert f"<b>{moved} из {moved}</b><span>переносов" in hero
    assert f"<b>{removed}&nbsp;р.д.</b><span>просрочки вех снимает второй стенд" in hero


def test_money_is_written_the_way_the_page_writes_it() -> None:
    cases = {
        0: "0 ₽",
        2.5: "3 ₽",
        999_999: "999 999 ₽",
        999_999.5: "1 млн ₽",
        1_000_000: "1 млн ₽",
        1_005_000: "1,01 млн ₽",
        1_440_000: "1,44 млн ₽",
        9_995_000: "10 млн ₽",
        12_345_678: "12,3 млн ₽",
        99_950_000: "100 млн ₽",
        123_456_789: "123 млн ₽",
        3_670_000_000_000: "3 670 000 млн ₽",
    }
    for value, text in cases.items():
        assert model.rub(value) == text.replace(" ", NB), value


def test_typed_text_is_read_as_the_page_reads_it() -> None:
    assert model.read_field("1 000", "r") == 1000
    assert model.read_field("12abc", "p") == 12
    assert model.read_field("", "p") == 0
    assert model.read_field("-5", "p") == 5
    assert model.read_field("99999999999", "p") == 1000


def test_the_page_calendar_is_the_decreed_calendar_of_2027() -> None:
    page = model.page_calendar(HTML)
    decreed = WorkCalendar(base=CalendarBase.RU_PRODUCTION)
    day = date(2027, 1, 1)
    while day.year == 2027:
        assert page.working(day) == decreed.is_workday(day), day
        day += timedelta(days=1)


def test_the_latest_data_date_keeps_the_pilot_inside_2027() -> None:
    # The page knows the calendar of 2027 only; the latest date it offers must not leave it.
    latest = date.fromisoformat(re.search(r'id="p-date"[^>]*max="([\d-]+)"', HTML).group(1))
    plan = model.pilot(latest, model.page_stages(HTML), model.page_calendar(HTML))
    assert plan["late"] > 0
    assert all(row.endswith(".2027") for row in plan["rows"])


def test_the_timeline_as_loaded_is_the_plan_with_data_on_time() -> None:
    plan = model.pilot(model.DATA_DUE, model.page_stages(HTML), model.page_calendar(HTML))
    shown = re.findall(r'data-end="[\d-]+">([^<]+)</time>', HTML)
    assert shown == plan["rows"]
    assert _text("p-data") == plan["data"]
    assert _text("p-verdict") == plan["verdict"]
    assert f'id="p-date" value="{model.DATA_DUE.isoformat()}"' in HTML
    assert f'var DATA_DUE = "{model.DATA_DUE.isoformat()}", CARD_END = "{model.CARD_END.isoformat()}"' in HTML
    assert model.page_stages(HTML)[-1][1] == model.CARD_END


def _roadmap_stages() -> list[tuple[date, date]]:
    """Stage dates from the table in docs/pilot-and-roadmap.md."""
    text = (ROOT / "docs" / "pilot-and-roadmap.md").read_text(encoding="utf-8")
    month = "|".join(MONTHS)
    out = []
    for row in re.findall(rf"^\| (\d+[^|]*?(?:{month})[^|]*?\d{{4}}) \| Этап", text, re.MULTILINE):
        parts = re.fullmatch(rf"(\d+)(?: ({month}))? ?[–-] ?(\d+) ({month}) (\d{{4}})", row)
        assert parts is not None, row
        first_day, first_month, last_day, last_month, year = parts.groups()
        start_month = MONTHS.index(first_month or last_month) + 1
        out.append(
            (
                date(int(year), start_month, int(first_day)),
                date(int(year), MONTHS.index(last_month) + 1, int(last_day)),
            )
        )
    return out


def test_the_timeline_is_the_plan_of_the_pilot_in_the_documents() -> None:
    assert _roadmap_stages() == model.page_stages(HTML)
