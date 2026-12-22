import sys, logging
logging.disable(logging.CRITICAL)
sys.path.insert(0, ".")
from scripts.random_programs import random_program as make
from synaps_programplan.planner import SolveConfig, plan
from synaps_programplan.montecarlo import _model, _place
from synaps_programplan.compiler import compile_program
from synaps_programplan.model import TaskStatus
seed = int(sys.argv[1]); prog = make(seed)
res = plan(prog, SolveConfig(time_limit_s=1)); comp = compile_program(prog)
print(res.outcome.claim, res.metadata["skill_binding"], prog.program.planning_start)
for t in prog.tasks:
    r = res.task(t.id)
    print(t.id, t.project_id, t.status.value, r.start_index, r.end_index, r.mode_code, r.bound, "dem", [(d.resource_id or "~"+d.skill_id, d.units) for d in t.demands], [(m.code, m.duration_wd, [(d.resource_id or "~"+d.skill_id, d.units) for d in m.demands]) for m in t.modes], "state", t.stand_state_id, "es", t.earliest_start, "dl", t.deadline, t.latest_finish, "pin", t.pinned, "sl", t.shift_limit_wd, "win", (comp.windows[t.id].lo, comp.windows[t.id].hi) if t.id in comp.windows else None)
for e in prog.dependencies: print("  ", e.src_task_id, e.type.value, e.dst_task_id, "lag", e.lag_wd, "max", e.max_lag_wd, "hard", e.hard)
for r in prog.resources: print("  ", r.id, r.kind.value, r.capacity_units, r.skills, r.calendar_id)
for c in prog.capacity_exceptions: print("  closed", c.resource_id, comp.axis.index_on_or_after(c.start), comp.axis.boundary_after(c.end), c.units_available)
for c in prog.changeovers: print("  chg", c.resource_id, c.from_state_id, c.to_state_id, c.duration_wd)
model, _ = _model(prog, res); placed, dropped = _place(model, model.base)
print("placed", placed, dropped)
