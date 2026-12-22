"""Scale benchmark on synthetic OKR programs (no customer data).

Usage:
    python scripts/bench_scale.py [--sizes 8,16,32] [--tasks-per-stage 6] [--time-limit 60] [--out FILE]

Each size is the number of OKR projects; people and stands grow with the
program so that the load stays comparable. For every program the planner runs
the normal pipeline (compile -> solver -> second model -> kernel check ->
independent domain check) with CP-SAT and with the greedy dispatcher. A row has
the verdict, how much better the objective of the best plan can be (``gap``),
how many of the two models proved the verdict, what the second model gave
(``better``: its plan was taken, ``none``: it found none), the program finish,
the late milestones, the wall time and the peak memory. Every plan is made in a
process of its own, so the memory of one does not count for the next.
"""

from __future__ import annotations

import argparse
import json
import logging
import resource
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from multiprocessing import get_context
from pathlib import Path
from typing import Any, Literal

from synaps_programplan.model import OKRProgram
from synaps_programplan.planner import SolveConfig, plan
from synaps_programplan.stand import installed_kernel_commit
from synaps_programplan.synthetic import SyntheticSpec, generate

Solver = Literal["cpsat", "greedy"]


def _program(projects: int, tasks_per_stage: int, deadline_slack: float) -> OKRProgram:
    return generate(
        SyntheticSpec(
            projects=projects,
            tasks_per_stage=tasks_per_stage,
            people_per_skill=max(2, projects // 2),
            stands=max(2, projects // 3),
            vacations=projects,
            maintenance=max(1, projects // 4),
            deadline_slack=deadline_slack,
            horizon_end=date(2031, 12, 26),
        )
    )


def measure(program: OKRProgram, name: Solver, time_limit_s: int, seed: int) -> dict[str, Any]:
    logging.getLogger("synaps").setLevel(logging.WARNING)
    config = SolveConfig(solver=name, time_limit_s=time_limit_s, seed=seed)
    started = time.perf_counter()
    result = plan(program, config, scenario_id=f"{len(program.projects)}-{name}")
    elapsed = time.perf_counter() - started
    kpi, outcome = result.kpi, result.outcome
    return {
        "projects": len(program.projects),
        "tasks": len(program.tasks),
        "links": len(program.dependencies),
        "resources": len(program.resources),
        "solver": name,
        "claim": outcome.claim.value,
        "ok": outcome.ok,
        "gap": outcome.gap,
        "proofs": outcome.proofs,
        "program_finish": kpi.program_finish.isoformat() if kpi and kpi.program_finish else None,
        "late_milestones": kpi.late_count if kpi else None,
        "tardiness_wd": kpi.tardiness_wd if kpi else None,
        "seconds": round(elapsed, 1),
        # Linux counts it in KiB, macOS in bytes.
        "peak_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024),
        "time_limit_s": None if name == "greedy" else time_limit_s,
        "skill_binding": result.metadata.get("skill_binding"),
        "second_look": result.metadata.get("second_look", {}).get("plan"),
        "detail": outcome.detail[:200] or None,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sizes", default="8,16,32")
    parser.add_argument("--tasks-per-stage", type=int, default=6)
    parser.add_argument("--time-limit", type=int, default=60)
    parser.add_argument("--solvers", default="greedy,cpsat")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--deadline-slack", type=float, default=3.0)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    solvers = args.solvers.split(",")
    if unknown := sorted(set(solvers) - {"cpsat", "greedy"}):
        raise SystemExit(f"unknown solver {unknown[0]}: ALNS and RHC do not encode generalized links")
    rows: list[dict[str, Any]] = []
    with ProcessPoolExecutor(1, mp_context=get_context("spawn"), max_tasks_per_child=1) as pool:
        for projects in (int(x) for x in args.sizes.split(",")):
            program = _program(projects, args.tasks_per_stage, args.deadline_slack)
            for name in solvers:
                row = pool.submit(measure, program, name, args.time_limit, args.seed).result()
                rows.append(row)
                sys.stderr.write(json.dumps(row, ensure_ascii=False) + "\n")
                payload = {
                    "measured_on": date.today().isoformat(),
                    "kernel_commit": installed_kernel_commit(),
                    "seed": args.seed,
                    "tasks_per_stage": args.tasks_per_stage,
                    "rows": rows,
                }
                if args.out:  # after each row: a run that is stopped keeps what it has measured
                    args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    sys.stdout.write(json.dumps(rows, ensure_ascii=False, indent=1) + "\n")
    return 0 if all(r["ok"] for r in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
