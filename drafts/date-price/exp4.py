"""Есть ли у развилки простое арифметическое доказательство: окно, ресурс, набор работ."""
import sys, json, time
sys.path.insert(0, "/tmp/claude-0/s/264486110037/scratchpad/price")
from exp1 import *
from synaps_programplan.model import DependencyType, event_day
S = "/tmp/claude-0/s/264486110037/scratchpad/show"
p = OKRProgram.model_validate(json.load(open(f"{S}/program.json")))
plan = json.load(open(f"{S}/plan_A.json"))
ends = {r["task_id"]: r["end_index"] for r in plan["tasks"]}
M = measures(); names = [m[0] for m in M]
rules0 = sm._Rules(p, Adjustments(), "finish")
fin = {q.id: max(ends[t.id] for t in p.tasks if t.project_id == q.id) for q in p.projects}
def caps_for(okr, D):
    caps = {}
    for t in p.tasks:
        if t.project_id != okr:
            caps[t.id] = fin[t.project_id]
            if t.due_date is not None: caps[t.id] = min(caps[t.id], max(ends[t.id], rules0._after(t.due_date)))
        else: caps[t.id] = D
    return caps
def rules_with(okr, D, taken):
    """программа, где действуют только меры taken"""
    sub = [m for i, m in enumerate(M) if i in taken]
    wide, blocks = widened(p, sub)
    data = wide.model_dump()
    # «units»: ёмкость больше только в окне
    from synaps_programplan.model import CapacityException
    for (i, rid, u, a, b) in blocks:
        if rid.startswith("extra-"): continue
        r = next(r for r in data["resources"] if r["id"] == rid)
        base = r["capacity_units"]; r["capacity_units"] = base + u
        # для опыта: одна мера на ресурс
        data["capacity_exceptions"].append(dict(resource_id=rid, start=p.program.horizon_start, end=a - timedelta(days=1), units_available=base, reason="OTHER"))
        data["capacity_exceptions"].append(dict(resource_id=rid, start=b + timedelta(days=1), end=p.program.horizon_end, units_available=base, reason="OTHER"))
    return sm._Rules(OKRProgram.model_validate(data), Adjustments(extra_hi=caps_for(okr, D)), "finish")
def windows(rules):
    """самое раннее начало и самый поздний конец по связям и окнам"""
    tasks = {t.id: t for t in rules.program.tasks}
    dur = {j.id: min(w.days for w in j.ways) for j in rules.jobs.values()}
    lo = {j.id: j.lo for j in rules.jobs.values()}; hi = {j.id: j.hi for j in rules.jobs.values()}
    edges = [e for e in rules.program.dependencies if e.hard and e.src_task_id in dur and e.dst_task_id in dur]
    for _ in range(len(dur) + 2):
        changed = False
        for e in edges:
            a, b = e.src_task_id, e.dst_task_id
            g = e.lag_wd + event_day(e, tasks[a], tasks[b])
            fe = e.type in (DependencyType.FS, DependencyType.FF); ie = e.type in (DependencyType.FF, DependencyType.SF)
            # anchor(b) >= anchor(a) + g
            v = lo[a] + (dur[a] if fe else 0) + g - (dur[b] if ie else 0)
            if v > lo[b]: lo[b] = v; changed = True
            w = hi[b] - (0 if ie else dur[b]) - g + (0 if fe else dur[a])
            if w < hi[a]: hi[a] = w; changed = True
        if not changed: break
    return lo, hi, dur
def certificate(rules):
    lo, hi, dur = windows(rules)
    for t in lo:
        if lo[t] + dur[t] > hi[t]: return ("path", t, lo[t], dur[t], hi[t])
    rows = {}
    for job in rules.jobs.values():
        for row in {r for w in job.ways for r in ([("whole", n) for n in w.named] + list(rules.rows(w)))}:
            e = min((w.days, ({**{("whole", n): u for n, u in w.named.items()}, **rules.rows(w)}).get(row, 0)) for w in job.ways)
            units = min(({**{("whole", n): u for n, u in w.named.items()}, **rules.rows(w)}).get(row, 0) for w in job.ways)
            if units and dur[job.id]: rows.setdefault(row, []).append((job.id, units))
    best = None
    for row, jobs in rows.items():
        cap = rules.units(row); pre = [0]
        for c in cap: pre.append(pre[-1] + c)
        A = sorted({lo[j] for j, _ in jobs} | {hi[j] - dur[j] for j, _ in jobs}); B = sorted({hi[j] for j, _ in jobs} | {lo[j] + dur[j] for j, _ in jobs})
        for a in A:
            for b in B:
                if b <= a: continue
                need = 0; who = []
                for j, u in jobs:
                    d = min(dur[j], b - a, max(0, lo[j] + dur[j] - a), max(0, b - (hi[j] - dur[j])))
                    if d > 0: need += d * u; who.append((j, d, u))
                have = pre[b] - pre[a]
                if need > have and (best is None or (need - have) / have > best[0]):
                    best = ((need - have) / max(1, have), row, a, b, need, have, who)
    return best
day = lambda k: rules0.counter.date_of(rules0.base + k)
if __name__ == "__main__":
    full = set(range(len(M)))
    idx = {n: i for i, n in enumerate(names)}
    tests = [("okr2", date(2028,3,2), [["AI docs okr2"], ["stand2+1:2028H1", "AI docs okr1"], ["stand2+1:2028H1", "technologist+1"], ["stand1+1:2028H1", "stand1+1:2027H2"]]),
             ("okr2", date(2028,8,3), [["stand2+1:2028H1", "AI docs okr2"], ["stand1+1:2028H1", "stand1+1:2027H2", "stand2+1:2028H1", "AI docs okr1", "AI docs okr4"]]),
             ("okr2", date(2028,1,25), [[]])]
    for okr, d, forks in tests:
        for f in forks:
            r = rules_with(okr, rules0._after(d), full - {idx[x] for x in f})
            t = time.time(); c = certificate(r)
            if c is None: print(okr, d, f, "-> простого доказательства нет", f"{time.time()-t:.2f}s")
            elif c[0] == "path": print(okr, d, f, "-> цепочка:", c)
            else: print(okr, d, f, "->", c[1], day(c[2]), "…", day(c[3]-1), "нужно", c[4], "есть", c[5], "работ", len(c[6]), f"{time.time()-t:.2f}s")
