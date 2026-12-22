from __future__ import annotations

from datetime import date

from synaps_programplan.conflicts import ConflictKind, analyze
from synaps_programplan.model import TaskStatus
from tests.conftest import dep, program, stand, task, uses


def test_source_plan_stand_contention_and_broken_link() -> None:
    prog = program(
        [
            task(
                "a",
                5,
                "p1",
                demands=uses("st"),
                planned_start=date(2026, 10, 5),
                planned_finish=date(2026, 10, 9),
            ),
            task(
                "b",
                5,
                "p2",
                demands=uses("st"),
                planned_start=date(2026, 10, 5),
                planned_finish=date(2026, 10, 9),
            ),
        ],
        [dep("a", "b")],
        resources=[stand()],
    )
    found = analyze(prog)
    summary = found.summary()
    assert summary["SHARED_CONTENTION"] >= 1
    assert summary["LINK_BROKEN"] == 1
    said = {conflict.kind.value: conflict.message for conflict in found.conflicts}
    assert said["SHARED_CONTENTION"] == (
        "«st»: занято 2 при ёмкости 1 (05.10.2026–09.10.2026, 5\u00a0р.д.); конкурируют P1 и P2"
    )
    assert said["LINK_BROKEN"] == (
        "Связь «окончание — начало» «a» (P1) → «b» (P2) нарушена в исходных планах: не хватает 5 р.д."
    )


def test_a_link_from_before_the_status_date_is_judged_by_its_real_days() -> None:
    """Counted from the status date, the past start of work under way made a kept link look broken."""
    dates = {"planned_start": date(2026, 9, 30), "planned_finish": date(2026, 10, 9)}
    begun = task("a", 8, status=TaskStatus.IN_PROGRESS, actual_start=date(2026, 9, 30), **dates)

    def broken(first: date, lag: int) -> list[str]:
        later = task("b", 1, planned_start=first, planned_finish=first)
        found = analyze(program([begun, later], [dep("a", "b", "SS", lag)]))
        return [item.message for item in found.conflicts if item.kind is ConflictKind.LINK_BROKEN]

    assert broken(date(2026, 10, 5), 3) == []  # 30 September and 1 and 2 October lie between
    (said,) = broken(date(2026, 10, 5), 4)
    assert said.endswith("не хватает 1 р.д.")
    # Both ends before the status date: the clipped days hid that the link is broken.
    late = {"planned_start": date(2026, 9, 21), "planned_finish": date(2026, 9, 25)}
    prog = program([task("a", 5, **late), task("b", 5, **late)], [dep("a", "b")])
    (said,) = [item.message for item in analyze(prog).conflicts if item.kind is ConflictKind.LINK_BROKEN]
    assert said.endswith("не хватает 5 р.д.")
