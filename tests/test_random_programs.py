"""The record of the random programs is current and quoted as measured (scripts/check_random_programs.py)."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from scripts.check_random_programs import FIRST_SEEDS, GROUPS, RECORD, EveryPlan, part

from synaps_programplan import compaction, compiler, second_model
from synaps_programplan.levers import Adjustments
from synaps_programplan.model import Dependency, OKRProgram, counted_links, event_day
from synaps_programplan.planner import SolveConfig, plan
from synaps_programplan.versions import SYNAPS_COMMIT
from synaps_programplan.wording import plural
from tests.conftest import START, needs, person, program, task, uses

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def record() -> dict[str, Any]:
    return json.loads(RECORD.read_text(encoding="utf-8"))


def test_the_record_is_of_this_script_and_nothing_in_it_disagrees(record: dict[str, Any]) -> None:
    assert record["kernel_commit"] == SYNAPS_COMMIT
    assert record["disagreements"] == []
    assert [(row["name"], row["first_seed"], row["seeds"], row["force"]) for row in record["groups"]] == [
        (group.name, group.first_seed, group.seeds, group.force) for group in GROUPS
    ]
    total = record["total"]
    assert total["verdicts"] == total["proven_by_both"] == total["optimal"] + total["infeasible"]
    assert total["optimal"] == total["read_back"]
    assert total["optimal"] == total["risk_gives_plan"] + total.get("risk_says_off_plan", 0)
    small = sum(row["counts"]["verdicts"] for row in record["groups"] if row["small"])
    assert small == total["searched"] + total["too_many_plans"]


@pytest.mark.parametrize("place", range(len(GROUPS)))
def test_the_first_programs_of_a_group_are_judged_as_recorded(record: dict[str, Any], place: int) -> None:
    first = GROUPS[place].first_seed
    _place, count, wrong = part((place, first, first + FIRST_SEEDS))
    assert wrong == []
    assert dict(count) == record["groups"][place]["first"], "python scripts/check_random_programs.py"


def test_the_documents_quote_the_record(record: dict[str, Any]) -> None:
    total = record["total"]
    said = {key: f"{value:,}".replace(",", " ") for key, value in total.items()}

    def counted(key: str, *forms: str) -> str:
        return f"{said[key]} {plural(total[key], *forms)}"

    verdict = ("вердикт", "вердикта", "вердиктов")
    text = (ROOT / "docs" / "formal-model.md").read_text(encoding="utf-8")
    split = f"{said['optimal']} `OPTIMAL`, {said['infeasible']} `INFEASIBLE`"
    for quoted in (
        f"| {counted('verdicts', *verdict)}: {split} | 0 |",
        f"| {counted('searched', *verdict)} | 0 |",
        f"| {counted('balance', 'вариант', 'варианта', 'вариантов')} | 0 |",
        f"| {counted('priority', 'вариант', 'варианта', 'вариантов')} | 0 |",
        f"| {counted('reasons', 'причина', 'причины', 'причин')} | 0 |",
        f"повторяет план | {counted('risk_gives_plan', 'план', 'плана', 'планов')} | 0 |",
        f"с теми же датами | {counted('read_back', 'план', 'плана', 'планов')} | 0 |",
        f"Программ — {said['programs']}.",
    ):
        assert quoted in text, quoted
    assert record["total"]["too_many_plans"] == 1 and "Одна программа оказалась для него велика" in text
    for name in ("docs/quality-assurance.md", "CLAIMS_REGISTRY.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert f"{said['programs']} " in text and f"{said['searched']} " in text, name


# ---------- the search itself: a judge that sees nothing would agree with every verdict ----------


def test_the_search_finds_the_plan_a_worse_one_misses() -> None:
    """Two jobs of one person: whatever stands a day later than it has to is improved."""
    ivan = person("ivan")
    prog = program(
        [task("a", 3, demands=uses("ivan", 10)), task("b", 2, demands=uses("ivan", 10))], [], [ivan]
    )
    every = EveryPlan(prog, "finish", Adjustments())
    best = plan(prog, SolveConfig(time_limit_s=2))
    assert every.better_than(every.value(best.tasks)) is None
    last = max(best.tasks, key=lambda row: row.finish)
    # The plan ends on a Friday: a day later is the Monday after it.
    late = [
        row.model_copy(
            update={"start": row.start + timedelta(days=3), "finish": row.finish + timedelta(days=3)}
        )
        if row is last
        else row
        for row in best.tasks
    ]
    assert every.value(late) > every.value(best.tasks)
    found = every.better_than(every.value(late))
    assert found is not None and every.value(found) == every.value(best.tasks)


@pytest.mark.parametrize(("deadline", "possible"), [(8, False), (9, True)])
def test_the_search_tells_a_program_without_plans(deadline: int, possible: bool) -> None:
    """Five days of work of one person fit into five working days and not into four."""
    day = START + timedelta(days=deadline - 5)  # START is Monday 5 October
    prog = program(
        [
            task("a", 3, demands=uses("ivan", 10), deadline=day),
            task("b", 2, demands=uses("ivan", 10), deadline=day),
        ],
        [],
        [person("ivan")],
    )
    assert (EveryPlan(prog, "finish", Adjustments()).better_than(None) is not None) is possible
    assert plan(prog, SolveConfig(time_limit_s=2)).outcome.ok is possible


def test_the_search_chooses_the_people_too() -> None:
    """Two jobs of one skill go side by side only when each has a person of its own."""
    jobs = [task("a", 3, demands=needs("weld")), task("b", 3, demands=needs("weld"))]
    two = program(jobs, [], [person("ivan", ["weld"]), person("petr", ["weld"])], skills=["weld"])
    every = EveryPlan(two, "finish", Adjustments())
    found = every.better_than(None)
    best = plan(two, SolveConfig(time_limit_s=2))
    assert found is not None and every.better_than(every.value(best.tasks)) is None
    assert {row.start for row in best.tasks} == {START}
    assert len({row.bound["weld"] for row in best.tasks}) == 2


def test_a_mistake_both_models_share_is_seen_by_the_search(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every link a day longer in both models: the two proofs agree, and only the search objects."""

    def longer(prog: OKRProgram) -> list[Dependency]:
        return [
            edge.model_copy(
                update={
                    "lag_wd": edge.lag_wd + 1,
                    "max_lag_wd": None if edge.max_lag_wd is None else edge.max_lag_wd + 1,
                }
            )
            for edge in counted_links(prog)
        ]

    monkeypatch.setattr(compiler, "counted_links", longer)
    monkeypatch.setattr(compaction, "counted_links", longer)
    monkeypatch.setattr(second_model, "event_day", lambda *link: event_day(*link) + 1)
    first = GROUPS[0].first_seed
    _place, count, wrong = part((0, first, first + 10))
    assert count["proven_by_both"] == count["verdicts"]
    assert any(row["says"].startswith("OPTIMAL is false") for row in wrong)
