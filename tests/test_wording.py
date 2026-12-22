"""Russian wording of the check's findings: every code has one, real findings read as Russian."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

from synaps_programplan.calendar import DayCounter, WorkCalendar
from synaps_programplan.edits import check_moves
from synaps_programplan.model import ResourceKind
from synaps_programplan.planner import SolveConfig, plan
from synaps_programplan.report import report_data
from synaps_programplan.result import Severity, Violation
from synaps_programplan.wording import CODES, Names, describe, resource_load, said_amount
from tests.conftest import dep, person, program, stand, task, uses

CHECKER = Path(__file__).resolve().parents[1] / "src" / "synaps_programplan" / "checker.py"
ENGLISH = re.compile(r"\b(task|wd|units|available|planned|before|after|skill|stand)\b")


def _codes_in_checker() -> set[str]:
    source = CHECKER.read_text(encoding="utf-8")
    codes = set(re.findall(r'code="([A-Z_]+)"', source))
    codes |= set(re.findall(r'"([A-Z]+_MOVED)"', source))
    codes |= {f"PRECEDENCE_{kind}_BROKEN" for kind in ("FS", "SS", "FF", "SF")}
    return codes


def _program():
    return program(
        [
            task("design", 5, demands=uses("st"), due_date=date(2026, 10, 8)),
            task("test", 5, demands=uses("st"), deadline=date(2026, 10, 30)),
        ],
        [dep("design", "test")],
        resources=[stand()],
    )


def test_every_code_of_the_checker_has_a_russian_wording() -> None:
    assert _codes_in_checker() <= CODES


def test_an_edit_that_breaks_a_link_and_a_stand_reads_in_russian() -> None:
    prog = _program()
    base = plan(prog, SolveConfig(time_limit_s=10))
    assert base.outcome.ok
    result = check_moves(prog, base, {"test": date(2026, 10, 5)})
    assert not result["ok"]
    texts = {row["code"]: row["text"] for row in result["violations"]}
    assert (
        texts["PRECEDENCE_FS_BROKEN"]
        == "Связь «окончание — начало» «design» (P1) → «test» (P1): не хватает 5 р.д."
    )
    assert texts["CAPACITY_EXCEEDED"].startswith("«st»: занято 2 при ёмкости 1, перегрузка")
    # The overload names its working days, so two overloads of one stand do not read alike.
    period = r"перегрузка \d+ р\.д\. \(\d\d\.\d\d\.2026(–\d\d\.\d\d\.2026)?\)$"
    assert re.search(period, texts["CAPACITY_EXCEEDED"])
    for row in result["violations"]:
        assert row["text"] != row["message"] and not ENGLISH.search(row["text"]), row


def test_the_report_carries_the_wording_of_a_plan_finding() -> None:
    prog = _program()
    result = plan(prog, SolveConfig(time_limit_s=10))
    rows = report_data(prog, [result], analysis=None)["scenarios"][0]["violations"]
    due = next(row for row in rows if row["code"] == "DUE_MISSED")
    assert due["text"] == "«design» (P1) позже планового срока 08.10.2026 на 1 р.д."


def test_an_overload_reads_with_its_working_days() -> None:
    prog = _program()
    counter = DayCounter(WorkCalendar.from_model(prog.calendars[0]))
    days = {"start_ordinal": counter.ordinal_on_or_after(date(2026, 10, 8))}
    days["end_ordinal"] = days["start_ordinal"] + 4
    pool = Violation(
        code="SKILL_POOL_EXCEEDED",
        severity=Severity.HARD,
        message="skill tester: 15 units used, 10 available, 4 wd",
        details=days,
    )
    assert describe(pool, prog).endswith("перегрузка 4 р.д. (08.10.2026–13.10.2026)")
    one_day = pool.model_copy(update={"details": {**days, "end_ordinal": days["start_ordinal"] + 1}})
    assert describe(one_day, prog).endswith("(08.10.2026)")


def test_each_wording_reads_its_own_message() -> None:
    prog = _program()
    samples = {
        "READINESS_ORDER": "critical element Лопатка: level 5 is reached on 2027-03-01, "
        "before level 4 on 2027-04-01",
        "UNKNOWN_TASK": "plan has unknown task ghost",
        "DUPLICATE_TASK": "task design planned twice",
        "MISSING_TASK": "task design is not planned",
        "DONE_MOVED": "completed task design must keep its actual dates",
        "STARTED_MOVED": "started task design must keep actual_start",
        "FORECAST_BEFORE_STATUS": "task design forecast finish 2026-10-01 is before the status date",
        "CALENDAR_BROKEN": "task design starts on a non-working day 2026-10-10",
        "DURATION_MISMATCH": "task design spans 4 wd, expected 5",
        "MODE_UNKNOWN": "task design has no mode 'B'",
        "MODE_DEMAND": "task design mode A demands {'st': 1}, plan lists {}",
        "HORIZON_BROKEN": "task design finishes after the program horizon",
        "WINDOW_BROKEN": "task design starts before earliest_start 2026-10-12",
        "DEADLINE_MISSED": "task test finishes 2026-11-02 after its deadline 2026-10-30",
        "DUE_MISSED": "task design is 3 wd past its due date 2026-10-09",
        "PINNED_MOVED": "task design moved from its fixed date",
        "FROZEN_MOVED": "task design moved from its fixed date",
        "SHIFT_LIMIT_EXCEEDED": "task design moved 7 wd (limit 5)",
        "PRECEDENCE_SS_BROKEN": "SS design -> test: gap -2 wd < lag 0",
        "MAX_LAG_BROKEN": "FS design -> test: gap 9 wd > max lag 5",
        "CHANGEOVER_SHORT": "stand st needs 3 wd between design and test, gap is 1",
        "CHANGEOVER_OVERLAP": "changeover on st after design overlaps work test",
        "CAPACITY_EXCEEDED": "ST: 2 units used, 1 available, 4 wd",
        "SKILL_UNBOUND": "task design skill tester has no named person",
        "SKILL_MISMATCH": "task design: st cannot cover skill tester",
        "SKILL_BINDING_ADVISORY": "21 skill demands are planned on department capacity "
        "without a named person (no clash-free naming exists for these dates)",
        "SKILL_POOL_EXCEEDED": "skill tester: 15 units used, 10 available, 26 wd",
    }
    for code, message in samples.items():
        text = describe(Violation(code=code, severity=Severity.HARD, message=message), prog)
        assert text != message and not ENGLISH.search(text), (code, text)
    advisory = describe(
        Violation(
            code="SKILL_BINDING_ADVISORY",
            severity=Severity.WARNING,
            message=samples["SKILL_BINDING_ADVISORY"],
        ),
        prog,
    )
    assert advisory.startswith("21 потребность в компетенциях запланирована")
    pool = describe(
        Violation(code="SKILL_POOL_EXCEEDED", severity=Severity.HARD, message=samples["SKILL_POOL_EXCEEDED"]),
        prog,
    )
    assert pool == "Компетенция tester: спрос 150 % ставки при доступных 100 %, перегрузка 26 р.д."


def test_an_unknown_message_is_shown_as_it_is() -> None:
    odd = Violation(code="DUE_MISSED", severity=Severity.KPI, message="something else entirely")
    assert describe(odd, _program()) == "something else entirely"


def test_amounts_are_said_in_rates_and_pieces() -> None:
    crew = person("crew").model_copy(update={"kind": ResourceKind.GROUP})
    part = stand().model_copy(update={"units_per_piece": 10})
    said = [
        said_amount(row, units) for row, units in ((crew, 10), (crew, 30), (crew, 5), (stand(), 2), (part, 5))
    ]
    assert said == ["1 ставка", "3 ставки", "0,5 ставки", "2 шт.", "0,5 шт."]
    names = Names(program([task("a", 1)], resources=[crew.model_copy(update={"capacity_units": 30}), part]))
    # Tenths are read as a share, whoever or whatever they are of.
    assert resource_load(names, "crew", 20, 30) == "«crew»: загрузка 200 % при доступных 300 %"
    assert resource_load(names, "st", 15, 10) == "«st»: загрузка 150 % при доступных 100 %"
