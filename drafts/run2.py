import sys, logging, collections, traceback, time
logging.disable(logging.CRITICAL)
sys.path.insert(0, "drafts")
sys.path.insert(0, "."); from scripts.random_programs import random_program as make
from pydantic import ValidationError
from synaps_programplan.planner import SolveConfig, plan
from synaps_programplan.montecarlo import _model, _place, _critical
from synaps_programplan import explanations as X
from synaps_programplan.publish import attestation_error
from synaps_programplan.checker import check_plan
from synaps_programplan.compiler import compile_program, reference_index
from synaps_programplan.edits import _move_row
from synaps_programplan.model import TaskStatus
from synaps_programplan.result import Severity
lo, hi, budget = int(sys.argv[1]), int(sys.argv[2]), float(sys.argv[3])
force = eval(sys.argv[4]) if len(sys.argv) > 4 else {}
cfg = SolveConfig(time_limit_s=1)
count = collections.Counter(); show = collections.defaultdict(list)
def note(kind, seed, text=""):
    count[kind] += 1
    if len(show[kind]) < 5: show[kind].append((seed, str(text)[:260]))
t0 = time.time()
for seed in range(lo, hi):
    if time.time() - t0 > budget: print("stopped at", seed); break
    try: prog = make(seed, **force)
    except (ValidationError, ValueError): continue
    try: res = plan(prog, cfg)
    except ValueError as exc:
        if "nothing left to plan" not in str(exc): note("PLAN VALUE ERROR", seed, exc)
        continue
    except Exception: note("PLAN CRASH", seed, traceback.format_exc().splitlines()[-1]); continue
    note("claim " + res.outcome.claim.value, seed)
    if res.outcome.claim.value in ("REJECTED", "ERROR"):
        note("BAD " + res.outcome.claim.value, seed, res.outcome.detail + str([v.message for v in res.violations if v.severity is Severity.HARD][:2]))
    if not res.outcome.ok: continue
    try:
        res.explanations = X.explain(prog, res)
        gaps = X.explanation_gaps(prog, res) + X.fact_errors(prog, res)
        if gaps: note("EXPLANATION GAP", seed, gaps[:2])
        err = attestation_error(prog, res)
        if err: note("ATTESTATION", seed, err)
        ctx = X._context(prog, res)
        by_id = {t.id: t for t in prog.tasks}; comp = compile_program(prog); refs = reference_index(comp, prog)
        for row in res.tasks:
            if row.status is not TaskStatus.PLANNED: continue
            cause = X._cause(ctx, row.task_id)
            task = by_id[row.task_id]; floor = 1 if task.closes_day else 0
            if row.start_index <= floor: continue
            day = comp.axis.event_date(row.start_index - 1) if task.closes_day else comp.axis.days[row.start_index - 1]
            rows = [_move_row(comp, refs, task, r, day, prog.program.planning_start) if r.task_id == row.task_id else r for r in res.tasks]
            broken = [v.message for v in check_plan(prog, rows) if v.severity is Severity.HARD]
            if cause.code == "OPTIMIZER_CHOICE":
                note("choice, true" if not broken else "FALSE CHOICE", seed, f"{row.task_id} {broken[:2]}")
            elif not broken:
                note("FALSE REASON " + cause.code, seed, f"{row.task_id}@{row.start_index} {cause.text[:120]}")
    except Exception:
        note("EXPLAIN CRASH", seed, traceback.format_exc().splitlines()[-1])
    try:
        model, _ = _model(prog, res)
        placed, dropped = _place(model, model.base)
        want = {r.task_id: r.start_index for r in res.tasks if r.status is not TaskStatus.DONE}
        diff = {t: (want[t], placed.get(t)) for t in want if placed.get(t) != want[t]}
        if dropped or diff: note("RISK != PLAN", seed, f"{dropped} {diff}")
        else:
            a = set(_critical(model, placed, model.base)); b = {r.task_id for r in res.tasks if r.critical and r.status is not TaskStatus.DONE}
            if a != b: note("CRITICAL != PLAN", seed, f"risk only {sorted(a-b)} plan only {sorted(b-a)}")
            else: note("risk reproduces", seed)
    except Exception:
        note("RISK CRASH", seed, traceback.format_exc().splitlines()[-1])
print(f"{time.time()-t0:.0f}s")
for k, v in sorted(count.items()):
    print(f"{v:6d}  {k}")
    if k.split()[0].isupper():
        for s, t in show[k][:4]: print("          seed", s, t)
