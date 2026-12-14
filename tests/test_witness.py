from __future__ import annotations

from datetime import date

from synaps_programplan.explanations import infeasibility_witness
from tests.conftest import program, stand, task, uses


def test_witness_text_says_whether_relaxing_one_requirement_is_enough() -> None:
    prog = program(
        [
            task("a", 5, deadline=date(2026, 10, 9), demands=uses("st")),
            task("b", 5, deadline=date(2026, 10, 9), demands=uses("st")),
        ],
        resources=[stand()],
    )
    witness = infeasibility_witness(prog, time_limit_s=8)
    assert witness["infeasible"] is True
    assert witness["minimal"] is True
    assert len(witness["witness"]) == 2
    assert all(item["alone_sufficient"] is True for item in witness["witness"])
    assert witness["text"].startswith("Требования, которые нельзя выполнить вместе: директивный срок")
    assert witness["text"].endswith("Достаточно ослабить любое из них")
    assert witness["advice"] == "Достаточно ослабить любое из них"

    # Each deadline is too short on its own: the witness names one of them,
    # and relaxing that one alone still leaves the other.
    alone = program(
        [
            task("a", 6, deadline=date(2026, 10, 9)),
            task("b", 6, deadline=date(2026, 10, 9)),
        ]
    )
    single = infeasibility_witness(alone, time_limit_s=8)
    assert len(single["witness"]) == 1
    assert single["witness"][0]["alone_sufficient"] is False
    assert single["text"].startswith("Требование, из-за которого план не строится: директивный срок")
    assert single["advice"] == "Снять только это требование недостаточно: план всё равно не строится"
