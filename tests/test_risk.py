from __future__ import annotations

from datetime import date

from synaps_programplan.montecarlo import simulate
from synaps_programplan.planner import SolveConfig, plan
from synaps_programplan.quality import quality_report
from tests.conftest import dep, program, stand, task, uses


def test_fixed_durations_match_the_chain() -> None:
    prog = program([task("a", 3), task("m", 0), task("b", 2)], [dep("a", "m"), dep("m", "b")])
    accepted = plan(prog, SolveConfig(time_limit_s=5))
    assert accepted.outcome.ok
    risk = simulate(prog, accepted, runs=8, seed=1, low_factor=1, high_factor=1)
    assert risk.scheduled_runs == 8
    assert risk.program_finish["p50"] == risk.program_finish["p90"]
    milestone = next(item for item in risk.milestone_risk if item.task_id == "m")
    assert milestone.p50 == date(2026, 10, 7)
    assert risk.program_finish["p50"] == date(2026, 10, 9)
    assert risk.criticality["a"] == 1.0
    assert risk.criticality["b"] == 1.0


def test_max_lag_link_keeps_its_minimum_lag_in_the_simulation() -> None:
    prog = program(
        [task("a", 3), task("b", 2), task("m", 0)],
        [dep("a", "b", lag=4, max_lag_wd=6), dep("b", "m")],
    )
    accepted = plan(prog, SolveConfig(time_limit_s=5))
    assert accepted.outcome.ok and accepted.kpi is not None
    risk = simulate(prog, accepted, runs=4, seed=1, low_factor=1, high_factor=1)
    assert risk.program_finish["p50"] == accepted.kpi.program_finish
    milestone = next(item for item in risk.milestone_risk if item.task_id == "m")
    assert milestone.p50 == accepted.task("m").finish


def test_a_draw_that_breaks_a_max_lag_is_not_a_sample() -> None:
    from synaps_programplan.model import RiskDriver

    prog = program(
        [task("a", 1), task("c", 1), task("b", 1)],
        [dep("a", "b", lag=0, max_lag_wd=2), dep("c", "b")],
        risk_drivers=[
            RiskDriver(id="R", name="stretch", probability=1, low=5, mode=5, high=5, task_ids=["c"])
        ],
    )
    accepted = plan(prog, SolveConfig(time_limit_s=5))
    assert accepted.outcome.ok
    nominal = simulate(prog, accepted, runs=4, seed=1, low_factor=1, high_factor=1)
    # The driver is certain, so every draw stretches c past the max lag from a.
    without = prog.model_copy(update={"risk_drivers": []})
    quiet = simulate(without, accepted, runs=4, seed=1, low_factor=1, high_factor=1)
    assert quiet.scheduled_runs == 4
    assert quiet.dropped_runs == {"horizon": 0, "max_lag": 0}
    assert not any("максимальный лаг" in line for line in quiet.warnings)
    assert nominal.scheduled_runs == 0
    # Dropped draws still count: each quantile says where it falls instead of going blank silently.
    assert nominal.dropped_runs == {"horizon": 0, "max_lag": 4}
    assert nominal.program_finish["p50"] is None
    p50 = nominal.quantiles["p50"]
    assert p50.beyond and p50.label == "среди выборок с нарушенным максимальным лагом"
    assert p50.text.startswith("P50 — среди выборок с нарушенным максимальным лагом")
    assert any(line.startswith("4 из 4 выборок нарушают максимальный лаг") for line in nominal.warnings)


def test_max_lag_from_finished_work_drops_a_late_successor() -> None:
    from synaps_programplan.model import RiskDriver, TaskStatus

    prog = program(
        [
            # Finished on the Friday before the status date: actual dates are never in the future.
            task(
                "a",
                3,
                status=TaskStatus.DONE,
                actual_start=date(2026, 9, 30),
                actual_finish=date(2026, 10, 2),
            ),
            task("c", 1),
            task("b", 1),
        ],
        [dep("a", "b", lag=0, max_lag_wd=3), dep("c", "b")],
        risk_drivers=[
            RiskDriver(id="R", name="stretch", probability=1, low=8, mode=8, high=8, task_ids=["c"])
        ],
    )
    accepted = plan(prog, SolveConfig(time_limit_s=5))
    assert accepted.outcome.ok
    quiet = simulate(
        prog.model_copy(update={"risk_drivers": []}), accepted, runs=4, seed=1, low_factor=1, high_factor=1
    )
    stretched = simulate(prog, accepted, runs=4, seed=1, low_factor=1, high_factor=1)
    assert quiet.scheduled_runs == 4
    assert stretched.scheduled_runs == 0


def test_grouped_drivers_occur_together() -> None:
    from synaps_programplan.model import RiskDriver
    from synaps_programplan.montecarlo import _occurrence_draws

    drivers = [
        RiskDriver(id="A", name="a", probability=0.5, task_ids=["a"], group="storm"),
        RiskDriver(id="B", name="b", probability=0.5, task_ids=["b"], group="storm"),
        RiskDriver(id="C", name="c", probability=0.5, task_ids=["a"]),
    ]
    rng = __import__("random").Random(1)
    disagree = 0
    for _ in range(200):
        hit = _occurrence_draws(drivers, rng)
        if hit["A"] != hit["B"]:
            disagree += 1
    assert disagree == 0


def test_same_seed_same_quantiles() -> None:
    prog = program(
        [task("a", 4, demands=uses("st")), task("b", 4, "p2", demands=uses("st"))],
        resources=[stand()],
    )
    accepted = plan(prog, SolveConfig(solver="greedy"))
    first = simulate(prog, accepted, runs=30, seed=3)
    second = simulate(prog, accepted, runs=30, seed=3)
    assert first.as_dict() == second.as_dict()
    assert first.program_finish["p90"] >= first.program_finish["p50"]


def test_rejected_plan_is_not_a_risk_baseline() -> None:
    prog = program([task("a", 5, deadline=date(2026, 10, 6))])
    rejected = plan(prog, SolveConfig(time_limit_s=5))
    assert not rejected.outcome.ok
    try:
        simulate(prog, rejected, runs=2)
    except ValueError as exc:
        assert "outcome.ok" in str(exc)
    else:
        raise AssertionError("risk accepted a rejected plan")


def _driver_program(probability: float) -> tuple[object, object]:
    from synaps_programplan.model import RiskDriver

    prog = program(
        [task("a", 10), task("b", 10), task("m", 0, deadline=date(2026, 10, 30))],
        [dep("a", "b"), dep("b", "m")],
        risk_drivers=[
            RiskDriver(
                id="R1", name="retest", probability=probability, low=1.5, mode=2.0, high=2.5, task_ids=["b"]
            ),
            RiskDriver(id="R0", name="noise", probability=0.5, low=1.0, mode=1.0, high=1.01, task_ids=["a"]),
        ],
    )
    accepted = plan(prog, SolveConfig(time_limit_s=5))
    assert accepted.outcome.ok
    return prog, accepted


def test_risk_drivers_are_ranked_by_p80_gain() -> None:
    prog, accepted = _driver_program(1.0)
    risk = simulate(prog, accepted, runs=40, seed=5, low_factor=1, high_factor=1)  # type: ignore[arg-type]
    assert [d.driver_id for d in risk.drivers] == ["R1", "R0"]
    top = risk.drivers[0]
    assert top.occurred_share == 1.0
    assert top.p80_gain_wd >= 5
    assert top.distinguishable is True and top.gain_low_wd is not None and top.gain_low_wd > 0
    assert risk.drivers[1].p80_gain_wd == 0 and risk.drivers[1].distinguishable is False
    milestone = next(m for m in risk.milestone_risk if m.task_id == "m")
    assert milestone.hard and milestone.on_time_share == 0.0
    assert risk.deadlines_met_share == 0.0
    assert risk.as_dict()["drivers"][0]["driver_id"] == "R1"


def test_driver_that_never_fires_changes_nothing() -> None:
    prog, accepted = _driver_program(1e-9)
    risk = simulate(prog, accepted, runs=20, seed=2, low_factor=1, high_factor=1)  # type: ignore[arg-type]
    assert all(d.p80_gain_wd == 0 for d in risk.drivers)
    milestone = next(m for m in risk.milestone_risk if m.task_id == "m")
    assert milestone.on_time_share == 1.0


def test_unknown_task_in_a_risk_driver_is_rejected() -> None:
    import pytest

    from synaps_programplan.model import RiskDriver

    with pytest.raises(ValueError, match="unknown task"):
        program([task("a", 1)], risk_drivers=[RiskDriver(id="R", name="x", probability=0.5, task_ids=["zz"])])
    with pytest.raises(ValueError, match="low <= mode <= high"):
        RiskDriver(id="R", name="x", probability=0.5, low=2, mode=1, high=3, task_ids=["a"])


def test_dropping_a_project_prunes_its_risk_drivers() -> None:
    from synaps_programplan.model import RiskDriver
    from synaps_programplan.scenarios import WhatIf, apply_what_if

    prog = program(
        [task("a", 2), task("b", 2, "p2")],
        risk_drivers=[
            RiskDriver(id="R1", name="x", probability=0.5, task_ids=["a", "b"]),
            RiskDriver(id="R2", name="y", probability=0.5, task_ids=["b"]),
        ],
    )
    reduced = apply_what_if(prog, WhatIf(label="без p2", drop_projects=["p2"]))
    assert [(d.id, d.task_ids) for d in reduced.risk_drivers] == [("R1", ["a"])]


def test_zero_uncertainty_reproduces_the_accepted_plan() -> None:
    from synaps_programplan.synthetic import SyntheticSpec, generate

    prog = generate(SyntheticSpec(projects=2, seed=3)).model_copy(update={"risk_drivers": []})
    accepted = plan(prog, SolveConfig(solver="greedy"))
    assert accepted.outcome.ok and accepted.kpi is not None
    risk = simulate(prog, accepted, runs=2, seed=1, low_factor=1, high_factor=1)
    assert risk.program_finish["p50"] == accepted.kpi.program_finish
    for item in risk.milestone_risk:
        assert item.p50 == accepted.task(item.task_id).finish
    assert {item.project_id: item.p90 for item in risk.okr_risk} == accepted.kpi.project_finish
    # The draw marks the same critical work as the plan, resource links included.
    critical = {task_id for task_id, share in risk.criticality.items() if share == 1.0}
    assert critical == {row.task_id for row in accepted.tasks if row.critical}
    assert all(share in (0.0, 1.0) for share in risk.criticality.values())


def test_earliest_start_bounds_the_simulation() -> None:
    prog = program([task("a", 2, earliest_start=date(2026, 10, 19))])
    accepted = plan(prog, SolveConfig(time_limit_s=5))
    risk = simulate(prog, accepted, runs=5, seed=1, low_factor=1, high_factor=1)
    assert risk.program_finish["p50"] == date(2026, 10, 20)


def test_dangling_task_is_a_quality_warning() -> None:
    found = quality_report(program([task("alone", 2)]))
    codes = [item["code"] for item in found["issues"]]
    assert "DANGLING" in codes
    assert "NO_RESOURCES" in codes


def test_zero_uncertainty_keeps_the_mode_the_plan_chose() -> None:
    from synaps_programplan.model import ExecutionMode

    # The plan puts b on the stand after a; the manual mode would take 20 days.
    chooser = task(
        "b",
        3,
        modes=[
            ExecutionMode(code="stand", duration_wd=3, demands=uses("st")),
            ExecutionMode(code="manual", duration_wd=20),
        ],
    )
    prog = program(
        [task("a", 3, demands=uses("st")), chooser, task("fin", 0)],
        [dep("a", "fin"), dep("b", "fin")],
        resources=[stand()],
    )
    accepted = plan(prog, SolveConfig(time_limit_s=10))
    assert accepted.outcome.ok and accepted.kpi is not None
    assert accepted.task("b").mode_code == "stand"
    risk = simulate(prog, accepted, runs=4, seed=1, low_factor=1, high_factor=1, rank_drivers=False)
    assert risk.program_finish["p50"] == accepted.kpi.program_finish == date(2026, 10, 12)
    assert risk.unbound_tasks == []


def test_zero_uncertainty_keeps_a_longer_mode_the_plan_chose() -> None:
    from synaps_programplan.model import ExecutionMode

    chooser = task(
        "pick",
        2,
        modes=[
            ExecutionMode(code="fast", duration_wd=2, demands=uses("st")),
            ExecutionMode(code="alone", duration_wd=4),
        ],
    )
    prog = program(
        [task("hold", 5, demands=uses("st")), chooser, task("end", 0)],
        [dep("pick", "end"), dep("hold", "end")],
        resources=[stand()],
    )
    accepted = plan(prog, SolveConfig(time_limit_s=10))
    assert accepted.outcome.ok and accepted.kpi is not None
    risk = simulate(prog, accepted, runs=4, seed=1, low_factor=1, high_factor=1, rank_drivers=False)
    assert risk.program_finish["p50"] == accepted.kpi.program_finish


def test_zero_uncertainty_keeps_the_stand_changeover() -> None:
    from synaps_programplan.model import Changeover, StandState

    states = [
        StandState(id="alpha", resource_id="st", code="ALPHA"),
        StandState(id="beta", resource_id="st", code="BETA"),
    ]
    matrix = [
        Changeover(resource_id="st", from_state_id="alpha", to_state_id="beta", duration_wd=4),
        Changeover(resource_id="st", from_state_id="beta", to_state_id="alpha", duration_wd=4),
    ]
    jobs = [
        task("a", 2, demands=uses("st"), stand_state_id="alpha"),
        task("b", 2, demands=uses("st"), stand_state_id="beta"),
    ]
    prog = program(jobs, resources=[stand()], stand_states=states, changeovers=matrix)
    accepted = plan(prog, SolveConfig(time_limit_s=10))
    assert accepted.outcome.ok and accepted.kpi is not None
    # Two days, four days of changeover, two days: the stand is free on day 8.
    assert accepted.kpi.program_finish == date(2026, 10, 14)
    risk = simulate(prog, accepted, runs=4, seed=1, low_factor=1, high_factor=1, rank_drivers=False)
    assert risk.program_finish["p50"] == accepted.kpi.program_finish
    # Both jobs drive the finish through the stand, as the plan marks them.
    assert {row.task_id for row in accepted.tasks if row.critical} == {"a", "b"}
    assert risk.criticality == {"a": 1.0, "b": 1.0}


def test_criticality_follows_the_shared_resource_like_the_plan() -> None:
    # No network link: b waits for the stand that a holds.
    prog = program(
        [task("a", 3, demands=uses("st")), task("b", 2, demands=uses("st"))],
        resources=[stand()],
    )
    accepted = plan(prog, SolveConfig(time_limit_s=10))
    assert accepted.outcome.ok
    assert all(row.critical for row in accepted.tasks)
    risk = simulate(prog, accepted, runs=4, seed=1, low_factor=1, high_factor=1, rank_drivers=False)
    assert risk.criticality == {"a": 1.0, "b": 1.0}


def test_work_with_float_is_not_critical_in_the_draws() -> None:
    prog = program(
        [task("long", 6), task("short", 2), task("end", 0)],
        [dep("long", "end"), dep("short", "end")],
    )
    accepted = plan(prog, SolveConfig(time_limit_s=10))
    assert accepted.outcome.ok
    risk = simulate(prog, accepted, runs=4, seed=1, low_factor=1, high_factor=1, rank_drivers=False)
    assert risk.criticality["long"] == 1.0
    assert risk.criticality["short"] == 0.0
    assert accepted.task("short").critical is False


def test_the_finish_of_an_okr_is_its_last_work_whichever_it_is() -> None:
    """Two loose ends of three to seven days: the OKR is late when either of them is."""
    from synaps_programplan.model import Project, TaskStatus

    ended = date(2026, 10, 1)
    done = task("d", 1, "p3", status=TaskStatus.DONE, actual_start=ended, actual_finish=ended)
    base = program([task("a", 5), task("b", 5), task("c", 5, "p2"), done])
    dates = {"p1": {"due_date": date(2026, 10, 9)}, "p2": {"deadline": date(2026, 10, 12)}, "p3": {}}
    projects = [Project(id=key, code=key, name=f"ОКР {key}", **held) for key, held in dates.items()]
    prog = base.model_copy(update={"projects": projects})
    accepted = plan(prog, SolveConfig(time_limit_s=5))
    risk = simulate(prog, accepted, runs=400, seed=3, low_factor=0.6, high_factor=1.4)
    first, second = risk.okr_risk  # nothing of p3 is still to come
    assert (first.project_id, first.name, first.target, first.hard) == (
        "p1",
        "ОКР p1",
        date(2026, 10, 9),
        False,
    )
    assert (second.project_id, second.target, second.hard) == ("p2", date(2026, 10, 12), True)
    # Each work alone is in time in seven draws of ten or so, both of them in one of two.
    assert first.on_time_share is not None and second.on_time_share is not None
    assert first.on_time_share < 0.6 and first.p50 is not None and second.on_time_share > 0.8
    assert risk.as_dict()["okr_risk"][0]["quantiles"].keys() == {"p50", "p80", "p90"}  # type: ignore[index]
