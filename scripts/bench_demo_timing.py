"""Times of the demonstration that the pilot criteria 2 and 3 quote, measured again.

The five variants of the base programme (Deadlines, Reserve, Stability, Balance, Priority)
with the demonstration's 8 s limit, and the replan after one edit: ``okr1.TZ.1`` moved by
five working days in the «minimum churn» mode, again with 8 s. The programme and the
Deadlines plan are the files the demo command writes; the plans and their hashes are not
written anywhere, only the times, verdicts and the churn split.

    SynAPS-ProgramPlan demo --projects 4 --time-limit 8 --risk-runs 1000 --out-dir out/demo
    python scripts/bench_demo_timing.py out/demo --out benchmarks/demo_timing.json
"""

from __future__ import annotations

import argparse
import json
import logging
import platform
import sys
import time
from datetime import date
from pathlib import Path
from typing import Any

from synaps_programplan.compiler import compile_program
from synaps_programplan.edits import repair_with_moves
from synaps_programplan.io import load_plan, load_program
from synaps_programplan.planner import SolveConfig
from synaps_programplan.scenarios import run_scenarios
from synaps_programplan.stand import installed_kernel_commit

EDITED_TASK = "okr1.TZ.1"
SHIFT_WD = 5


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("demo_dir", type=Path)
    parser.add_argument("--time-limit", type=int, default=8)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    logging.getLogger("synaps").setLevel(logging.WARNING)
    program = load_program(args.demo_dir / "program.json")
    base = load_plan(args.demo_dir / "plan_A.json")
    config = SolveConfig(time_limit_s=args.time_limit, seed=args.seed)

    started = time.perf_counter()
    variants = run_scenarios(program, config).plans
    variants_s = time.perf_counter() - started

    row = base.task(EDITED_TASK)
    axis = compile_program(program).axis
    moved_to = axis.start_date(row.start_index + SHIFT_WD)
    started = time.perf_counter()
    replanned = repair_with_moves(program, base, {EDITED_TASK: moved_to}, config, mode="stable")
    replan_s = time.perf_counter() - started
    churn = (replanned.metadata.get("replan") or {}).get("churn") or {}

    payload: dict[str, Any] = {
        "measured_on": date.today().isoformat(),
        "kernel_commit": installed_kernel_commit(),
        "host": {"platform": platform.platform(), "python": platform.python_version()},
        "time_limit_s": args.time_limit,
        "seed": args.seed,
        "tasks": len(program.tasks),
        "variants": {
            "count": len(variants),
            "seconds": round(variants_s, 1),
            "claims": {plan.scenario_id: plan.outcome.claim.value for plan in variants},
        },
        "replan": {
            "task": EDITED_TASK,
            "shift_wd": SHIFT_WD,
            "moved_to": moved_to.isoformat(),
            "claim": replanned.outcome.claim.value,
            "ok": replanned.outcome.ok,
            "seconds": round(replan_s, 1),
            "moved": {key: len(churn[key]) for key in ("downstream", "resource", "other") if key in churn},
        },
    }
    text = json.dumps(payload, ensure_ascii=False, indent=1) + "\n"
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    sys.stdout.write(text)
    return 0 if replanned.outcome.ok and all(plan.outcome.ok for plan in variants) else 1


if __name__ == "__main__":
    raise SystemExit(main())
