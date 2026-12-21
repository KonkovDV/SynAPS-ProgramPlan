"""The set of variants: one that cannot be solved must not take the others with it."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from synaps_programplan.cli import main
from synaps_programplan.model import TaskStatus
from synaps_programplan.planner import SolveConfig
from synaps_programplan.result import Claim
from synaps_programplan.scenarios import WhatIf, compare, run_scenarios
from tests.conftest import program, task

CONFIG = SolveConfig(time_limit_s=5)


def _one_okr_is_finished():
    done = {"actual_start": date(2026, 9, 21), "actual_finish": date(2026, 9, 25)}
    return program([task("a", 5, status=TaskStatus.DONE, **done), task("b", 5, project="p2")])


def test_a_what_if_that_drops_all_open_work_does_not_stop_the_other_variants() -> None:
    prog = _one_okr_is_finished()
    changes = [WhatIf(label="без p2", drop_projects=["p2"]), WhatIf(label="без p1", drop_projects=["p1"])]
    plans = run_scenarios(prog, CONFIG, what_ifs=changes)
    empty, other = plans.by_id("E1"), plans.by_id("E2")
    assert (empty.outcome.ok, empty.outcome.claim) == (False, Claim.ERROR)
    assert "nothing left to plan" in empty.outcome.detail
    assert plans.by_id("A").outcome.ok and other.outcome.ok
    row = {item["scenario"]: item for item in compare(prog, plans.plans)}["E1"]
    assert row["ok"] is False and row["what_if"] == ["без P2"]


def test_a_what_if_with_a_typo_is_refused_before_anything_is_solved(monkeypatch: pytest.MonkeyPatch) -> None:
    def solved(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a variant was solved first")

    monkeypatch.setattr("synaps_programplan.scenarios.plan", solved)
    with pytest.raises(ValueError, match="unknown resources"):
        run_scenarios(_one_okr_is_finished(), CONFIG, what_ifs=[WhatIf(add_capacity={"typo": 1})])


def test_the_demonstration_runs_on_a_single_okr(tmp_path: Path) -> None:
    arguments = ["--projects", "1", "--time-limit", "4", "--risk-runs", "10", "--out-dir", str(tmp_path)]
    assert main(["demo", *arguments]) == 0
    names = {path.name for path in tmp_path.iterdir()}
    assert {"report.html", "plan_A.json", "plan_E1.json"} <= names
    assert "plan_E2.json" not in names
