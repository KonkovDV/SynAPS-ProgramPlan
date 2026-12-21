"""The demonstration's «Deadlines» plan and its second-stand variant under longer solver limits.

The demonstration solves every variant with an 8 s limit. The second-stand variant then stays
FEASIBLE; this script solves it, and the base plan for comparison, with each limit given and
records whether CP-SAT proves the optimum and how the milestone tardiness and the programme
finish move. The programme is the one the demo command writes.

    SynAPS-ProgramPlan demo --projects 4 --time-limit 8 --risk-runs 1000 --out-dir out/demo
    python scripts/bench_what_if.py out/demo/program.json --limits 8,60,300 \
        --out benchmarks/what_if_limits.json
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from datetime import date
from pathlib import Path
from typing import Any

from synaps_programplan.io import load_program
from synaps_programplan.planner import SolveConfig, plan
from synaps_programplan.scenarios import WhatIf, apply_what_if
from synaps_programplan.stand import installed_kernel_commit

SECOND_STAND = WhatIf(label="второй стенд TS-1", add_capacity={"stand-1": 1})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("program", type=Path)
    parser.add_argument("--limits", default="8,60,300")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    logging.getLogger("synaps").setLevel(logging.WARNING)
    program = load_program(args.program)
    variants = {"A": program, "E1": apply_what_if(program, SECOND_STAND)}
    rows: list[dict[str, Any]] = []
    for limit in (int(item) for item in args.limits.split(",")):
        for scenario_id, variant in variants.items():
            started = time.perf_counter()
            result = plan(variant, SolveConfig(time_limit_s=limit, seed=args.seed), scenario_id=scenario_id)
            kpi = result.kpi
            row = {
                "scenario": scenario_id,
                "time_limit_s": limit,
                "claim": result.outcome.claim.value,
                "ok": result.outcome.ok,
                "program_finish": kpi.program_finish.isoformat() if kpi and kpi.program_finish else None,
                "tardiness_wd": kpi.tardiness_wd if kpi else None,
                "moved_tasks": kpi.moved_count if kpi else None,
                "seconds": round(time.perf_counter() - started, 1),
            }
            rows.append(row)
            sys.stderr.write(json.dumps(row, ensure_ascii=False) + "\n")
    payload = {
        "measured_on": date.today().isoformat(),
        "kernel_commit": installed_kernel_commit(),
        "program": str(args.program),
        "seed": args.seed,
        "what_if": {"label": SECOND_STAND.label, "add_capacity": SECOND_STAND.add_capacity},
        "rows": rows,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=1) + "\n"
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    sys.stdout.write(text)
    return 0 if all(row["ok"] for row in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
