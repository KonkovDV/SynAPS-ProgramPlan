"""Развилки: семейство наборов «нужно хотя бы одно из», из которого следует наименьшая цена."""
import sys, json, time, itertools
sys.path.insert(0, "/tmp/claude-0/s/264486110037/scratchpad/price")
sys.argv = ["x", sys.argv[1], sys.argv[2]]
import exp1
from exp1 import *
S = "/tmp/claude-0/s/264486110037/scratchpad/show"
p = OKRProgram.model_validate(json.load(open(f"{S}/program.json")))
plan = json.load(open(f"{S}/plan_A.json"))
ends = {r["task_id"]: r["end_index"] for r in plan["tasks"]}
M = measures(); cost = [m[1] for m in M]
rules0 = sm._Rules(p, Adjustments(), "finish")
okr, day = sys.argv[1], date.fromisoformat(sys.argv[2])
fin = {q.id: max(ends[t.id] for t in p.tasks if t.project_id == q.id) for q in p.projects}
D = rules0._after(day)
caps = {}
for t in p.tasks:
    if t.project_id != okr:
        caps[t.id] = fin[t.project_id]
        if t.due_date is not None: caps[t.id] = min(caps[t.id], max(ends[t.id], rules0._after(t.due_date)))
    else: caps[t.id] = D
wide, blocks = widened(p, M)
rules = sm._Rules(wide, Adjustments(extra_hi=caps), "finish")
calls = 0; spent = 0.0
def feasible(S, by_name=True, limit=60):
    """True / False / None"""
    global calls, spent
    for named in ((False, True) if by_name else (False,)):
        model = M2(rules, blocks, M, named)
        if not model.possible: return False
        for i, x in enumerate(model.x): model.m.add(x == (i in S))
        s = cp_model.CpSolver(); s.parameters.num_workers = 4; s.parameters.max_time_in_seconds = limit; s.parameters.random_seed = 42
        t = time.time(); st = s.solve(model.m); spent += time.time() - t; calls += 1
        if st == cp_model.INFEASIBLE: return False
        if st == cp_model.UNKNOWN: return None
    return True
n = len(M); full = frozenset(range(n))
K = []
def hitting():
    best = None
    m = cp_model.CpModel(); x = [m.new_bool_var(str(i)) for i in range(n)]
    for c in K: m.add_bool_or([x[i] for i in c])
    m.minimize(sum(c * v for c, v in zip(cost, x)))
    s = cp_model.CpSolver(); s.parameters.num_workers = 1; s.solve(m)
    return frozenset(i for i in range(n) if s.boolean_value(x[i])), int(s.objective_value)
t0 = time.time()
while True:
    H, value = hitting()
    r = feasible(H)
    print(f"нижняя граница {value}: проверяю {[M[i][0] for i in sorted(H)]} -> {r}  ({calls} расчётов, {spent:.0f}s)", flush=True)
    if r: break
    if r is None: print("не доказано"); break
    G = set(H)
    for i in sorted(full - H, key=lambda i: -cost[i]):
        if feasible(frozenset(G | {i})) is False: G.add(i)
    C = full - G
    if not C: print("недостижимо даже со всеми мерами"); break
    K.append(C)
    print("   развилка: хотя бы одно из", [M[i][0] for i in sorted(C)], flush=True)
print(f"цена {value}, развилок {len(K)}, расчётов {calls}, {time.time()-t0:.0f}s")
# лишние развилки убрать
for c in list(K):
    rest = [k for k in K if k != c]
    save, K[:] = list(K), rest
    if hitting()[1] < value: K[:] = save
print("достаточно развилок:", len(K))
for c in K: print("  ", [M[i][0] for i in sorted(c)])
