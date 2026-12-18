"""Precision of the schedule-risk figures and of the infeasibility-witness wording.

Every draw ranked, intervals, started work, defaults; the witness is one minimal set, not the cause.
"""

from __future__ import annotations

import inspect
import random
import re
from datetime import date, timedelta
from fractions import Fraction
from itertools import accumulate
from math import comb

import pytest

from synaps_programplan.cli import build_parser
from synaps_programplan.explanations import _witness_text
from synaps_programplan.model import OKRProgram, RiskDriver, TaskStatus
from synaps_programplan.montecarlo import (
    BEYOND_HORIZON,
    DEFAULT_RUNS,
    _bounds,
    _order_ranks,
    _runs_needed,
    simulate,
)
from synaps_programplan.planner import SolveConfig, plan
from synaps_programplan.report import report_data
from synaps_programplan.result import PlanResult
from tests.conftest import START, dep, program, task

_INTERVAL = re.compile(r"^P80 — \d\d\.\d\d\.\d{4} \(95% ДИ \d\d\.\d\d\.\d{4}–\d\d\.\d\d\.\d{4}\)$")


def _exact_ranks(n: int, p: Fraction) -> tuple[int, int, Fraction]:
    # Exact rational arithmetic: below[j] = P(Bin(n, p) < j).
    pmf = [comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(n + 1)]
    below = list(accumulate(pmf, initial=Fraction(0)))
    half = Fraction(1, 40)
    first = max(j for j in range(1, n + 1) if below[j] <= half)
    last = min(k for k in range(1, n + 1) if 1 - below[k] <= half)
    return first, last, below[last] - below[first]


@pytest.mark.parametrize(("n", "p"), [(40, "1/2"), (60, "4/5"), (200, "4/5"), (200, "9/10"), (1000, "4/5")])
def test_interval_ranks_are_the_equal_tailed_binomial_ranks(n: int, p: str) -> None:
    first, last, coverage = _exact_ranks(n, Fraction(p))
    found = _order_ranks(n, float(Fraction(p)))
    assert found is not None
    assert found[:2] == (first, last)
    assert found[2] == pytest.approx(float(coverage), abs=1e-9)
    assert found[2] >= 0.95


def test_too_few_draws_say_how_many_an_interval_needs() -> None:
    # The widest pair (1, n) covers 1 - p**n - (1 - p)**n: 29 draws for P90, 14 for P80, 6 for P50.
    assert (_runs_needed(0.5), _runs_needed(0.8), _runs_needed(0.9)) == (6, 14, 29)
    assert _order_ranks(28, 0.9) is None and _order_ranks(29, 0.9) is not None
    assert _order_ranks(5, 0.5) is None
    smallest = _order_ranks(6, 0.5)
    assert smallest is not None and smallest[:2] == (1, 6) and smallest[2] == pytest.approx(0.96875)
    prog = program([task("a", 10), task("m", 0)], [dep("a", "m")])
    accepted = plan(prog, SolveConfig(time_limit_s=5))
    risk = simulate(prog, accepted, runs=20, seed=1, rank_drivers=False)
    p90 = risk.quantiles["p90"]
    assert p90.coverage is None and p90.runs_needed == 29
    assert p90.text.endswith("(95% ДИ не построить: нужно не меньше 29 выборок)")
    assert risk.quantiles["p50"].coverage is not None
    assert any("нужно не меньше 29" in line for line in risk.warnings)


def test_the_interval_covers_the_true_quantile_of_a_known_law() -> None:
    # Integers 0..99 with equal weight: the true P80 is 79. Ties do not hurt the bound.
    rng = random.Random(11)
    first, last, _ = _order_ranks(200, 0.8) or (0, 0, 0.0)
    trials = 600
    hits = 0
    for _ in range(trials):
        ordered = sorted(rng.randrange(100) for _ in range(200))
        hits += ordered[first - 1] <= 79 <= ordered[last - 1]
    assert hits / trials >= 0.93


def _chain(weeks: int) -> tuple[OKRProgram, PlanResult]:
    tasks = [task(f"t{i}", 10) for i in range(10)]
    tasks += [task("M", 0, due_date=date(2027, 3, 1)), task("E", 0, due_date=date(2026, 11, 2))]
    deps = [dep(f"t{i}", f"t{i + 1}") for i in range(9)] + [dep("t9", "M"), dep("t2", "E")]
    base = program(tasks, deps)
    # A horizon that ends on the Friday of the given week; rebuilt through validation.
    head = base.program.model_dump() | {"horizon_end": START + timedelta(days=7 * weeks - 3)}
    prog = OKRProgram.model_validate(base.model_dump() | {"program": head})
    accepted = plan(prog, SolveConfig(time_limit_s=5))
    assert accepted.outcome.ok
    return prog, accepted


def test_quantiles_rank_every_draw_and_say_when_they_pass_the_horizon() -> None:
    wide = simulate(*_chain(40), runs=400, seed=1, rank_drivers=False)
    tight = simulate(*_chain(23), runs=400, seed=1, rank_drivers=False)
    assert wide.scheduled_runs == 400 and wide.dropped_runs == {"horizon": 0, "max_lag": 0}
    dropped = tight.dropped_runs["horizon"]
    assert dropped == 400 - tight.scheduled_runs and 40 < dropped < 80 and tight.dropped_runs["max_lag"] == 0
    # The kept draws are the earliest ones, so a quantile among them is the wide-horizon one.
    assert tight.program_finish["p50"] == wide.program_finish["p50"]
    assert tight.program_finish["p80"] == wide.program_finish["p80"]
    p90 = tight.quantiles["p90"]
    assert tight.program_finish["p90"] is None and p90.beyond and p90.label == BEYOND_HORIZON
    assert p90.text.startswith(f"P90 — {BEYOND_HORIZON} (95% ДИ ") and p90.high_beyond
    shown = tight.as_dict()
    assert shown["program_finish"]["p90"] is None  # type: ignore[index]
    assert shown["program_finish_quantiles"]["p90"]["beyond"] is True  # type: ignore[index]
    assert shown["dropped_runs"] == {"horizon": dropped, "max_lag": 0}
    assert any(line.startswith(f"{dropped} из 400 выборок не уложились") for line in tight.warnings)
    assert any("по 348 уложившимся выборкам из 400" in line for line in tight.warnings)
    late = {item.task_id: item for item in tight.milestone_risk}
    assert late["M"].beyond_runs == dropped and late["M"].p80 == wide.program_finish["p80"]
    # An early milestone is placed before any draw runs out of horizon: its dates are exact.
    early = next(item for item in wide.milestone_risk if item.task_id == "E")
    assert late["E"].beyond_runs == 0
    assert (late["E"].p50, late["E"].p90, late["E"].on_time_share) == (
        early.p50,
        early.p90,
        early.on_time_share,
    )
    # A horizon that holds only a fifth of the draws leaves no dated quantile.
    starved = simulate(*_chain(21), runs=400, seed=1, rank_drivers=False)
    assert starved.scheduled_runs < 120
    assert all(item.beyond for item in starved.quantiles.values())
    assert set(starved.program_finish.values()) == {None}


def test_started_successor_keeps_the_plan_dates_without_noise() -> None:
    # Out-of-sequence progress: b started before a finished. The compiler treats the
    # start of started work as history, so the link no longer binds b.
    a = task("a", 30, status=TaskStatus.IN_PROGRESS, actual_start=date(2026, 9, 28), remaining_wd=25)
    b = task("b", 10, status=TaskStatus.IN_PROGRESS, actual_start=date(2026, 10, 1), remaining_wd=8)
    prog = program([a, b, task("mb", 0), task("ma", 0)], [dep("a", "b"), dep("b", "mb"), dep("a", "ma")])
    accepted = plan(prog, SolveConfig(time_limit_s=5))
    assert accepted.outcome.ok and accepted.kpi is not None
    risk = simulate(prog, accepted, runs=3, seed=1, low_factor=1, high_factor=1, rank_drivers=False)
    for item in risk.milestone_risk:
        assert item.p50 == item.p90 == accepted.task(item.task_id).finish
    assert risk.program_finish["p50"] == accepted.kpi.program_finish


def test_a_link_from_the_start_of_started_work_counts_from_its_actual_start() -> None:
    # a started ten working days before the status date: c may start 12 days after that.
    a = task("a", 30, status=TaskStatus.IN_PROGRESS, actual_start=date(2026, 9, 21), remaining_wd=20)
    prog = program(
        [a, task("c", 5), task("m", 0)], [dep("a", "c", "SS", lag=12, max_lag_wd=13), dep("c", "m")]
    )
    accepted = plan(prog, SolveConfig(time_limit_s=5))
    assert accepted.outcome.ok and accepted.task("c").start == date(2026, 10, 7)
    risk = simulate(prog, accepted, runs=3, seed=1, low_factor=1, high_factor=1, rank_drivers=False)
    assert risk.scheduled_runs == 3
    milestone = next(item for item in risk.milestone_risk if item.task_id == "m")
    assert milestone.p50 == accepted.task("m").finish == date(2026, 10, 13)


def test_triangular_bounds_round_outwards() -> None:
    assert _bounds(3, 0.8, 1.5) == (2, 5)  # round(4.5) would give 4: a factor of 1.33, not 1.5
    assert _bounds(10, 0.8, 1.1) == (8, 11)  # 10 * 1.1 is 11.000000000000002 in binary
    assert _bounds(1, 0.8, 1.5) == (1, 2)
    assert _bounds(7, 1, 1) == (7, 7)
    prog = program([task("a", 3)])
    accepted = plan(prog, SolveConfig(time_limit_s=5))
    with pytest.raises(ValueError, match="low_factor"):
        simulate(prog, accepted, runs=2, low_factor=1.2)


def _two_drivers() -> tuple[OKRProgram, PlanResult]:
    prog = program(
        [task("a", 10), task("b", 10), task("m", 0, deadline=date(2026, 10, 30))],
        [dep("a", "b"), dep("b", "m")],
        risk_drivers=[
            RiskDriver(id="R1", name="retest", probability=0.6, low=1.5, mode=2.0, high=2.5, task_ids=["b"]),
            RiskDriver(id="R0", name="noise", probability=0.5, low=1.0, mode=1.0, high=1.01, task_ids=["a"]),
        ],
    )
    accepted = plan(prog, SolveConfig(time_limit_s=5))
    assert accepted.outcome.ok
    return prog, accepted


def test_driver_gain_carries_a_paired_interval_and_a_verdict() -> None:
    prog, accepted = _two_drivers()
    # Fixed durations: the noise driver (factor at most 1.01 on 10 days) never changes a day.
    risk = simulate(prog, accepted, runs=200, seed=4, low_factor=1, high_factor=1)
    top, noise = risk.drivers
    assert top.driver_id == "R1" and top.p80_gain_wd >= 5
    assert top.gain_low_wd is not None and top.gain_high_wd is not None
    assert 0 < top.gain_low_wd <= top.p80_gain_wd <= top.gain_high_wd
    assert top.distinguishable is True and "отличим от нуля" in top.gain_text
    assert (noise.p80_gain_wd, noise.gain_low_wd, noise.gain_high_wd) == (0, 0, 0)
    assert noise.distinguishable is False and "не отличим от нуля" in noise.gain_text
    shown = risk.as_dict()["drivers"][0]  # type: ignore[index]
    assert shown["p80_gain_ci95"] == [top.gain_low_wd, top.gain_high_wd] and shown["distinguishable"] is True
    # Same seed, same draws, same resamples.
    again = simulate(prog, accepted, runs=200, seed=4, low_factor=1, high_factor=1)
    assert again.as_dict() == risk.as_dict()


def test_risk_json_and_report_data_show_each_quantile_with_its_interval() -> None:
    prog, accepted = _two_drivers()
    risk = simulate(prog, accepted, runs=300, seed=2)
    quantiles = risk.as_dict()["program_finish_quantiles"]
    texts = {key: item["text"] for key, item in quantiles.items()}  # type: ignore[attr-defined]
    assert list(texts) == ["p50", "p80", "p90"]
    assert _INTERVAL.match(texts["p80"]), texts["p80"]
    ci = risk.as_dict()["program_finish_quantiles"]["p80"]["ci95"]  # type: ignore[index]
    assert ci["ranks"] == [226, 254] and ci["coverage"] >= 0.95
    assert risk.quantiles["p80"].low <= risk.program_finish["p80"] <= risk.quantiles["p80"].high  # type: ignore[operator]
    data = report_data(prog, [accepted], risk=risk)
    assert data["risk"]["program_finish_quantiles"]["p80"]["text"] == texts["p80"]
    assert data["risk"]["milestone_risk"][0]["quantiles"]["p80"]["ci95"]["ranks"] == [226, 254]


def test_a_risk_estimate_takes_a_thousand_draws_unless_told_otherwise() -> None:
    parser = build_parser()
    assert DEFAULT_RUNS == 1000
    assert parser.parse_args(["risk", "program.json", "plan.json"]).runs == DEFAULT_RUNS
    assert parser.parse_args(["demo"]).risk_runs == DEFAULT_RUNS
    assert inspect.signature(simulate).parameters["runs"].default == DEFAULT_RUNS
    # The risk section of the report and the workbench stays opt-in, as it was.
    assert parser.parse_args(["report", "program.json", "plan.json", "--out", "r.html"]).risk_runs == 0
    assert parser.parse_args(["serve", "program.json", "plan.json"]).risk_runs == 0


def _requirement(ref: str, alone: bool | None) -> dict[str, object]:
    item: dict[str, object] = {"kind": "deadline", "ref": ref, "text": f"срок {ref}"}
    if alone is not None:
        item["alone_sufficient"] = alone
    return item


def test_witness_text_names_one_minimal_set_not_the_cause() -> None:
    # Relaxing one requirement of the set was checked to be enough: no caveat.
    assert _witness_text([_requirement("A", True), _requirement("B", True)]) == (
        "Требования, которые нельзя выполнить вместе: срок A; срок B. "
        "Это один минимальный набор несовместимых требований. Достаточно ослабить любое из них"
    )
    # Relaxing any one alone leaves no plan: another set blocks it as well.
    both = _witness_text([_requirement("A", False), _requirement("B", False)])
    assert "у программы есть и другие, и ослабления только этого набора может не хватить" in both
    assert both.endswith("Ослабления любого одного из них недостаточно: план всё равно не строится")
    assert "нужно ослабить весь набор" not in both
    assert _witness_text([_requirement("A", False)]) == (
        "Требование, из-за которого план не строится: срок A. "
        "Это один минимальный набор несовместимых требований, у программы есть и другие. "
        "Снять только это требование недостаточно: план всё равно не строится"
    )
    # Not checked: say that the set need not be the only one.
    unchecked = _witness_text([_requirement("F", None)])
    assert unchecked.endswith(
        "не обязательно единственный: если ослабить только его, план может не строиться и дальше"
    )
    # A probe that did not finish: the set is not claimed to be minimal.
    partial = _witness_text([_requirement("A", False), _requirement("B", False)], minimal=False)
    assert "Это один набор несовместимых требований" in partial and "минимальный набор" not in partial
    assert "Набор может быть не минимальным" in partial
