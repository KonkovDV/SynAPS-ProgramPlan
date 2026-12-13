"""Load impact of a variant: competence pools, where variant B keeps its reserve."""

from __future__ import annotations

from synaps_programplan.planner import SolveConfig, plan
from synaps_programplan.scenarios import compare, run_scenarios
from tests.conftest import needs, person, program, stand, task, uses

TESTERS = [person("t1", ["tester"]), person("t2", ["tester"])]


def test_a_full_pool_counts_as_a_day_without_reserve() -> None:
    prog = program(
        [task("a", 3, demands=needs("tester", 20)), task("b", 2, demands=needs("tester", 10))],
        resources=TESTERS,
        skills=["tester"],
    )
    result = plan(prog, SolveConfig(time_limit_s=10, objective="finish"))
    assert result.outcome.ok and result.kpi is not None
    (pool,) = result.kpi.pools
    assert pool.skill_id == "tester"
    assert result.kpi.pool_peak_pct == 100.0
    # Three days both testers work on a; b runs at half the pool and leaves a reserve.
    assert pool.limit_days == result.kpi.pool_limit_days == 3
    assert pool.mean_pct == round(100 * (3 * 20 + 2 * 10) / (5 * 20), 1)


def test_a_program_without_skills_has_no_pool_figures() -> None:
    prog = program([task("a", 2, demands=uses("st"))], resources=[stand()])
    result = plan(prog, SolveConfig(time_limit_s=10))
    assert result.outcome.ok and result.kpi is not None
    assert result.kpi.pools == []
    assert result.kpi.pool_peak_pct is None
    assert result.kpi.pool_limit_days is None


def test_the_reserve_variant_shows_its_reserve_in_the_comparison() -> None:
    work = [
        task(f"{project}{index}", 4, project=project, demands=needs("tester", 10))
        for project in ("x", "y")
        for index in range(3)
    ]
    prog = program(work, resources=[*TESTERS, person("t3", ["tester"])], skills=["tester"])
    rows = {
        row["scenario"]: row for row in compare(prog, run_scenarios(prog, SolveConfig(time_limit_s=10)).plans)
    }
    assert rows["A"]["ok"] and rows["B"]["ok"]
    assert rows["A"]["pool_peak_pct"] == 100.0
    assert rows["A"]["pool_limit_days"] > 0
    pool_peak = rows["B"]["pool_peak_pct"]
    assert isinstance(pool_peak, float) and pool_peak < 100.0
    assert rows["B"]["pool_limit_days"] == 0
