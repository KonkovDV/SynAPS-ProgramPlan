"""Corrections from the audit of 20.12.2026. Each test names the rule the core now keeps."""

from __future__ import annotations

import ast
import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from synaps_programplan import planner
from synaps_programplan.checker import check_plan
from synaps_programplan.cli import main
from synaps_programplan.compiler import compile_program
from synaps_programplan.conflicts import ConflictKind, analyze
from synaps_programplan.dcma import Verdict, assess
from synaps_programplan.disrupt import roll_forward
from synaps_programplan.edits import apply_moves
from synaps_programplan.explanations import counterfactual, explain, infeasibility_witness
from synaps_programplan.io import save_program
from synaps_programplan.model import (
    Baseline,
    BaselineDates,
    CapacityException,
    Changeover,
    Demand,
    Dependency,
    DependencyType,
    ExceptionReason,
    ExecutionMode,
    OKRProgram,
    StandState,
    TaskStatus,
)
from synaps_programplan.montecarlo import simulate
from synaps_programplan.planner import SolveConfig, plan
from synaps_programplan.publish import attestation_error
from synaps_programplan.result import Claim, PlanResult, Severity, TaskPlan
from synaps_programplan.scenarios import run_scenarios
from synaps_programplan.second_model import SecondLook
from tests.conftest import START, dep, person, program, stand, task, uses

CONFIG = SolveConfig(time_limit_s=10)
ROOT = Path(__file__).resolve().parents[1]


def _published(prog: OKRProgram, config: SolveConfig = CONFIG) -> PlanResult:
    result = plan(prog, config)
    assert result.outcome.ok, result.outcome.detail
    assert attestation_error(prog, result) is None
    return result


def _row(task_id: str, start: date, finish: date, start_index: int, end_index: int) -> TaskPlan:
    return TaskPlan(
        task_id=task_id,
        project_id="p1",
        name=task_id,
        start=start,
        finish=finish,
        duration_wd=end_index - start_index,
        status=TaskStatus.PLANNED,
        is_milestone=False,
        start_index=start_index,
        end_index=end_index,
    )


# ---------- a stored plan becomes history or a base only through the gate ----------


def test_repair_and_replan_refuse_a_plan_the_gate_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    prog = program(
        [task("a", 5, demands=uses("st")), task("b", 5, demands=uses("st")), task("c", 3)],
        [dep("b", "c")],
        resources=[stand()],
    )
    accepted = _published(prog)
    program_path = tmp_path / "program.json"
    save_program(prog, program_path)
    # Both stand jobs put on the first week of a stand of capacity 1; the hashes left as they were.
    data = json.loads(accepted.model_dump_json())
    for row in data["tasks"]:
        if row["task_id"] in ("a", "b"):
            row.update(start="2026-10-05", finish="2026-10-09")
    edited = tmp_path / "edited.json"
    edited.write_text(json.dumps(data), encoding="utf-8")
    moves = tmp_path / "moves.json"
    moves.write_text(json.dumps({"moves": {"c": "2026-10-19"}}), encoding="utf-8")
    capsys.readouterr()
    repair = ["--status-date", "2026-10-12", "--out", str(tmp_path / "next.json")]
    repair += ["--out-program", str(tmp_path / "next_program.json"), "--time-limit", "5"]
    assert main(["repair", str(program_path), str(edited), *repair]) == 1
    assert '"error"' in capsys.readouterr().out
    assert not (tmp_path / "next.json").exists()
    assert not (tmp_path / "next_program.json").exists()
    replan = ["--moves", str(moves), "--out", str(tmp_path / "r1.json"), "--time-limit", "5"]
    assert main(["replan", str(program_path), str(edited), *replan]) == 1
    assert not (tmp_path / "r1.json").exists()
    forged = PlanResult.model_validate(data)
    with pytest.raises(ValueError, match="publish gate"):
        roll_forward(prog, forged, date(2026, 10, 12))
    with pytest.raises(ValueError, match="publish gate"):
        apply_moves(prog, forged, {"c": date(2026, 10, 19)})
    # Where plans are signed, an intact file nobody signed is refused as well.
    monkeypatch.setenv("SYNAPS_PROGRAMPLAN_PLAN_KEY", "desk-key")
    unsigned = tmp_path / "unsigned.json"
    unsigned.write_text(accepted.model_dump_json(), encoding="utf-8")
    capsys.readouterr()
    assert main(["repair", str(program_path), str(unsigned), *repair]) == 1
    assert "not signed" in capsys.readouterr().out
    assert main(["replan", str(program_path), str(unsigned), *replan]) == 1


def test_every_path_that_turns_a_stored_plan_into_new_dates_calls_the_gate() -> None:
    def calls(relative: str, name: str) -> set[str]:
        tree = ast.parse((ROOT / relative).read_text(encoding="utf-8"))
        function = next(
            node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == name
        )
        found: set[str] = set()
        for node in ast.walk(function):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                found.add(node.func.id)
        return found

    for relative, name in [
        ("src/synaps_programplan/cli.py", "cmd_repair"),
        ("src/synaps_programplan/cli.py", "cmd_replan"),
        ("src/synaps_programplan/disrupt.py", "roll_forward"),
        ("src/synaps_programplan/edits.py", "apply_moves"),
    ]:
        assert "attestation_error" in calls(relative, name), name


# ---------- a changeover holds the job's resources, as the kernel books it ----------


def _changeover_program(*, deadline: date | None = None, closed: str = "st") -> OKRProgram:
    """X (state B) Mon-Tue, then Y (state A); a changeover of 1 wd between the states.

    ``closed`` is unavailable on Wednesday 07.10.2026, the first day the changeover could take.
    """
    states = [
        StandState(id="sa", resource_id="st", code="A"),
        StandState(id="sb", resource_id="st", code="B"),
    ]
    changeovers = [
        Changeover(resource_id="st", from_state_id="sb", to_state_id="sa", duration_wd=1),
        Changeover(resource_id="st", from_state_id="sa", to_state_id="sb", duration_wd=1),
    ]
    x = task("X", 2, demands=uses("st"), stand_state_id="sb")
    y = task(
        "Y",
        2,
        demands=[Demand(resource_id="st", units=1), Demand(resource_id="ivanov", units=10)],
        stand_state_id="sa",
        deadline=deadline,
    )
    wednesday = date(2026, 10, 7)
    closure = CapacityException(
        resource_id=closed, start=wednesday, end=wednesday, reason=ExceptionReason.MAINTENANCE
    )
    return program(
        [x, y],
        [dep("X", "Y")],
        resources=[stand(), person("ivanov")],
        stand_states=states,
        changeovers=changeovers,
        capacity_exceptions=[closure],
    )


def test_a_changeover_is_not_put_on_a_day_its_stand_or_its_people_are_away() -> None:
    for closed in ("st", "ivanov"):
        prog = _changeover_program(closed=closed)
        # The left shift used to pull Y to Thursday, the changeover onto Wednesday: REJECTED.
        result = _published(prog)
        assert result.outcome.claim is Claim.OPTIMAL
        assert result.task("Y").start == date(2026, 10, 9), closed
        # The plan a drag to Thursday makes: the changeover would fall on Wednesday.
        moved = [
            _row("X", START, date(2026, 10, 6), 0, 2),
            _row("Y", date(2026, 10, 8), date(2026, 10, 9), 3, 5),
        ]
        found = [v for v in check_plan(prog, moved) if v.severity is Severity.HARD]
        assert [(v.code, v.resource_id, v.task_ids) for v in found] == [("CAPACITY_EXCEEDED", closed, ["Y"])]
        # A Friday deadline then has no plan, and the checker agrees with the proof.
        tight = _changeover_program(deadline=date(2026, 10, 9), closed=closed)
        assert plan(tight, CONFIG).outcome.claim is Claim.INFEASIBLE


def test_risk_books_the_changeover_of_a_job_like_the_kernel() -> None:
    prog = _changeover_program(closed="ivanov")
    accepted = _published(prog)
    quiet = simulate(prog, accepted, runs=3, seed=1, low_factor=1, high_factor=1)
    assert quiet.scheduled_runs == 3
    assert quiet.program_finish["p50"] == accepted.task("Y").finish


# ---------- verdicts ----------


def test_the_balance_variant_starts_work_before_approved_dates_only_as_far_as_its_cap_needs() -> None:
    # The approved plan runs a month later than the fastest plan: D used to be INFEASIBLE by proof
    # although plan A itself keeps D's finish cap.
    approved = {
        "A": BaselineDates(start=date(2026, 11, 2), finish=date(2026, 11, 6)),
        "B": BaselineDates(start=date(2026, 11, 9), finish=date(2026, 11, 13)),
    }
    prog = program(
        [task("A", 5), task("B", 5)], [dep("A", "B")], baseline=Baseline(id="bl", task_dates=approved)
    )
    plans = run_scenarios(prog, SolveConfig(time_limit_s=5))
    balance = plans.by_id("D")
    assert balance.outcome.ok, balance.outcome.detail
    cap = balance.metadata["finish_cap_index"]
    assert [(row.start_index, row.end_index) for row in balance.tasks] == [
        (cap - 10, cap - 5),
        (cap - 5, cap),
    ]
    assert balance.label == "D · Баланс (срок ≤ A+5%, мин. отклонений)"
    assert attestation_error(prog, balance) is None
    # Variant C has no cap and holds the approved dates.
    assert [row.shift_wd for row in plans.by_id("C").tasks] == [0, 0]


def test_a_stand_that_cannot_hold_the_approved_starts_lets_only_the_work_in_its_way_go_early() -> None:
    # X and Y are approved for one week on one stand, and both are due by its end.
    week = BaselineDates(start=date(2026, 11, 2), finish=date(2026, 11, 6))
    prog = program(
        [
            task("X", 5, demands=uses("st"), deadline=date(2026, 11, 6)),
            task("Y", 5, demands=uses("st"), deadline=date(2026, 11, 6)),
            task("Z", 5),
        ],
        resources=[stand()],
        baseline=Baseline(id="bl", task_dates=dict.fromkeys(("X", "Y", "Z"), week)),
    )
    stable = run_scenarios(prog, SolveConfig(time_limit_s=5)).by_id("C")
    assert stable.outcome.claim is Claim.OPTIMAL
    assert stable.metadata["starts_held"] == {"held": False, "claim": "INFEASIBLE"}
    assert stable.label == "C · Стабильность (мин. опозданий; раньше утверждённого — можно)"
    assert sorted(row.shift_wd or 0 for row in stable.tasks) == [-5, 0, 0]
    assert stable.task("Z").shift_wd == 0


def test_windows_raised_between_passes_prove_no_optimum(monkeypatch: pytest.MonkeyPatch) -> None:
    # Without the link the shortest jobs go first, so the windows mode has to raise B's window,
    # and the second solve is optimal only for that raised window: 25 against the true 24.
    jobs = [
        task("A", 10, "p1", demands=uses("st")),
        task("B", 1, "p2", demands=uses("st")),
        task("C", 1, "p3", demands=uses("st")),
    ]
    prog = program(jobs, [dep("A", "B")], resources=[stand()])
    native = _published(prog)
    assert native.outcome.claim is Claim.OPTIMAL
    config = SolveConfig(time_limit_s=10, edge_mode="windows")
    # The second model has the link: it finds the better plan, and its proof is the only one.
    windows = _published(prog, config)
    assert windows.metadata["iterations"] > 1
    assert (windows.outcome.claim, windows.outcome.proofs) == (Claim.OPTIMAL, 1)
    assert windows.metadata["second_look"]["plan"] == "better"
    assert windows.metadata["objective"]["value"] == native.metadata["objective"]["value"]
    # Without it nothing is proven, whatever the solver says of its raised windows.
    monkeypatch.setattr(planner, "second_look", lambda *args, **settings: SecondLook())
    alone = _published(prog, config).outcome
    assert (alone.claim, alone.solver_status, alone.proofs) == (Claim.FEASIBLE, "optimal", 0)
    assert alone.gap is None


def test_work_started_on_a_day_off_keeps_its_actual_start() -> None:
    # Saturday: a working day in the source plan's calendar, not in the program's.
    started = task("A", 5, status=TaskStatus.IN_PROGRESS, actual_start=date(2026, 10, 3), remaining_wd=3)
    prog = program([started, task("B", 2)], [dep("A", "B")])
    result = _published(prog)
    assert result.task("A").start == date(2026, 10, 3)
    assert result.task("B").start == date(2026, 10, 8)


def test_a_program_with_all_its_work_finished_is_an_input_error(tmp_path: Path) -> None:
    done = task(
        "A", 3, status=TaskStatus.DONE, actual_start=date(2026, 9, 28), actual_finish=date(2026, 9, 30)
    )
    prog = program([done])
    with pytest.raises(ValueError, match="nothing left to plan"):
        plan(prog, CONFIG)
    path = tmp_path / "program.json"
    save_program(prog, path)
    assert main(["solve", str(path), "--out", str(tmp_path / "plan.json")]) == 2


def test_actual_dates_after_the_status_date_are_an_input_error() -> None:
    with pytest.raises(ValueError, match="after the status date"):
        program([task("A", 3, status=TaskStatus.IN_PROGRESS, actual_start=date(2026, 10, 19))])
    with pytest.raises(ValueError, match="after the status date"):
        program(
            [
                task(
                    "A",
                    3,
                    status=TaskStatus.DONE,
                    actual_start=date(2026, 10, 1),
                    actual_finish=date(2026, 10, 7),
                )
            ]
        )
    with pytest.raises(ValueError, match="before actual_start"):
        task("A", 3, status=TaskStatus.DONE, actual_start=date(2026, 9, 30), actual_finish=date(2026, 9, 28))


# ---------- figures ----------


def test_lateness_counts_from_the_planned_date_when_a_deadline_is_also_set() -> None:
    # Two equal milestones five working days past their planned date; one also has a later deadline.
    jobs = [
        task("A", 10, "p1"),
        task("M", 0, "p1", due_date=date(2026, 10, 9), deadline=date(2026, 10, 30)),
        task("A2", 10, "p2"),
        task("M2", 0, "p2", due_date=date(2026, 10, 9)),
    ]
    prog = program(jobs, [dep("A", "M"), dep("A2", "M2")])
    result = _published(prog, SolveConfig(time_limit_s=10, objective="due"))
    assert result.kpi is not None
    assert (result.kpi.late_count, result.kpi.tardiness_wd) == (2, 10)
    milestone = next(item for item in result.kpi.milestones if item.task_id == "M")
    assert (milestone.target, milestone.hard, milestone.lateness_wd) == (date(2026, 10, 9), False, 5)
    risk = simulate(prog, result, runs=5, seed=1, low_factor=1, high_factor=1)
    row = next(item for item in risk.milestone_risk if item.task_id == "M")
    assert (row.target, row.hard, row.on_time_share) == (date(2026, 10, 9), False, 0.0)


def test_the_dates_of_an_okr_count_for_its_last_task_and_for_risk() -> None:
    # The OKR is planned to finish on 16.10 and must finish by 30.10; the plan takes until 30.10.
    data = program([task("A", 10), task("B", 10), task("M", 0)], [dep("A", "B"), dep("B", "M")]).model_dump()
    data["projects"][0].update(due_date=date(2026, 10, 16), deadline=date(2026, 10, 30))
    prog = OKRProgram.model_validate(data)
    result = _published(prog, SolveConfig(time_limit_s=10, objective="due"))
    assert result.kpi is not None
    assert (result.kpi.late_count, result.kpi.tardiness_wd) == (1, 10)
    late = [v for v in result.violations if v.code == "DUE_MISSED"]
    assert [(v.severity, v.task_ids, v.details["late_wd"]) for v in late] == [(Severity.KPI, ["M"], 10)]
    risk = simulate(prog, result, runs=200, seed=7)
    # The OKR deadline is the only directive date: there was no share at all before.
    assert risk.deadlines_met_share is not None and risk.deadlines_met_share < 0.5


def test_risk_holds_a_stability_plan_to_its_approved_starts() -> None:
    approved = {
        "A": BaselineDates(start=date(2026, 11, 2), finish=date(2026, 11, 6)),
        "M": BaselineDates(start=date(2026, 11, 6), finish=date(2026, 11, 6)),
    }
    prog = program(
        [task("A", 5), task("M", 0)], [dep("A", "M")], baseline=Baseline(id="bl", task_dates=approved)
    )
    stable = _published(prog, SolveConfig(time_limit_s=10, objective="stability"))
    assert stable.task("A").start == date(2026, 11, 2)
    quiet = simulate(prog, stable, runs=3, seed=1, low_factor=1, high_factor=1)
    assert quiet.program_finish["p50"] == date(2026, 11, 6)


def test_two_demands_of_one_mode_on_one_resource_add_up() -> None:
    both = [Demand(resource_id="st", units=1), Demand(resource_id="st", units=1)]
    modes = [
        ExecutionMode(code="M1", duration_wd=2, demands=both),
        ExecutionMode(code="M2", duration_wd=9, demands=[Demand(resource_id="st", units=2)]),
    ]
    prog = program(
        [task("X", 2, modes=modes), task("Y", 3, demands=uses("st"))], resources=[stand(capacity=2)]
    )
    assert next(way for way in compile_program(prog).ways["X"] if way.code == "M1").books == {"res:st": 2}
    result = _published(prog)
    x, y = result.task("X"), result.task("Y")
    assert x.finish < y.start or y.finish < x.start


# ---------- reasons ----------


def test_a_counterfactual_is_solved_with_the_objective_and_levers_of_its_plan() -> None:
    approved = {
        "A": BaselineDates(start=START, finish=date(2026, 10, 9)),
        "B": BaselineDates(start=START, finish=date(2026, 10, 9)),
        "C": BaselineDates(start=date(2026, 11, 2), finish=date(2026, 11, 4)),
    }
    prog = program(
        [task("A", 5, demands=uses("st")), task("B", 5, demands=uses("st")), task("C", 3)],
        resources=[stand()],
        baseline=Baseline(id="bl", task_dates=approved),
    )
    stable = _published(prog, SolveConfig(time_limit_s=10, objective="stability"))
    moved = next(row for row in stable.tasks if row.shift_wd)
    # The finish objective would pull C a month earlier: a "-13 wd" that has nothing to do with A.
    found = counterfactual(prog, stable, moved.task_id)
    assert found["feasible"] and found["program_finish_delta_wd"] == 0


def test_the_witness_suggests_the_earliest_date_a_deadline_can_move_to() -> None:
    # D needs the stand for 5 wd by 07.10: impossible. Moved to 09.10 it fits, if D goes first.
    jobs = [
        task("X", 10, "p1", demands=uses("st")),
        task("Y", 30, "p1"),
        task("D", 5, "p2", demands=uses("st"), deadline=date(2026, 10, 7)),
    ]
    prog = program(jobs, [dep("X", "Y")], resources=[stand()])
    witness = infeasibility_witness(prog, time_limit_s=5)
    assert [(item["ref"], item["achievable_date"], item["relax_by_wd"]) for item in witness["witness"]] == [
        ("D", "2026-10-09", 2)
    ]


def test_a_link_from_started_work_counts_from_its_actual_start_in_reasons_and_float() -> None:
    # A started three working days before the status date; B may start 5 wd after A started.
    started = task("A", 10, status=TaskStatus.IN_PROGRESS, actual_start=date(2026, 9, 30), remaining_wd=7)
    pinned = task("C", 5, demands=uses("st"), pinned=True)
    approved = {
        "B": BaselineDates(start=START, finish=START),
        "C": BaselineDates(start=START, finish=date(2026, 10, 9)),
    }
    prog = program(
        [started, task("B", 1, demands=uses("st")), pinned],
        [dep("A", "B", "SS", 5)],
        resources=[stand()],
        baseline=Baseline(id="bl", task_dates=approved),
    )
    result = _published(prog)
    reasons = {item.task_id: item for item in explain(prog, result)}
    # The link only asks for Wednesday; the stand, busy with C all week, holds B to Monday.
    assert reasons["B"].cause_code == "RESOURCE_BUSY"
    assert reasons["B"].fact is not None and reasons["B"].fact.blocker_task_id == "C"
    # Float: the same link drives the end of a short programme. B is critical there.
    short = program(
        [
            task("A", 5, status=TaskStatus.IN_PROGRESS, actual_start=date(2026, 9, 30), remaining_wd=2),
            task("B", 1),
        ],
        [dep("A", "B", "SS", 5)],
    )
    last = _published(short).task("B")
    assert (last.start_index, last.critical, last.total_float_wd) == (2, True, 0)


# ---------- the analysis before the solve ----------


def test_the_pre_solve_analysis_counts_links_from_finished_work() -> None:
    finished = task(
        "A", 3, status=TaskStatus.DONE, actual_start=date(2026, 9, 30), actual_finish=date(2026, 10, 2)
    )
    link = Dependency(src_task_id="A", dst_task_id="B", type=DependencyType.FS, lag_wd=10)
    prog = program([finished, task("B", 3, deadline=date(2026, 10, 8))], [link])
    assert ConflictKind.DEADLINE_IMPOSSIBLE in {conflict.kind for conflict in analyze(prog).conflicts}
    assert assess(prog).program.check(7).verdict is Verdict.FAIL
    assert plan(prog, CONFIG).outcome.claim is Claim.INFEASIBLE


def test_rolling_forward_settles_the_percent_complete_of_imported_work() -> None:
    # MS Project and Primavera store 0 % on work not started; it used to block every roll forward.
    prog = program([task("A", 3, percent_complete=0), task("B", 5, percent_complete=0)], [dep("A", "B")])
    accepted = _published(prog)
    rolled = roll_forward(prog, accepted, date(2026, 10, 12))
    a, b = rolled.task("A"), rolled.task("B")
    assert (a.status, a.percent_complete) == (TaskStatus.DONE, 100)
    assert (b.status, b.percent_complete, b.remaining_wd) == (TaskStatus.IN_PROGRESS, None, 3)
    assert b.progress_percent() == 40
    assert plan(rolled, CONFIG).outcome.ok


# ---------- the label of the resource variant ----------


def test_the_resource_variant_says_which_reserve_it_kept() -> None:
    from synaps_programplan.scenarios import run_scenarios

    def using(task_id: str, okr: str, *names: str) -> Any:
        return task(task_id, 2, project=okr, demands=[Demand(resource_id=name, units=1) for name in names])

    # Two OKRs share a stand of one unit and a crew of ten.
    prog = program(
        [using("a", "p1", "s1", "crew"), using("b", "p2", "s1", "crew")],
        resources=[stand("s1"), stand("crew", capacity=10)],
    )
    found = run_scenarios(prog, SolveConfig(time_limit_s=5))
    variant = next(item for item in found.plans if item.scenario_id == "B")
    # One unit cannot be cut by a fifth: the label speaks of resources of two units or more.
    assert "резерв от 20% на общих ресурсах от 2 ед." in variant.label
    assert variant.metadata["capacity_reserve_units"] == {"crew": 2, "s1": 0}
    assert variant.metadata["capacity_reserve_share"] == round(2 / 11, 3)
