"""An independent feasibility model written from the domain rules, no compiler, no kernel."""
import sys, logging, collections, itertools, time
logging.disable(logging.CRITICAL)
sys.path.insert(0, "drafts")
from datetime import timedelta
from ortools.sat.python import cp_model
from gen import make
from pydantic import ValidationError
from synaps_programplan.calendar import WorkCalendar
from synaps_programplan.model import *
from synaps_programplan.planner import SolveConfig, plan
from synaps_programplan.checker import check_plan
from synaps_programplan.result import TaskPlan, Severity

def feasible(p, goal=None):
    cal = WorkCalendar.from_model(next(c for c in p.calendars if c.id == p.program.calendar_id))
    s0, H1 = p.program.planning_start, p.program.horizon_end
    first = min([s0] + [t.actual_start for t in p.tasks if t.actual_start] + [d for t in p.tasks for d in (t.planned_start,) if d]) - timedelta(days=5)
    days = [first + timedelta(days=i) for i in range((H1 - first).days + 1) if cal.is_workday(first + timedelta(days=i))]
    base = sum(d < s0 for d in days); N = len(days)
    on = lambda d: sum(x < d for x in days); after = lambda d: sum(x <= d for x in days)
    m = cp_model.CpModel(); S, E, picks = {}, {}, {}
    book = collections.defaultdict(list); cap = {r.id: r.capacity_units for r in p.resources}
    cals = {c.id: WorkCalendar.from_model(c) for c in p.calendars}; proj = {x.id: x for x in p.projects}
    chg = {(c.resource_id, c.from_state_id, c.to_state_id): c.duration_wd for c in p.changeovers}
    stands = {c.resource_id for c in p.changeovers}; state = {s.id: s.resource_id for s in p.stand_states}
    jobs = [t for t in p.tasks if t.stand_state_id and state[t.stand_state_id] in stands and t.status is not TaskStatus.DONE]
    lead = {t.id: m.new_int_var(0, 60, "lead" + t.id) for t in jobs if t.status is not TaskStatus.IN_PROGRESS}
    for t in p.tasks:
        if t.status is TaskStatus.DONE:
            S[t.id] = after(t.actual_finish) if t.duration_wd == 0 else on(t.actual_start); E[t.id] = after(t.actual_finish); continue
        ms = t.duration_wd == 0
        if t.status is TaskStatus.IN_PROGRESS:
            left = t.remaining_wd if t.remaining_wd is not None else t.duration_wd - max(0, base - on(t.actual_start))
            left = max(1, left); S[t.id] = on(t.actual_start); E[t.id] = m.new_int_var(base + left, base + left, "e"); begin = base; ways = [(None, left, t.demands)]
            b = m.new_int_var(base, base, "b")
        else:
            b = m.new_int_var(base + (1 if ms else 0), N, "s" + t.id); e = m.new_int_var(base, N, "e" + t.id); S[t.id] = b; E[t.id] = e
            ways = [(x.code, x.duration_wd, x.demands) for x in t.modes] or [(None, t.duration_wd, t.demands)]
            if t.earliest_start: m.add(b >= on(t.earliest_start) + (1 if ms else 0)) if not ms else m.add(b >= after(t.earliest_start) if cal.is_workday(t.earliest_start) else b >= on(t.earliest_start) + 1)
            ref = (t.planned_start, t.planned_finish) if t.planned_start and t.planned_finish else None
            if ref:
                r0 = after(ref[1]) if ms else on(ref[0])
                if t.pinned: m.add(b == r0)
                elif t.shift_limit_wd is not None: m.add(b >= r0 - t.shift_limit_wd); m.add(b <= r0 + t.shift_limit_wd)
        for bound in (t.deadline, t.latest_finish, proj[t.project_id].deadline):
            if bound: m.add(E[t.id] <= after(bound))
        lits = []
        for code, dur, ds in ways:
            skills = sorted({d.skill_id for d in ds if d.skill_id}) if dur else []
            for pick in itertools.product(*[[r.id for r in p.resources if s in r.skills] for s in skills]):
                who = dict(zip(skills, pick)); u = collections.Counter()
                for d in ds: u[d.resource_id or who[d.skill_id]] += d.units
                if any(q > cap[r] for r, q in u.items()): continue
                x = m.new_bool_var("w"); lits.append(x); picks[(t.id, len(lits))] = (x, code, who)
                m.add(E[t.id] == b + dur).only_enforce_if(x)
                if dur:
                    if t.id in lead:
                        L = lead[t.id]; bs = m.new_int_var(0, N, "bs"); sz = m.new_int_var(dur, dur + 60, "sz")
                        m.add(bs == b - L); m.add(sz == dur + L)
                        iv = m.new_optional_interval_var(bs, sz, E[t.id], x, "i")
                    else: iv = m.new_optional_interval_var(b, dur, E[t.id], x, "i")
                    for r, q in u.items(): book[r].append((iv, q))
        if not lits: return None
        m.add_exactly_one(lits)
    st = {t.id: t.status for t in p.tasks}
    for e in p.dependencies:
        if not e.hard or st[e.dst_task_id] is TaskStatus.DONE: continue
        de = e.type.value[1] == "F"
        if st[e.dst_task_id] is TaskStatus.IN_PROGRESS and not de: continue
        a = E[e.src_task_id] if e.type.value[0] == "F" else S[e.src_task_id]; b = E[e.dst_task_id] if de else S[e.dst_task_id]
        m.add(b - a >= e.lag_wd)
        if e.max_lag_wd is not None: m.add(b - a <= e.max_lag_wd)
    for r in p.resources:
        ivs, qs = [i for i, _ in book[r.id]], [q for _, q in book[r.id]]
        for k in range(base, N):
            av = r.capacity_units
            if r.calendar_id and not cals[r.calendar_id].is_workday(days[k]): av = 0
            for x in p.capacity_exceptions:
                if x.resource_id == r.id and x.start <= days[k] <= x.end: av = min(av, x.units_available)
            if av < r.capacity_units: ivs.append(m.new_fixed_size_interval_var(k, 1, "c")); qs.append(r.capacity_units - av)
        if ivs: m.add_cumulative(ivs, qs, r.capacity_units)
    for stand in sorted({state[t.stand_state_id] for t in jobs}):
        here = [t for t in jobs if state[t.stand_state_id] == stand]; arcs = []; inn = collections.defaultdict(list)
        g = lambda x, y: 0 if x.stand_state_id == y.stand_state_id else chg.get((stand, x.stand_state_id, y.stand_state_id), 0)
        for i, a in enumerate(here):
            arcs.append((0, i + 1, m.new_bool_var("f"))); arcs.append((i + 1, 0, m.new_bool_var("l")))
            for j, b in enumerate(here):
                if i == j: continue
                o = m.new_bool_var("o"); arcs.append((i + 1, j + 1, o)); inn[b.id].append((o, g(a, b)))
                sb = base if b.status is TaskStatus.IN_PROGRESS else S[b.id]
                m.add(sb >= E[a.id] + g(a, b)).only_enforce_if(o)
        m.add_circuit(arcs)
        for b in here:
            if b.id in lead: m.add(lead[b.id] == sum(o * q for o, q in inn[b.id]))
    if goal is not None:
        # the declared goal: summed lateness of dated and terminal work, no compiler involved
        live = lambda e: e.hard and st[e.dst_task_id] is not TaskStatus.DONE and st[e.src_task_id] is not TaskStatus.DONE and not (st[e.dst_task_id] is TaskStatus.IN_PROGRESS and e.type.value[1] == "S") and not (st[e.src_task_id] is TaskStatus.IN_PROGRESS and e.type.value[0] == "S")
        inner = {e.src_task_id for e in p.dependencies if live(e)}; late = []
        for t in p.tasks:
            if t.status is TaskStatus.DONE: continue
            due = t.due_date or (proj[t.project_id].due_date if t.id not in inner else None)
            if due is None and t.id in inner: continue
            ref = after(due) if due is not None else base
            ref = max(ref, base)
            x = m.new_int_var(0, 5000, "late" + t.id); m.add(x >= E[t.id] - ref); late.append(x)
        m.minimize(sum(late))
    sol = cp_model.CpSolver(); sol.parameters.max_time_in_seconds = 6; sol.parameters.num_workers = 1
    c = sol.solve(m)
    if goal is not None:
        return (sol.status_name(c), int(sol.objective_value) if c in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None, [(t.id, (after(t.due_date) if t.due_date else after(proj[t.project_id].due_date) if t.id not in inner and proj[t.project_id].due_date else base if t.id not in inner else None)) for t in p.tasks if t.status is not TaskStatus.DONE], base)
    if c not in (cp_model.OPTIMAL, cp_model.FEASIBLE): return sol.status_name(c)
    rows = []
    for t in p.tasks:
        if t.status is TaskStatus.DONE: s, f, code, who = t.actual_start, t.actual_finish, None, {}
        else:
            x = next(v for (tid, _), v in picks.items() if tid == t.id and sol.value(v[0])); code, who = x[1], x[2]
            e = sol.value(E[t.id]); f = days[e - 1]; s = t.actual_start if t.status is TaskStatus.IN_PROGRESS else (f if t.duration_wd == 0 else days[sol.value(S[t.id])])
        md = next((z for z in t.modes if z.code == code), None)
        rows.append(TaskPlan(task_id=t.id, project_id=t.project_id, name=t.name, start=s, finish=f, duration_wd=md.duration_wd if md else t.duration_wd, status=t.status,
            is_milestone=t.duration_wd == 0, mode_code=code, demand_ids=[d.resource_id or d.skill_id for d in md.demands] if md else [], bound=who, start_index=0, end_index=0))
    hard = [v.message for v in check_plan(p, rows) if v.severity is Severity.HARD]
    return "PLAN" if not hard else "plan fails check: " + hard[0][:90]

def lateness(p, r, facts):
    """The same sum for the product's plan, from its rows."""
    refs, base = facts
    end = {x.task_id: x.end_index for x in r.tasks}
    return sum(max(0, end[t] - max(0, ref - base)) for t, ref in refs if ref is not None)
if __name__ == "__main__":
    t0 = time.time(); c = collections.Counter(); ex = collections.defaultdict(list)
    for seed in range(int(sys.argv[1]), int(sys.argv[2])):
        if time.time() - t0 > float(sys.argv[3]): print("stopped", seed); break
        try: p = make(seed, project_deadline=False, **({"modes": True, "refs": True} if seed % 3 == 0 else {}))
        except (ValidationError, ValueError): continue
        try: r = plan(p, SolveConfig(time_limit_s=1))
        except ValueError as exc:
            if "nothing left to plan" not in str(exc): c["PLAN VALUE ERROR"] += 1; ex["PLAN VALUE ERROR"].append((seed, str(exc)[:200]))
            continue
        if not r.outcome.ok: c["no plan " + r.outcome.claim.value] += 1; continue
        name, best, refs, base = feasible(p, goal=True)
        mine = lateness(p, r, (refs, base))
        kind = r.metadata["skill_binding"] + " " + r.outcome.claim.value
        if name != "OPTIMAL": c["independent model unfinished"] += 1; continue
        if mine < best: k = "BETTER THAN THE INDEPENDENT OPTIMUM"
        elif mine == best: k = kind + ", lateness is the optimum"
        elif r.outcome.claim.value == "OPTIMAL": k = "FALSE OPTIMAL"
        else: k = kind + ", a better plan exists"; 
        if r.outcome.claim.value == "FEASIBLE" and mine > best and r.outcome.gap is not None:
            H = r.metadata["axis_days"] + 1
            if best * H < (1 - r.outcome.gap - 1e-4) * mine * H - H: k = "GAP TOO SMALL"
        c[k] += 1; ex[k].append((seed, mine, best, r.outcome.gap, r.outcome.detail[:60]))
    for k, v in sorted(c.items()): print(f"{v:5d} {k}")
    for k, v in ex.items():
        if k.isupper() or "better plan" in k: print(k, v[:5])
