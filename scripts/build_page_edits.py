"""Edits of small random plans and what the independent check says about each of them.

    python scripts/build_page_edits.py            # rewrites benchmarks/page_edits.json

The report judges a moved task on the page itself: it opens without a server, so its script
holds the rules of ``check_plan`` a second time. Two texts of one rule drift apart unless
something compares them. This record holds the page data of small plans, the edits and the
answers of the check; ``check_site.py`` makes the same edits on the published page in Chromium
and compares the answers, and ``tests/test_page_edits.py`` keeps the record current.
"""

from __future__ import annotations

import json
import logging
import random
import sys
from collections import Counter
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.random_programs import START, random_program  # noqa: E402

from synaps_programplan.compiler import compile_program  # noqa: E402
from synaps_programplan.edits import check_moves  # noqa: E402
from synaps_programplan.model import OKRProgram, TaskStatus  # noqa: E402
from synaps_programplan.planner import SolveConfig, plan  # noqa: E402
from synaps_programplan.report import report_data  # noqa: E402
from synaps_programplan.result import PlanResult, Severity  # noqa: E402

RECORD = ROOT / "benchmarks" / "page_edits.json"
HORIZON_DAYS = 80
EDITS_PER_PLAN = 5
# Every rule the page checks is broken at least this many times in the record, and every
# record has as many edits that break nothing.
AT_LEAST = 3
MORNING = "a milestone on the morning of its day moves"  # not a rule: its days are counted apart
RULES = (
    "CAPACITY_EXCEEDED",
    "CHANGEOVER_SHORT",
    "DEADLINE_MISSED",
    "DEADLINE_MISSED of the OKR alone",
    "HORIZON_BROKEN",
    "MAX_LAG_BROKEN",
    "PINNED_MOVED",
    "FROZEN_MOVED",
    "PRECEDENCE_FF_BROKEN",
    "PRECEDENCE_FS_BROKEN",
    "PRECEDENCE_SF_BROKEN",
    "PRECEDENCE_SS_BROKEN",
    "SHIFT_LIMIT_EXCEEDED",
    "WINDOW_BROKEN",
    "DUE_MISSED",
    MORNING,
    "",
)
# What the check adds on top of a rule the page already reports: a changeover that runs into the
# next job is also too short, and a pool cannot be over its people unless one of them is.
IMPLIED = {"CHANGEOVER_OVERLAP": "CHANGEOVER_SHORT", "SKILL_POOL_EXCEEDED": "CAPACITY_EXCEEDED"}


def _program(seed: int) -> OKRProgram | None:
    try:
        program = random_program(seed, horizon_days=HORIZON_DAYS, events=True)
    except ValueError:
        return None
    # Two rules the generator breaks too rarely: the near term frozen as a whole, a near OKR deadline.
    if seed % 4 == 0:
        freeze = program.freeze.model_copy(update={"freeze_until": START + timedelta(days=9)})
        program = program.model_copy(update={"freeze": freeze})
    if seed % 5 == 0:
        near = {"deadline": START + timedelta(days=30)}
        projects = [project.model_copy(update=near) for project in program.projects]
        program = program.model_copy(update={"projects": projects})
    return program


def _moves(rng: random.Random, program: OKRProgram, result: PlanResult) -> dict[str, date]:
    """One to three planned tasks, mostly a few days from where the plan has them."""
    days = compile_program(program).axis.days
    movable = [row for row in result.tasks if row.status is TaskStatus.PLANNED]
    last = min(len(days) - 1, max(row.end_index for row in result.tasks) + 8)
    out: dict[str, date] = {}
    for row in rng.sample(movable, rng.randint(1, min(3, len(movable)))):
        near = row.start_index + rng.choice([-3, -2, -1, 1, 2, 3])
        far = rng.randint(0, last) if rng.random() < 0.9 else len(days) - 1 - rng.randint(0, 3)
        index = near if rng.random() < 0.6 else far
        out[row.task_id] = days[max(0, min(len(days) - 1, index))]
    return out


def judged(program: OKRProgram, result: PlanResult, moves: dict[str, date]) -> dict[str, Any]:
    """The hard rules the edit breaks and the moved tasks past their planned date, by the check.

    A task that does not fit the horizon has no plan to check: ``check_moves`` refuses the edit,
    and the page says so with one rule.
    """
    asked = {task_id: day.isoformat() for task_id, day in sorted(moves.items())}
    try:
        found = check_moves(program, result, moves)["violations"]
    except ValueError as exc:
        if "горизонт" not in str(exc):
            raise
        return {"moves": asked, "refused": True, "hard": ["HORIZON_BROKEN"], "late": []}
    hard = {v["code"] for v in found if v["severity"] == Severity.HARD.value}
    for extra, rule in IMPLIED.items():
        if extra in hard and rule not in hard:
            raise RuntimeError(f"{extra} without {rule}: the page would miss it")
        hard.discard(extra)
    late = {t for v in found if v["code"] == "DUE_MISSED" for t in v["task_ids"] if t in moves}
    out: dict[str, Any] = {"moves": asked, "hard": sorted(hard), "late": sorted(late)}
    missed = [v["message"] for v in found if v["code"] == "DEADLINE_MISSED"]
    if missed and all("project deadline" in message for message in missed):
        out["okr_deadline"] = True
    return out


def case(seed: int) -> dict[str, Any] | None:
    """The plan of ``seed`` as the page gets it, with its edits; ``None`` when there is nothing to move."""
    program = _program(seed)
    if program is None:
        return None
    try:
        result = plan(program, SolveConfig(time_limit_s=5), scenario_id="A", label="A")
    except ValueError:  # all the work is finished
        return None
    if not result.outcome.ok or not any(row.status is TaskStatus.PLANNED for row in result.tasks):
        return None
    rng = random.Random(seed)
    edits = [judged(program, result, _moves(rng, program, result)) for _ in range(EDITS_PER_PLAN)]
    data = report_data(program, [result])
    data["scenarios"][0]["evidence"] = {}  # names this machine and its Python, and judges nothing
    return {"seed": seed, "data": data, "edits": edits}


def broken(row: dict[str, Any]) -> Counter[str]:
    """How often the edits of one case break each rule; an edit that breaks none counts under ``""``."""
    out: Counter[str] = Counter()
    mornings = {task["id"] for task in row["data"]["scenarios"][0]["tasks"] if task.get("opens")}
    for edit in row["edits"]:
        rules = [rule for rule in edit["hard"] if rule != "DEADLINE_MISSED" or not edit.get("okr_deadline")]
        rules += ["DUE_MISSED"] if edit["late"] else []
        rules += ["DEADLINE_MISSED of the OKR alone"] if edit.get("okr_deadline") else []
        out.update(rules or [""])
        out[MORNING] += bool(mornings.intersection(edit["moves"]))
    return out


def _cases() -> Iterator[dict[str, Any]]:
    """Plans whose edits break a rule the record does not yet hold often enough."""
    seen: Counter[str] = Counter()
    seed = 0
    while min(seen[rule] for rule in RULES) < AT_LEAST:
        seed += 1
        row = case(seed)
        found = broken(row) if row is not None else Counter[str]()
        if row is not None and any(seen[rule] < AT_LEAST for rule in found):
            seen += found
            yield row


def build() -> dict[str, Any]:
    return {
        "what": "Правки небольших случайных планов и ответы независимой проверки. "
        "Страница отчёта должна отвечать так же (scripts/check_site.py).",
        "command": "python scripts/build_page_edits.py",
        "cases": list(_cases()),
    }


def text(record: dict[str, Any]) -> str:
    """One case per line: a change of one plan reads as one changed line."""
    head = {key: value for key, value in record.items() if key != "cases"}
    lines = [json.dumps(case, ensure_ascii=False, separators=(",", ":")) for case in record["cases"]]
    opened = json.dumps(head, ensure_ascii=False, indent=1).removesuffix("\n}")
    return opened + ',\n "cases": [\n  ' + ",\n  ".join(lines) + "\n ]\n}\n"


def main() -> int:
    logging.getLogger("synaps").setLevel(logging.WARNING)
    record = build()
    RECORD.write_text(text(record), encoding="utf-8")
    edits = sum(len(case["edits"]) for case in record["cases"])
    print(f"{RECORD.relative_to(ROOT)}: {len(record['cases'])} plans, {edits} edits")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
