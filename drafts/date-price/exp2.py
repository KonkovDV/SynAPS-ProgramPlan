"""Кривая: срок одной ОКР -> наименьшая цена мер, остальные не хуже, чем в плане A."""
import sys, json, time
sys.path.insert(0, "/tmp/claude-0/s/264486110037/scratchpad/price")
from exp1 import *
S = "/tmp/claude-0/s/264486110037/scratchpad/show"
p = OKRProgram.model_validate(json.load(open(f"{S}/program.json")))
plan = json.load(open(f"{S}/plan_A.json"))
ends = {r["task_id"]: r["end_index"] for r in plan["tasks"]}
M = measures()
cost = [m[1] for m in M]
rules0 = sm._Rules(p, Adjustments(), "finish")
okr = sys.argv[1]
fin = {q.id: max(ends[t.id] for t in p.tasks if t.project_id == q.id) for q in p.projects}
day = lambda k: rules0.counter.date_of(rules0.base + k - 1)
def caps(D):
    out = {}
    for t in p.tasks:
        if t.project_id != okr:
            out[t.id] = fin[t.project_id]
            if t.due_date is not None: out[t.id] = min(out[t.id], max(ends[t.id], rules0._after(t.due_date)))
        else:
            out[t.id] = D
    return out
def ask(D, by_name=True, limit=30): return solve(p, M, None, by_name, limit=limit) if D is None else solve_caps(D, by_name, limit)
def solve_caps(D, by_name=True, limit=30, budget=None):
    wide, blocks = widened(p, M)
    rules = sm._Rules(wide, Adjustments(extra_hi=caps(D)), "finish")
    model = M2(rules, blocks, M, by_name)
    if not model.possible: return "IMPOSSIBLE", None, None, 0
    m = model.m
    total = sum(c * x for c, x in zip(cost, model.x))
    if budget is None: m.minimize(total)
    else:
        m.add(total <= budget)
        f = m.new_int_var(0, D, "f")
        for t in p.tasks:
            if t.project_id == okr: m.add(f >= model._last_day(t.id))
        m.minimize(f)
    s = cp_model.CpSolver(); s.parameters.num_workers = 4; s.parameters.max_time_in_seconds = limit; s.parameters.random_seed = 42
    t = time.time(); st = s.solve(m); dt = time.time() - t
    name = s.status_name(st)
    if st in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return name, [M[i][0] for i, x in enumerate(model.x) if s.boolean_value(x)], (s.objective_value, s.best_objective_bound), dt
    return name, None, s.best_objective_bound, dt
D = fin[okr]
print(okr, "в плане A:", day(D))
t0 = time.time()
budget = 0
for _ in range(40):
    r = solve_caps(D, budget=budget)
    if r[2] is None or r[0] not in ("OPTIMAL", "FEASIBLE"): print("budget", budget, r); break
    best = int(r[2][0]); print(f"цена {budget:4}: не позже {day(best)} (доказано {r[0]}, граница {r[2][1]:.0f}/{best}) {r[1]} {r[3]:.1f}s", flush=True)
    q = solve_caps(best - 1)
    if q[1] is None: print("раньше", day(best), "— никакими мерами из списка:", q[0], f"{q[3]:.1f}s"); break
    print(f"    на день раньше: цена {q[2][0]:.0f} (граница {q[2][1]:.0f}) {q[0]} {q[1]} {q[3]:.1f}s", flush=True)
    budget = int(q[2][0])
print(f"всего {time.time()-t0:.0f}s")
