"""Schedule risk on one accepted plan (plan T3.5, requirement F3).

Durations of not-yet-started work are drawn from a triangular law; named risk
drivers (``OKRProgram.risk_drivers``, AACE 57R-09 style) occur with their
probability and multiply the duration of their tasks by a triangular factor.
The bounds of a task of ``d`` planned days are ``floor(d * low_factor)`` (at
least one day) and ``ceil(d * high_factor)``: rounding outwards keeps the
spread the factors ask for on short work (``d = 3``, ``high_factor = 1.5``
gives 5 days, where rounding to nearest would give 4, a factor of 1.33).
Each draw is scheduled by a serial generation scheme: the accepted plan fixes
the tie-break order, precedence, start windows and the named resources of that
plan are respected, and the plan is not re-optimised. A task with execution
modes keeps the mode the plan chose: its duration is the centre of the draw and
its demand is what the scheme books. A stand with a changeover matrix runs one
job at a time and keeps the changeover gap between neighbours in different
states, as the kernel and the checker do. Milestones stay at duration 0,
finished work does not move. Links to and from history follow the compiler's
rule (``compile_program``): a link into finished work, or into the start of
started work, is history and binds nothing; a link from a fixed anchor
(finished work, or the start of started work) is already part of the
successor's start window, so only its maximum lag is checked here. With every
factor at 1 and no driver the scheme reproduces the dates of the plan.

P50/P80/P90 are sample quantiles of that scheme over all requested draws, for the
program, for the last work of each OKR and for each milestone; ``on_time_share``
is a sample frequency; neither is a proved probability. Every
hard link keeps its type and minimum lag. The scheme cannot finish a draw in
two cases: work does not fit before the planning horizon ends, or the earliest
feasible start breaks a maximum lag (the scheme does not re-optimise to repair
it). Such a draw is dropped from the schedule but not from the ranking: it
counts as later than every kept draw, and a quantile whose rank falls among
dropped draws has no date ("за горизонтом планирования"). Work the scheme
placed before it ran out of horizon keeps its date, which a longer horizon
would not change; the rest of that draw, and every date of a draw that breaks a
maximum lag, counts as later than every kept draw. The result says how many
draws were dropped and why.

Each quantile carries a distribution-free confidence interval from order
statistics (``_order_ranks``): it measures the error of a finite sample of the
scheme, not the error of the model. Drivers that share a ``group`` use one
common random number for occurrence, so a rarer driver in the group occurs
only together with the more probable ones. A task's criticality index is the
share of kept draws in which it has no float by the rule that marks critical
work in the plan: network links plus resource links of that draw (work that
starts exactly when the same resource, or the same stand after its changeover,
is released), measured against the draw's finish and the hard end bounds; a
dropped draw has no complete schedule, so it has no float either. Driver
ranking re-runs the same draws (common random numbers) with one driver
switched off and reports how many working days the P80 program finish gains,
with a paired bootstrap interval (``_gain_intervals``).

A serial schedule is not monotone. Switching a driver off shortens work, and
shorter work can hand a resource to a different successor first, so a few draws
finish later without the driver (on the demo plan A, 3 of 2000 draws for
R-SUPPLY and 9 for R-DOC). A gain is a difference of two P80 values, not a sum
of per-draw savings, and a small negative gain can be such an anomaly rather
than a driver that helps.
"""

from __future__ import annotations

import bisect
import math
import operator
import random
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from typing import Any

from synaps_programplan.calendar import WorkdayAxis
from synaps_programplan.compiler import Compiled, anchor_is_end_dst, anchor_is_end_src, compile_program
from synaps_programplan.cpm import cpm
from synaps_programplan.kpi import lateness_targets
from synaps_programplan.levers import adjustments_of
from synaps_programplan.model import (
    Dependency,
    OKRProgram,
    RiskDriver,
    Task,
    TaskStatus,
    anchor_offset,
    counted_links,
)
from synaps_programplan.result import PlanResult, TaskPlan

# Draws per analysis unless the caller says otherwise. On the demo plan A the
# P80 program finish moves from seed to seed by about 12 working days (one
# standard deviation) at 40 draws, where the top driver is wrong in 4 of 30
# seeds, and by about 3 at 1000 draws. One draw costs about a millisecond.
DEFAULT_RUNS = 1000
CONFIDENCE = 0.95
# Paired bootstrap resamples behind the interval of a driver's gain.
_RESAMPLES = 1000
# Guards floor/ceil and quantile ranks against binary noise (10 * 1.1 = 11.000000000000002).
_EPS = 1e-9
_LEVELS = (("p50", 0.5), ("p80", 0.8), ("p90", 0.9))
_DROP_REASONS = ("horizon", "max_lag")
BEYOND_HORIZON = "за горизонтом планирования"

_NOTE = (
    "Квантили и доли — выборка последовательного расписания при треугольных длительностях "
    "и драйверах риска на порядке принятого плана. Это не доказанная вероятность и не новый "
    "оптимизированный план. Квантили считаются по всем выборкам: выборка, которая не уложилась "
    "в горизонт планирования или нарушила максимальный лаг, считается позже всех уложившихся. "
    "95% ДИ — интервал между порядковыми статистиками выборки, без предположений о распределении: "
    "он показывает погрешность конечного числа выборок, а не ошибку модели."
)


def _day(value: date | None) -> str | None:
    return value.isoformat() if value else None


def _shown(value: date | None, beyond: bool, label: str) -> str:
    if beyond:
        return label
    return f"{value:%d.%m.%Y}" if value else "нет данных"


@dataclass(frozen=True)
class Quantile:
    """A sample quantile of finish dates with its distribution-free confidence interval.

    ``value`` is ``None`` with ``beyond`` set when the rank of the quantile falls
    among dropped draws; ``low``/``high`` likewise. ``coverage`` is
    ``P(j <= Bin(n, p) < k)`` for the ranks ``(j, k)`` of the interval and is
    ``None`` when no pair of ranks reaches the confidence level, in which case
    ``runs_needed`` is the smallest number of draws that would.
    """

    level: float
    value: date | None
    beyond: bool = False
    low: date | None = None
    high: date | None = None
    low_beyond: bool = False
    high_beyond: bool = False
    coverage: float | None = None
    ranks: tuple[int, int] | None = None
    runs_needed: int | None = None
    label: str = BEYOND_HORIZON

    @property
    def name(self) -> str:
        return f"P{round(self.level * 100)}"

    @property
    def text(self) -> str:
        """``P80 — 23.05.2029 (95% ДИ 10.05.2029–05.06.2029)``."""
        head = f"{self.name} — {_shown(self.value, self.beyond, self.label)}"
        if self.value is None and not self.beyond:
            return head
        percent = round(CONFIDENCE * 100)
        if self.coverage is None:
            return f"{head} ({percent}% ДИ не построить: нужно не меньше {self.runs_needed} выборок)"
        if self.low_beyond:
            return head
        low = _shown(self.low, False, self.label)
        high = _shown(self.high, self.high_beyond, self.label)
        return f"{head} ({percent}% ДИ {low}{' – ' if self.high_beyond else '–'}{high})"

    def as_dict(self) -> dict[str, object]:
        return {
            "date": _day(self.value),
            "beyond": self.beyond,
            "ci95": {
                "low": _day(self.low),
                "high": _day(self.high),
                "low_beyond": self.low_beyond,
                "high_beyond": self.high_beyond,
                "coverage": None if self.coverage is None else round(self.coverage, 4),
                "ranks": list(self.ranks) if self.ranks else None,
                "runs_needed": self.runs_needed,
            },
            "label": self.label,
            "text": self.text,
        }


@dataclass(frozen=True, kw_only=True)
class _DateRisk:
    """The day of one result over the draws, against the date it is held to."""

    name: str
    target: date | None
    hard: bool
    on_time_share: float | None  # None without a date to be on time for
    quantiles: dict[str, Quantile]
    samples: int
    # Draws in which the result counts as later than every kept draw.
    beyond_runs: int

    @property
    def p50(self) -> date | None:
        return self.quantiles["p50"].value

    @property
    def p80(self) -> date | None:
        return self.quantiles["p80"].value

    @property
    def p90(self) -> date | None:
        return self.quantiles["p90"].value

    def as_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "p50": _day(self.p50),
            "p80": _day(self.p80),
            "p90": _day(self.p90),
            "samples": self.samples,
            "beyond_runs": self.beyond_runs,
            "target": _day(self.target),
            "hard": self.hard,
            "on_time_share": self.on_time_share,
            "quantiles": {key: item.as_dict() for key, item in self.quantiles.items()},
        }


@dataclass(frozen=True, kw_only=True)
class MilestoneRisk(_DateRisk):
    """A milestone still to come, against its own date or that of the OKR it can end."""

    task_id: str

    def as_dict(self) -> dict[str, object]:
        return {"task_id": self.task_id, **super().as_dict()}


@dataclass(frozen=True, kw_only=True)
class OkrRisk(_DateRisk):
    """The last work of an OKR, whichever it is in a draw, against the date the OKR is promised for."""

    project_id: str

    def as_dict(self) -> dict[str, object]:
        return {"project_id": self.project_id, **super().as_dict()}


@dataclass(frozen=True)
class DriverImpact:
    driver_id: str
    name: str
    probability: float
    occurred_share: float
    p80_without: date | None
    p80_gain_wd: int
    tasks: int
    # Paired bootstrap 95% interval of the gain, working days (see ``_gain_intervals``).
    gain_low_wd: int | None = None
    gain_high_wd: int | None = None
    # The P80 without the driver falls among dropped draws: the gain cannot be measured.
    p80_without_beyond: bool = False
    # The P80 with every driver falls among dropped draws: the gain is a lower bound.
    gain_at_least: bool = False

    @property
    def distinguishable(self) -> bool | None:
        """The interval of the gain excludes zero; ``None`` without an interval."""
        if self.gain_low_wd is None or self.gain_high_wd is None or self.p80_without_beyond:
            return None
        return self.gain_low_wd > 0 or self.gain_high_wd < 0

    @property
    def gain_text(self) -> str:
        if self.p80_without_beyond:
            return f"не измерить: P80 без драйвера {BEYOND_HORIZON}"
        text = f"{'не меньше ' if self.gain_at_least else ''}{self.p80_gain_wd} р.д."
        if self.gain_low_wd is None or self.gain_high_wd is None:
            return text
        verdict = "отличим от нуля" if self.distinguishable else "не отличим от нуля"
        percent = round(CONFIDENCE * 100)
        return f"{text} ({percent}% ДИ от {self.gain_low_wd} до {self.gain_high_wd} р.д., {verdict})"

    def as_dict(self) -> dict[str, object]:
        return {
            "driver_id": self.driver_id,
            "name": self.name,
            "probability": self.probability,
            "occurred_share": self.occurred_share,
            "p80_without": _day(self.p80_without),
            "p80_without_beyond": self.p80_without_beyond,
            "p80_gain_wd": self.p80_gain_wd,
            "gain_at_least": self.gain_at_least,
            "p80_gain_ci95": (
                None
                if self.gain_low_wd is None or self.gain_high_wd is None
                else [self.gain_low_wd, self.gain_high_wd]
            ),
            "distinguishable": self.distinguishable,
            "gain_text": self.gain_text,
            "tasks": self.tasks,
        }


@dataclass
class RiskResult:
    runs: int
    seed: int
    # Draws the scheme finished (kept); the others are counted in ``dropped_runs``.
    scheduled_runs: int
    okr_risk: list[OkrRisk]
    milestone_risk: list[MilestoneRisk]
    criticality: dict[str, float]
    # ``None`` where the quantile falls among dropped draws (see ``quantiles``).
    program_finish: dict[str, date | None]
    note: str = _NOTE
    unbound_tasks: list[str] = field(default_factory=list)
    drivers: list[DriverImpact] = field(default_factory=list)
    deadlines_met_share: float | None = None
    scenario_id: str = ""
    plan_hash: str | None = None
    # Program finish quantiles with their confidence intervals, by ``p50``/``p80``/``p90``.
    quantiles: dict[str, Quantile] = field(default_factory=dict)
    # Dropped draws by reason: ``horizon`` (work past the horizon), ``max_lag``.
    dropped_runs: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        return {
            "scenario_id": self.scenario_id,
            "plan_hash": self.plan_hash,
            "runs": self.runs,
            "seed": self.seed,
            "scheduled_runs": self.scheduled_runs,
            "dropped_runs": dict(self.dropped_runs),
            "program_finish": {key: _day(value) for key, value in self.program_finish.items()},
            "program_finish_quantiles": {key: item.as_dict() for key, item in self.quantiles.items()},
            "deadlines_met_share": self.deadlines_met_share,
            "okr_risk": [item.as_dict() for item in self.okr_risk],
            "milestone_risk": [item.as_dict() for item in self.milestone_risk],
            "drivers": [item.as_dict() for item in self.drivers],
            "criticality": self.criticality,
            "unbound_tasks": self.unbound_tasks,
            "warnings": list(self.warnings),
            "note": self.note,
        }


@dataclass
class _Runs:
    # Draws the scheme finished.
    scheduled: int = 0
    dropped: dict[str, int] = field(default_factory=lambda: dict.fromkeys(_DROP_REASONS, 0))
    # Per draw, in draw order (so runs with and without a driver pair up): one past the horizon
    # when the draw, or this milestone or OKR in it, counts as later than every kept draw.
    milestone_ends: dict[str, list[int]] = field(default_factory=lambda: defaultdict(list))
    okr_ends: dict[str, list[int]] = field(default_factory=lambda: defaultdict(list))
    program_ends: list[int] = field(default_factory=list)
    critical_hits: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    deadline_hits: int = 0
    occurred: dict[str, int] = field(default_factory=lambda: defaultdict(int))


@dataclass
class _Model:
    program: OKRProgram
    compiled: Compiled
    tasks: dict[str, Task]
    order: list[str]
    # Links the scheme enforces between two simulated tasks (``_links``).
    incoming: dict[str, list[Dependency]]
    needs: dict[str, list[tuple[str, int]]]
    lower: dict[str, int]
    hard_targets: dict[str, int]
    template: dict[str, list[int]]
    horizon: int
    # Accepted-plan anchors of finished work. Simulated duration of DONE is 0,
    # so finished work is placed at these indices, not at a drawn duration.
    history: dict[str, tuple[int, int]]
    # Planned duration of the way the plan chose: the mode's for a task with
    # modes, the remaining work the kernel booked for started work.
    base: dict[str, int] = field(default_factory=dict)
    # task -> (stand, state) on stands with a changeover matrix, and the matrix.
    stand: dict[str, tuple[str, str]] = field(default_factory=dict)
    setup: dict[tuple[str, str, str], int] = field(default_factory=dict)
    # End bounds the plan's critical marking uses (hard dates, horizon).
    upper: dict[str, int] = field(default_factory=dict)
    # Maximum lags from a fixed anchor: (link, index of the source anchor).
    fixed_lags: list[tuple[Dependency, int]] = field(default_factory=list)
    # What the result reports quantiles of: the OKRs with their work still to come and the
    # milestones still to come. Those on the morning of their day end one boundary later: a date
    # counts to the end of the day.
    okrs: dict[str, list[str]] = field(default_factory=dict)
    milestones: list[str] = field(default_factory=list)
    opens: frozenset[str] = frozenset()
    # Tasks the scheme does not put on the dates of the plan even with the planned durations.
    off_plan: list[str] = field(default_factory=list)


class RiskTimeout(TimeoutError):
    """The draws passed ``time_limit_s`` of ``simulate``: the run stops between two draws."""

    def __init__(self, limit_s: float) -> None:
        super().__init__(f"risk draws exceeded their time limit of {limit_s:g} s")
        self.limit_s = limit_s


def simulate(
    program: OKRProgram,
    plan: PlanResult,
    *,
    runs: int = DEFAULT_RUNS,
    seed: int = 42,
    low_factor: float = 0.8,
    high_factor: float = 1.5,
    rank_drivers: bool = True,
    time_limit_s: float | None = None,
) -> RiskResult:
    """Draws of the accepted ``plan``; ``time_limit_s`` stops them with ``RiskTimeout``."""
    deadline = None if time_limit_s is None else (time.monotonic() + time_limit_s, time_limit_s)
    if not plan.outcome.ok:
        raise ValueError("risk uses only an accepted plan (outcome.ok)")
    if runs < 1:
        raise ValueError("runs must be positive")
    if not 0 < low_factor <= 1 <= high_factor:
        raise ValueError("risk factors need 0 < low_factor <= 1 <= high_factor")
    model, unbound = _model(program, plan)
    drivers = program.risk_drivers
    sample = _run(
        model, drivers, frozenset(), runs, seed, low_factor, high_factor, with_cpm=True, deadline=deadline
    )
    axis = model.compiled.axis
    past = model.horizon + 1
    label = _beyond_label(sample.dropped)

    def quantiles(values: list[int]) -> dict[str, Quantile]:
        return {key: _quantile(values, level, past, axis, label) for key, level in _LEVELS}

    def dated(name: str, ends: list[int], target: date | None, hard: bool) -> dict[str, Any]:
        on_time = None if target is None else sum(end <= axis.boundary_after(target) for end in ends)
        return {
            "name": name,
            "target": target,
            "hard": hard,
            "on_time_share": None if on_time is None else round(on_time / runs, 3),
            "quantiles": quantiles(ends),
            "samples": len(ends),
            "beyond_runs": sum(end >= past for end in ends),
        }

    dates = lateness_targets(program)
    milestones = [
        MilestoneRisk(
            task_id=task_id,
            **dated(model.tasks[task_id].name, sample.milestone_ends[task_id], *dates[task_id]),
        )
        for task_id in model.milestones
    ]
    # As for a task (``kpi.lateness_targets``): the planned date when there is one, else the directive one.
    okrs = [
        OkrRisk(
            project_id=project.id,
            **dated(
                project.name,
                sample.okr_ends[project.id],
                project.due_date or project.deadline,
                project.due_date is None and project.deadline is not None,
            ),
        )
        for project in program.projects
        if project.id in model.okrs
    ]
    finish = quantiles(sample.program_ends)
    impacts: list[DriverImpact] = []
    if rank_drivers and drivers:
        impacts = _driver_impacts(model, drivers, sample, runs, seed, low_factor, high_factor, deadline)
    criticality: dict[str, float] = {}
    if sample.scheduled:
        criticality = {
            task_id: round(sample.critical_hits[task_id] / sample.scheduled, 3) for task_id in model.tasks
        }
    return RiskResult(
        runs=runs,
        seed=seed,
        scheduled_runs=sample.scheduled,
        okr_risk=okrs,
        milestone_risk=milestones,
        criticality=criticality,
        program_finish={key: item.value for key, item in finish.items()},
        unbound_tasks=unbound,
        drivers=impacts,
        deadlines_met_share=round(sample.deadline_hits / runs, 3) if model.hard_targets else None,
        scenario_id=plan.scenario_id,
        plan_hash=plan.evidence.get("plan_hash"),
        quantiles=finish,
        dropped_runs=dict(sample.dropped),
        warnings=_warnings(program, model.off_plan, sample, runs, finish, impacts),
    )


def _driver_impacts(
    model: _Model,
    drivers: list[RiskDriver],
    sample: _Runs,
    runs: int,
    seed: int,
    low_factor: float,
    high_factor: float,
    deadline: tuple[float, float] | None = None,
) -> list[DriverImpact]:
    axis = model.compiled.axis
    past = model.horizon + 1
    p80_all = _rank(sample.program_ends, 0.8)
    without = {
        driver.id: _run(
            model,
            drivers,
            frozenset({driver.id}),
            runs,
            seed,
            low_factor,
            high_factor,
            with_cpm=False,
            deadline=deadline,
        ).program_ends
        for driver in drivers
    }
    intervals = _gain_intervals(sample.program_ends, without, seed)
    impacts: list[DriverImpact] = []
    for driver in drivers:
        p80 = _rank(without[driver.id], 0.8)
        interval = intervals.get(driver.id)
        impacts.append(
            DriverImpact(
                driver_id=driver.id,
                name=driver.name,
                probability=driver.probability,
                occurred_share=round(sample.occurred[driver.id] / runs, 3),
                p80_without=axis.event_date(min(p80, len(axis))) if p80 < past else None,
                p80_gain_wd=p80_all - p80,
                tasks=len(driver.task_ids),
                gain_low_wd=interval[0] if interval else None,
                gain_high_wd=interval[1] if interval else None,
                p80_without_beyond=p80 >= past,
                gain_at_least=p80_all >= past > p80,
            )
        )
    impacts.sort(key=lambda item: (-item.p80_gain_wd, item.driver_id))
    return impacts


def _gain_intervals(full: list[int], without: dict[str, list[int]], seed: int) -> dict[str, tuple[int, int]]:
    """Paired bootstrap 95% interval of each driver's P80 gain, in working days.

    Draw ``i`` of the run with every driver and draw ``i`` of the run without
    one share their random numbers, so they are resampled together: each of
    ``_RESAMPLES`` resamples picks ``n`` draw indices with replacement and
    recomputes P80(with every driver) - P80(without the driver) on them. The
    interval runs from the 2.5th to the 97.5th percentile of those gains; one
    that excludes zero marks a gain distinguishable from zero at about the 95%
    level, one that contains zero a gain the draws cannot tell from noise. The
    resamples share their indices across drivers and use a random stream of
    their own, derived from ``seed``, so the simulated draws are not disturbed
    and the same seed gives the same intervals. A dropped draw keeps its value
    one past the horizon, as in the ranking.
    """
    n = len(full)
    if n < 2 or not without:
        return {}
    rank = _point_rank(n, 0.8) - 1
    rng = random.Random(f"risk-bootstrap:{seed}")
    population = range(n)
    gains: dict[str, list[int]] = {key: [] for key in without}
    for _ in range(_RESAMPLES):
        pick = operator.itemgetter(*rng.choices(population, k=n))
        base: int = sorted(pick(full))[rank]
        for key, values in without.items():
            gains[key].append(base - sorted(pick(values))[rank])
    tail = (1 - CONFIDENCE) / 2
    low, high = math.floor(tail * _RESAMPLES), math.ceil((1 - tail) * _RESAMPLES) - 1
    out: dict[str, tuple[int, int]] = {}
    for key, values in gains.items():
        values.sort()
        out[key] = (values[low], values[high])
    return out


def _warnings(
    program: OKRProgram,
    off_plan: list[str],
    sample: _Runs,
    runs: int,
    finish: dict[str, Quantile],
    impacts: list[DriverImpact],
) -> list[str]:
    out: list[str] = []
    if off_plan:
        named = ", ".join(off_plan[:5]) + (" и другие" if len(off_plan) > 5 else "")
        out.append(
            f"Схема расчёта риска ставит не на даты плана работ: {len(off_plan)} ({named}), даже при "
            "плановых длительностях. Сравнивайте квантили между собой, а не с датами плана."
        )
    horizon, max_lag = sample.dropped["horizon"], sample.dropped["max_lag"]
    if horizon:
        out.append(
            f"{horizon} из {runs} выборок не уложились в горизонт планирования "
            f"(до {program.program.horizon_end:%d.%m.%Y}): они считаются позже всех уложившихся, "
            f"квантиль среди них показан как «{BEYOND_HORIZON}». Даты поздних квантилей появятся, "
            "если продлить горизонт программы."
        )
    if max_lag:
        out.append(
            f"{max_lag} из {runs} выборок нарушают максимальный лаг: последовательная схема "
            "не переставляет работы, чтобы его соблюсти, и такие выборки считаются позже всех уложившихся."
        )
    if sample.scheduled == 0:
        out.append("Ни одна выборка не уложилась: индекс критичности не считается.")
    elif sample.scheduled < runs:
        out.append(f"Индекс критичности посчитан по {sample.scheduled} уложившимся выборкам из {runs}.")
    short = [item for item in finish.values() if item.coverage is None]
    if short:
        names = ", ".join(item.name for item in short)
        needed = max(item.runs_needed or 0 for item in short)
        out.append(
            f"Выборок мало для {round(CONFIDENCE * 100)}% доверительного интервала {names}: "
            f"нужно не меньше {needed}."
        )
    if any(item.gain_at_least for item in impacts):
        out.append(
            f"P80 окончания программы {BEYOND_HORIZON}: выигрыш драйверов — нижняя оценка "
            "(«не меньше»), его настоящий размер за горизонтом не измерить."
        )
    return out


def _beyond_label(dropped: dict[str, int]) -> str:
    """How a quantile among dropped draws is shown, by why the draws were dropped."""
    if not dropped.get("max_lag"):
        return BEYOND_HORIZON
    lag = "среди выборок с нарушенным максимальным лагом"
    return f"{BEYOND_HORIZON} или {lag}" if dropped.get("horizon") else lag


def _point_rank(n: int, fraction: float) -> int:
    """1-based rank of the sample quantile: the ceil(fraction * n)-th smallest draw."""
    return min(n, max(1, math.ceil(fraction * n - _EPS)))


def _rank(values: list[int], fraction: float) -> int:
    return sorted(values)[_point_rank(len(values), fraction) - 1]


def _quantile(values: list[int], level: float, past: int, axis: WorkdayAxis, label: str) -> Quantile:
    """Quantile of end boundaries; a value of ``past`` or more counts as later than every kept draw."""
    if not values:
        return Quantile(level, None, label=label)
    ordered = sorted(values)

    def at(rank: int) -> tuple[date | None, bool]:
        value = ordered[rank - 1]
        if value >= past:
            return None, True
        return axis.event_date(min(value, len(axis))), False

    value, beyond = at(_point_rank(len(ordered), level))
    ranks = _order_ranks(len(ordered), level)
    if ranks is None:
        return Quantile(level, value, beyond, runs_needed=_runs_needed(level), label=label)
    first, last, coverage = ranks
    low, low_beyond = at(first)
    high, high_beyond = at(last)
    return Quantile(
        level, value, beyond, low, high, low_beyond, high_beyond, coverage, (first, last), label=label
    )


@lru_cache(maxsize=64)
def _order_ranks(n: int, p: float, confidence: float = CONFIDENCE) -> tuple[int, int, float] | None:
    """1-based ranks ``j < k`` of a distribution-free interval for the p-quantile of ``n`` draws.

    Let ``B ~ Bin(n, p)`` count the draws at or below the true p-quantile ``q``.
    ``X(j) <= q`` holds when ``B >= j`` and ``X(k) >= q`` when ``B < k``, so
    ``[X(j), X(k)]`` covers ``q`` with probability at least ``P(j <= B < k)``,
    whatever the distribution (ties in the finish dates only add to it). Both
    tails ``P(B < j)`` and ``P(B >= k)`` are kept at most ``(1 - confidence) / 2``,
    which centres the interval on the quantile; when ``n`` is too small for that,
    the pair with the most even tails that still reaches ``confidence`` is used.
    Returns ``(j, k, coverage)``, or ``None`` when no pair ``1 <= j < k <= n``
    reaches the confidence level.
    """
    log_p, log_q, top = math.log(p), math.log1p(-p), math.lgamma(n + 1)
    pmf = [
        math.exp(top - math.lgamma(i + 1) - math.lgamma(n - i + 1) + i * log_p + (n - i) * log_q)
        for i in range(n + 1)
    ]
    below = [0.0] * (n + 2)  # below[j] = P(B < j)
    for i in range(n + 1):
        below[i + 1] = below[i] + pmf[i]
    above = [0.0] * (n + 2)  # above[k] = P(B >= k)
    for i in range(n, -1, -1):
        above[i] = above[i + 1] + pmf[i]
    tail = (1 - confidence) / 2 + _EPS
    first = max((j for j in range(1, n + 1) if below[j] <= tail), default=None)
    last = min((k for k in range(1, n + 1) if above[k] <= tail), default=None)
    if first is not None and last is not None and first < last:
        return first, last, 1.0 - below[first] - above[last]
    best: tuple[tuple[float, int], int, int, float] | None = None
    for j in range(1, n):
        for k in range(j + 1, n + 1):
            coverage = 1.0 - below[j] - above[k]
            if coverage + _EPS < confidence:
                continue
            key = (max(below[j], above[k]), k - j)
            if best is None or key < best[0]:
                best = (key, j, k, coverage)
    return None if best is None else (best[1], best[2], best[3])


def _runs_needed(p: float, confidence: float = CONFIDENCE) -> int:
    """Fewest draws with an interval: the widest pair (1, n) covers 1 - p**n - (1 - p)**n."""
    n = 2
    while 1.0 - p**n - (1.0 - p) ** n + _EPS < confidence:
        n += 1
    return n


def _model(program: OKRProgram, plan: PlanResult) -> tuple[_Model, list[str]]:
    # The plan's own levers bound its windows: stability holds work no earlier than approved, a
    # manual edit pins a task, a variant caps finishes. The capacity reserve of variant B does not
    # bind the draws: it is there for the work that runs late, and a draw is where work runs late.
    compiled = compile_program(program, adjustments_of(plan))
    axis = compiled.axis
    tasks = {task.id: task for task in program.tasks}
    rows = {row.task_id: row for row in plan.tasks}
    incoming, fixed_lags = _links(program, compiled)
    needs, unbound = _needs(tasks, rows)
    hard_targets: dict[str, int] = {}
    okrs: dict[str, list[str]] = defaultdict(list)
    project_deadline = {project.id: project.deadline for project in program.projects}
    for task in program.tasks:
        if task.status is TaskStatus.DONE:
            continue
        okrs[task.project_id].append(task.id)
        # Every directive date the plan meets: the task's own and the deadline of its OKR,
        # which the compiler puts on every task of the OKR.
        bounds = [day for day in (task.hard_finish, project_deadline.get(task.project_id)) if day is not None]
        if bounds:
            hard_targets[task.id] = axis.boundary_after(min(bounds))
    base = {task_id: _planned_duration(task, rows.get(task_id), compiled) for task_id, task in tasks.items()}
    lower = {task_id: window.first_start(base[task_id]) for task_id, window in compiled.windows.items()}
    stand = {
        task_id: place
        for task_id, place in compiled.stand_task.items()
        if task_id in tasks and tasks[task_id].status is not TaskStatus.DONE
    }
    model = _Model(
        program=program,
        compiled=compiled,
        tasks=tasks,
        order=_sequence(program, rows),
        incoming=incoming,
        needs=needs,
        lower=lower,
        hard_targets=hard_targets,
        template=compiled.availability,
        horizon=len(axis),
        history={
            row.task_id: (row.start_index, row.end_index)
            for row in plan.tasks
            if row.task_id in tasks and tasks[row.task_id].status is TaskStatus.DONE
        },
        base=base,
        stand=stand,
        setup=dict(compiled.changeover_wd),
        upper={task_id: window.last_end(base[task_id]) for task_id, window in compiled.windows.items()},
        fixed_lags=fixed_lags,
        okrs=dict(okrs),
        milestones=[
            task.id for task in program.tasks if task.duration_wd == 0 and task.status is not TaskStatus.DONE
        ],
        opens=frozenset(task_id for task_id, window in compiled.windows.items() if window.opens),
    )
    model.off_plan = _hold_planned_starts(model, rows)
    return model, unbound


def _hold_planned_starts(model: _Model, rows: dict[str, TaskPlan]) -> list[str]:
    """Release no work earlier than the plan where the plan itself waits on purpose.

    With the planned durations the scheme starts work as early as it fits. A
    plan can hold work later than that: a maximum lag to a successor that is not
    ready, or a slot left to work that must come after a later one. Such work is
    held at its planned start, one task at a time in the scheme's order, until
    the planned durations give the plan back day for day. A plan with nothing
    held (every plan without maximum lags, as a rule) is left as it is.

    Returns the tasks still off their planned start: the scheme takes work in
    one fixed order and never moves what it has placed, so a changeover that a
    later job needs can find its people already busy.
    """
    wanted = {
        task_id: rows[task_id].start_index
        for task_id, task in model.tasks.items()
        if task_id in rows and task.status is not TaskStatus.DONE
    }
    while True:
        placed, _dropped = _place(model, model.base)
        early = next((t for t in model.order if t in wanted and placed.get(t, wanted[t]) < wanted[t]), None)
        if early is None:
            return sorted(task_id for task_id, start in wanted.items() if placed.get(task_id) != start)
        model.lower[early] = wanted[early]  # held from here on, so each task is held once


def _links(
    program: OKRProgram, compiled: Compiled
) -> tuple[dict[str, list[Dependency]], list[tuple[Dependency, int]]]:
    """Hard links by the compiler's rule for history (``compile_program``).

    A link into finished work, or into the start of started work, is history and
    binds nothing. A link from a fixed anchor (finished work, or the start of
    started work) already raised the successor's start window, so only its
    maximum lag is left to check, against that anchor. Every other link joins
    two simulated tasks and goes to the serial scheme.
    """
    incoming: dict[str, list[Dependency]] = defaultdict(list)
    fixed_lags: list[tuple[Dependency, int]] = []
    for edge in counted_links(program):
        if not edge.hard or edge.dst_task_id not in compiled.windows:
            continue
        if edge.dst_task_id in compiled.fixed_anchor and not anchor_is_end_dst(edge.type):
            continue
        anchor = compiled.fixed_anchor.get(edge.src_task_id)
        value = None if anchor is None else anchor[1] if anchor_is_end_src(edge.type) else anchor[0]
        if value is None:
            incoming[edge.dst_task_id].append(edge)
        elif edge.max_lag_wd is not None:
            fixed_lags.append((edge, value))
    return incoming, fixed_lags


def _planned_duration(task: Task, row: TaskPlan | None, compiled: Compiled) -> int:
    """Duration the accepted plan gave this task: the centre of its draw."""
    if task.status is TaskStatus.DONE:
        return 0
    if task.status is TaskStatus.IN_PROGRESS:
        window = compiled.windows.get(task.id)
        if window is not None:
            return window.duration
    if task.modes and row is not None:
        for mode in task.modes:
            if mode.code == row.mode_code:
                return mode.duration_wd
    return task.duration_wd


def _run(
    model: _Model,
    drivers: list[RiskDriver],
    disabled: frozenset[str],
    runs: int,
    seed: int,
    low_factor: float,
    high_factor: float,
    *,
    with_cpm: bool,
    deadline: tuple[float, float] | None = None,
) -> _Runs:
    """``runs`` draws; ``deadline`` (monotonic time, limit in seconds) stops them with ``RiskTimeout``."""
    rng = random.Random(seed)
    out = _Runs()
    past = model.horizon + 1
    for _ in range(runs):
        if deadline is not None and time.monotonic() > deadline[0]:
            raise RiskTimeout(deadline[1])
        raw = _draw(rng, model, low_factor, high_factor)
        multiplier: dict[str, float] = defaultdict(lambda: 1.0)
        occurrence = _occurrence_draws(drivers, rng)
        for driver in drivers:
            hit = occurrence[driver.id]
            factor = rng.triangular(driver.low, driver.high, driver.mode)
            if not hit:
                continue
            out.occurred[driver.id] += 1
            if driver.id in disabled:
                continue
            for task_id in driver.task_ids:
                multiplier[task_id] *= factor
        durations = {
            task_id: _scaled(model, task_id, value, multiplier.get(task_id, 1.0))
            for task_id, value in raw.items()
        }
        placed, dropped = _place(model, durations)
        if dropped is None:
            out.scheduled += 1
        else:
            out.dropped[dropped] += 1
        # A draw that breaks a max lag has no valid date. Past the horizon, work placed
        # before the overrun keeps its date; the rest counts as later than every kept draw.
        known = {} if dropped == "max_lag" else placed
        ends = {
            task_id: start + durations[task_id] + (task_id in model.opens)
            for task_id, start in known.items()
            if model.tasks[task_id].status is not TaskStatus.DONE
        }
        out.program_ends.append(past if dropped else max(ends.values(), default=0))
        for task_id in model.milestones:
            out.milestone_ends[task_id].append(ends.get(task_id, past))
        for project_id, work in model.okrs.items():
            out.okr_ends[project_id].append(max(ends.get(task_id, past) for task_id in work))
        if all(ends.get(task_id, past) <= bound for task_id, bound in model.hard_targets.items()):
            out.deadline_hits += 1
        if with_cpm and dropped is None:
            for task_id in _critical(model, placed, durations):
                out.critical_hits[task_id] += 1
    return out


def _critical(model: _Model, placed: dict[str, int], durations: dict[str, int]) -> list[str]:
    """Zero-float work of one draw by the plan's rule (``planner._mark_critical``)."""
    active = {task_id for task_id in placed if model.tasks[task_id].status is not TaskStatus.DONE}
    spans = {task_id: durations[task_id] for task_id in active}
    # The links the scheme enforces (``_links``): links into the start of started work and from
    # its actual start are not arcs between two draws, as in ``planner._mark_critical``.
    arcs = [
        (edge.src_task_id, edge.dst_task_id, offset + edge.lag_wd)
        for edges in model.incoming.values()
        for edge in edges
        if edge.src_task_id in active and edge.dst_task_id in active
        for offset in (anchor_offset(edge.type, durations[edge.src_task_id], durations[edge.dst_task_id]),)
    ]
    arcs.extend(_resource_links(model, placed, spans))
    lower = {task_id: placed[task_id] for task_id in active}
    upper = {task_id: model.upper[task_id] for task_id in active if task_id in model.upper}
    result = cpm(spans, arcs, lower, upper_end=upper, opens=model.opens)
    return [task_id for task_id in sorted(active) if result.late_start[task_id] - placed[task_id] <= 0]


def _resource_links(
    model: _Model, placed: dict[str, int], spans: dict[str, int]
) -> list[tuple[str, str, int]]:
    """A -> B when B takes a resource exactly when A releases it, the changeover before B included."""
    jobs: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for task_id, (resource_id, _state) in model.stand.items():
        if task_id in spans and spans[task_id] > 0:
            jobs[resource_id].append((placed[task_id], task_id))
    leads: dict[str, int] = {}
    for resource_id, sequence in jobs.items():
        sequence.sort()
        for (_start, before), (_next, after) in zip(sequence, sequence[1:], strict=False):
            leads[after] = _lead(model, resource_id, model.stand[before][1], model.stand[after][1])
    users: dict[str, list[str]] = defaultdict(list)
    for task_id in spans:
        for resource_id in {resource_id for resource_id, _units in model.needs[task_id]}:
            users[resource_id].append(task_id)
    links: list[tuple[str, str, int]] = []
    for group in users.values():
        by_end: dict[int, list[str]] = defaultdict(list)
        for task_id in group:
            if spans[task_id] > 0:
                by_end[placed[task_id] + spans[task_id]].append(task_id)
        for task_id in group:
            lead = leads.get(task_id, 0)
            for previous in by_end.get(placed[task_id] - lead, []):
                if previous != task_id:
                    links.append((previous, task_id, spans[previous] + lead))
    for resource_id, sequence in jobs.items():
        for (prev_start, previous), (start, task_id) in zip(sequence, sequence[1:], strict=False):
            gap = model.setup.get((resource_id, model.stand[previous][1], model.stand[task_id][1]), 0)
            if gap > 0 and start == prev_start + spans[previous] + gap:
                links.append((previous, task_id, spans[previous] + gap))
    return links


def _bounds(mode: int, low_factor: float, high_factor: float) -> tuple[int, int]:
    """Triangular bounds of a task of ``mode`` planned days, rounded outwards.

    ``floor`` for the low bound (at least one day) and ``ceil`` for the high one:
    rounding to nearest would shrink the spread of short work (``round(3 * 1.5)``
    is 4 by banker's rounding, a factor of 1.33 instead of 1.5).
    """
    low = max(1, math.floor(mode * low_factor + _EPS))
    return low, max(low, math.ceil(mode * high_factor - _EPS))


def _draw(rng: random.Random, model: _Model, low_factor: float, high_factor: float) -> dict[str, float]:
    out: dict[str, float] = {}
    for task_id, task in model.tasks.items():
        mode = model.base.get(task_id, task.duration_wd)
        if task.status is TaskStatus.DONE or mode == 0:
            out[task_id] = 0.0
            continue
        if task.status is TaskStatus.IN_PROGRESS:
            # Remaining work as the kernel booked it; started work is not redrawn.
            out[task_id] = float(mode)
            continue
        low, high = _bounds(mode, low_factor, high_factor)
        out[task_id] = rng.triangular(low, high, mode) if high > low else float(mode)
    return out


def _scaled(model: _Model, task_id: str, value: float, multiplier: float) -> int:
    task = model.tasks[task_id]
    if task.status is TaskStatus.DONE or model.base.get(task_id, task.duration_wd) == 0:
        return 0
    return max(1, int(round(value * multiplier))) if value > 0 else 0


def _sequence(program: OKRProgram, rows: dict[str, TaskPlan]) -> list[str]:
    """Predecessors first; independent tasks keep the accepted plan's start order."""
    indeg = {task.id: 0 for task in program.tasks}
    succ: dict[str, list[str]] = defaultdict(list)
    for edge in program.dependencies:
        if not edge.hard:
            continue
        if edge.src_task_id in indeg and edge.dst_task_id in indeg:
            succ[edge.src_task_id].append(edge.dst_task_id)
            indeg[edge.dst_task_id] += 1

    def _key(task_id: str) -> tuple[int, str]:
        return (rows[task_id].start_index if task_id in rows else 0, task_id)

    ready = sorted([task_id for task_id, degree in indeg.items() if degree == 0], key=_key)
    order: list[str] = []
    while ready:
        current = ready.pop(0)
        order.append(current)
        for nxt in succ[current]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                ready.append(nxt)
        ready.sort(key=_key)
    return order if len(order) == len(indeg) else sorted(indeg, key=_key)


def _needs(
    tasks: dict[str, Task], rows: dict[str, TaskPlan]
) -> tuple[dict[str, list[tuple[str, int]]], list[str]]:
    needs: dict[str, list[tuple[str, int]]] = {}
    unbound: list[str] = []
    for task_id, task in tasks.items():
        if task.status is TaskStatus.DONE:
            needs[task_id] = []
            continue
        row = rows.get(task_id)
        bound = row.bound if row is not None else {}
        # Two demands on one resource (two skills on one person, a name and a skill) are one
        # need of their sum: checked apart, each would fit where both together do not.
        booked: dict[str, int] = defaultdict(int)
        chosen = row.mode_code if row is not None else None
        missed = bool(task.modes) and not any(mode.code == chosen for mode in task.modes)
        for demand in task.demands_for(chosen):
            if demand.resource_id is not None:
                booked[demand.resource_id] += demand.units
            elif demand.skill_id is not None:
                person = bound.get(demand.skill_id)
                if person is None:
                    missed = True
                else:
                    booked[person] += demand.units
        needs[task_id] = list(booked.items())
        if missed:
            unbound.append(task_id)
    return needs, unbound


def _schedule(model: _Model, durations: dict[str, int]) -> dict[str, int] | None:
    """Start per task of a kept draw; ``None`` when the scheme drops the draw (``_place``)."""
    placed, dropped = _place(model, durations)
    return None if dropped else placed


def _place(model: _Model, durations: dict[str, int]) -> tuple[dict[str, int], str | None]:
    """Serial schedule of one draw: start per task and why the draw is dropped (``None``: kept).

    ``horizon``: some work does not fit before the horizon ends. The scheme stops
    there; the work it placed before keeps its start, which depends only on the
    work placed earlier, so a longer horizon would give the same start.
    ``max_lag``: the earliest feasible starts break a maximum lag.
    """
    free = {rid: list(days) for rid, days in model.template.items()}
    placed: dict[str, int] = {}
    horizon = model.horizon
    overrun = False
    # Jobs already on each changeover stand: (start, end, state, task), kept sorted by start, and the
    # changeover before each of them, over which the kernel books the job's resources as well.
    stands: dict[str, list[tuple[int, int, str, str]]] = defaultdict(list)
    leads: dict[str, int] = {}
    for task_id in model.order:
        duration = durations[task_id]
        if model.tasks[task_id].status is TaskStatus.DONE:
            placed[task_id] = model.history.get(task_id, (0, 0))[0]
            continue
        earliest = model.lower.get(task_id, 0)
        for edge in model.incoming[task_id]:
            # ``_sequence`` puts every source first: the model refuses cyclic links.
            earliest = max(
                earliest,
                placed[edge.src_task_id]
                + anchor_offset(edge.type, durations[edge.src_task_id], duration)
                + edge.lag_wd,
            )
        if duration == 0:
            if earliest + (task_id in model.opens) > horizon:
                overrun = True
                break
            placed[task_id] = earliest
            continue
        place = model.stand.get(task_id)
        start = _fit(free, model.needs[task_id], earliest, duration, horizon)
        while start is not None and place is not None:
            later = _stand_conflict(model, stands[place[0]], place, start, duration)
            if later is None:
                later = _changeover_hold(
                    model, free, stands[place[0]], leads, place, task_id, start, duration
                )
            if later is None:
                break
            start = _fit(free, model.needs[task_id], later, duration, horizon)
        if start is None:
            overrun = True
            break
        for resource_id, units in model.needs[task_id]:
            row = free[resource_id]
            for day in range(start, start + duration):
                row[day] -= units
        if place is not None:
            _book_changeover(model, free, stands[place[0]], leads, place, task_id, start, duration)
            bisect.insort(stands[place[0]], (start, start + duration, place[1], task_id))
        placed[task_id] = start
    if not _within_max_lags(model, placed, durations):
        return placed, "max_lag"
    return placed, "horizon" if overrun else None


def _stand_conflict(
    model: _Model, jobs: list[tuple[int, int, str, str]], place: tuple[str, str], start: int, duration: int
) -> int | None:
    """Next start worth trying when ``[start, start + duration)`` breaks the stand sequence.

    The stand runs one job at a time and keeps the changeover gap from its
    previous job and to its next one (``checker._check_changeover``). ``None``
    means the slot fits. A start before the returned value cannot fit either.
    """
    resource_id, state = place
    end = start + duration
    previous: tuple[int, str] | None = None
    following: tuple[int, int, str] | None = None
    for job_start, job_end, job_state, _job in jobs:
        if job_end <= start:
            previous = (job_end, job_state)
        elif job_start >= end:
            following = (job_start, job_end, job_state)
            break
        else:
            return job_end
    options: list[int] = []
    if previous is not None:
        ready = previous[0] + model.setup.get((resource_id, previous[1], state), 0)
        if start < ready:
            options.append(ready)
    if following is not None:
        gap = model.setup.get((resource_id, state, following[2]), 0)
        if options or end + gap > following[0]:
            options.append(following[1])
    return min(options) if options else None


def _neighbours(
    jobs: list[tuple[int, int, str, str]], start: int, end: int
) -> tuple[tuple[int, int, str, str] | None, tuple[int, int, str, str] | None]:
    """The job right before ``[start, end)`` on a stand and the job right after it."""
    previous: tuple[int, int, str, str] | None = None
    for job in jobs:
        if job[1] <= start:
            previous = job
        elif job[0] >= end:
            return previous, job
    return previous, None


def _lead(model: _Model, resource_id: str, from_state: str, to_state: str) -> int:
    return model.setup.get((resource_id, from_state, to_state), 0)


def _changeover_hold(
    model: _Model,
    free: dict[str, list[int]],
    jobs: list[tuple[int, int, str, str]],
    leads: dict[str, int],
    place: tuple[str, str],
    task_id: str,
    start: int,
    duration: int,
) -> int | None:
    """Next start worth trying when the changeovers of this slot cannot hold their resources.

    The kernel books a job's resources over the changeover before it as well
    (``compiler.changeover_leads``): the job's own, from the job before it, and,
    when it goes in before a job placed already, that job's new changeover from
    it. ``None`` means both fit. The stand itself is ``_stand_conflict``'s.
    """
    resource_id, state = place
    previous, following = _neighbours(jobs, start, start + duration)
    lead = _lead(model, resource_id, previous[2], state) if previous is not None else 0
    for need, units in model.needs[task_id]:
        row = free[need]
        for day in range(start - lead, start):
            if row[day] < units:
                # Past the next job the changeover is the one from that job, and may be shorter.
                return day + lead + 1 if following is None else min(day + lead + 1, following[1])
    if following is not None:
        next_start, next_end, next_state, next_task = following
        grown = _lead(model, resource_id, state, next_state)
        for need, units in model.needs[next_task]:
            row = free[need]
            for day in range(next_start - grown, next_start - leads.get(next_task, 0)):
                if row[day] < units:
                    return next_end
    return None


def _book_changeover(
    model: _Model,
    free: dict[str, list[int]],
    jobs: list[tuple[int, int, str, str]],
    leads: dict[str, int],
    place: tuple[str, str],
    task_id: str,
    start: int,
    duration: int,
) -> None:
    """Book the changeover of a job placed at ``start``, and re-book the one of the job after it.

    The people and the equipment of the job are booked, not the stand: its jobs
    are kept apart by ``_stand_conflict``, and a changeover booked on the stand
    would keep out a job that goes in between and brings a shorter one.
    """
    resource_id, state = place
    previous, following = _neighbours(jobs, start, start + duration)
    lead = _lead(model, resource_id, previous[2], state) if previous is not None else 0
    for need, units in model.needs[task_id]:
        if need == resource_id:
            continue
        row = free[need]
        for day in range(start - lead, start):
            row[day] -= units
    leads[task_id] = lead
    if following is None:
        return
    next_start, _next_end, next_state, next_task = following
    old, new = leads.get(next_task, 0), _lead(model, resource_id, state, next_state)
    for need, units in model.needs[next_task]:
        if need == resource_id:
            continue
        row = free[need]
        for day in range(next_start - new, next_start - old):
            row[day] -= units
        for day in range(next_start - old, next_start - new):
            row[day] += units
    leads[next_task] = new


def _within_max_lags(model: _Model, placed: dict[str, int], durations: dict[str, int]) -> bool:
    """Forward serial schedule vs maximum lags. A broken upper bound drops the draw.

    Links between two simulated tasks compare their placed anchors; links from a
    fixed anchor compare the successor's anchor with it. A link whose task the
    scheme has not placed (it ran out of horizon first) is not judged.
    """
    for edges in model.incoming.values():
        for edge in edges:
            if edge.max_lag_wd is None:
                continue
            src, dst = edge.src_task_id, edge.dst_task_id
            if src not in placed or dst not in placed:
                continue
            gap = placed[dst] - placed[src]
            limit = anchor_offset(edge.type, durations[src], durations[dst]) + edge.max_lag_wd
            if gap > limit:
                return False
    for edge, anchor in model.fixed_lags:
        dst = edge.dst_task_id
        if dst not in placed or edge.max_lag_wd is None:
            continue
        value = placed[dst] + (durations[dst] if anchor_is_end_dst(edge.type) else 0)
        if value - anchor > edge.max_lag_wd:
            return False
    return True


def _occurrence_draws(drivers: list[RiskDriver], rng: random.Random) -> dict[str, bool]:
    """One uniform per correlation group; ungrouped drivers draw their own.

    Inside a group the same ``u`` is compared with each probability, so the
    less probable driver never occurs unless every more probable one does.
    """
    group_draw: dict[str, float] = {}
    occurred: dict[str, bool] = {}
    for driver in drivers:
        draw = group_draw.setdefault(driver.group, rng.random()) if driver.group else rng.random()
        occurred[driver.id] = draw < driver.probability
    return occurred


def _fit(
    free: dict[str, list[int]], needs: list[tuple[str, int]], earliest: int, duration: int, horizon: int
) -> int | None:
    """Earliest start from ``earliest`` with every need free over ``[start, start + duration)``.

    A start whose window holds a short day of one need is skipped past that day.
    Each need keeps how far its days are known to be free, so no day is read twice
    for one need: the search costs needs x horizon at most, not that times the duration.
    """
    candidate = max(0, earliest)
    last = horizon - duration
    clear = [candidate] * len(needs)  # per need: the days from the candidate up to this one are free
    while candidate <= last:
        end = candidate + duration
        blocked = -1
        for index, (resource_id, units) in enumerate(needs):
            row = free[resource_id]
            day = max(clear[index], candidate)
            while day < end and row[day] >= units:
                day += 1
            clear[index] = day
            if day < end:
                blocked = day
                break
        if blocked < 0:
            return candidate
        candidate = blocked + 1
    return None
