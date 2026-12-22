"""Опыт: одна модель с мерами как булевыми переменными, минимум стоимости при сроке."""
import sys, logging, time, math
logging.disable(logging.CRITICAL)
from datetime import date, timedelta
from ortools.sat.python import cp_model
from synaps_programplan.synthetic import SyntheticSpec, generate
from synaps_programplan.model import OKRProgram
from synaps_programplan.levers import Adjustments
from synaps_programplan import second_model as sm

def measures():
    M = []
    # (id, cost, kind, payload)
    M.append(("stand1+1:2028H1", 60, "units", ("stand-1", 1, date(2028,1,1), date(2028,6,30))))
    M.append(("stand1+1:2027H2", 60, "units", ("stand-1", 1, date(2027,7,1), date(2027,12,31))))
    M.append(("stand1+1:2028H2", 60, "units", ("stand-1", 1, date(2028,7,1), date(2028,12,31))))
    M.append(("stand2+1:2028H1", 60, "units", ("stand-2", 1, date(2028,1,1), date(2028,6,30))))
    for s in ("designer", "electronics", "software", "systems", "technologist", "tester"):
        M.append((f"{s}+1", 40, "person", (s, date(2027,2,1), date(2028,12,31))))
    for okr in ("okr1", "okr2", "okr3", "okr4"):
        M.append((f"AI docs {okr}", 25, "faster", (okr, ("TZ", "EP", "TP", "RKD"), 0.7)))
    return M

def widened(p, M):
    data = p.model_dump()
    blocks = []  # (measure index, resource, units, from, to)  days when the units are there only with the measure
    for i, (mid, cost, kind, pay) in enumerate(M):
        if kind == "person":
            skill, a, b = pay
            rid = f"extra-{skill}"
            data["resources"].append(dict(id=rid, kind="PERSON", code=rid, name=f"+1 {skill}", capacity_units=10, skills=[skill]))
            H0, H1 = p.program.horizon_start, p.program.horizon_end
            if a > H0: data["capacity_exceptions"].append(dict(resource_id=rid, start=H0, end=a - timedelta(days=1), units_available=0, reason="OTHER"))
            if b < H1: data["capacity_exceptions"].append(dict(resource_id=rid, start=b + timedelta(days=1), end=H1, units_available=0, reason="OTHER"))
            blocks.append((i, rid, 10, a, b))
        elif kind == "faster":
            okr, stages, f = pay
            for t in data["tasks"]:
                if t["project_id"] == okr and t["id"].split(".")[1] in stages and t["duration_wd"] > 1:
                    d = t["duration_wd"]; fast = max(1, math.ceil(d * f - 1e-9))
                    if fast < d:
                        t["modes"] = [dict(code="own", duration_wd=d, demands=t["demands"]), dict(code=f"m{i}", duration_wd=fast, demands=t["demands"])]
                        t["demands"] = []; t["duration_wd"] = fast
        elif kind == "units":
            rid, u, a, b = pay
            blocks.append((i, rid, u, a, b))
    return OKRProgram.model_validate(data), blocks

class M2(sm._Model):
    def __init__(self, rules, blocks, M, by_name):
        self.blocks, self.M = blocks, M
        self.taken = None
        super().__init__(rules, by_name=by_name)
    def _capacity(self):
        m, rules = self.m, self.rules
        self.x = [m.new_bool_var(f"x:{k[0]}") for k in self.M]
        extra = {}
        for (i, rid, u, a, b) in self.blocks:
            extra.setdefault(rid, []).append((i, u, max(0, rules._on(a)), min(rules.size, rules._after(b))))
        for row, taken in self.loads.items():
            units = rules.units(row)
            kind, name = row
            members = [name] if kind in ("whole", "kept") else rules.members[name]
            add = [(i, u, s, e, rid) for rid in members for (i, u, s, e) in extra.get(rid, [])]
            total = list(units)
            spans, sizes = [s for s, _ in taken], [z for _, z in taken]
            for (i, u, s, e, rid) in add:
                if rid.startswith("extra-"):  # person: already in units
                    pass
                else:
                    for d in range(s, e): total[d] += u
                if e > s:
                    spans.append(m.new_optional_fixed_size_interval_var(s, e - s, self.x[i].negated(), f"no:{i}:{row}:{s}"))
                    sizes.append(u)
            most = max(total, default=0)
            for start, end, lost in sm._runs([most - left for left in total]):
                spans.append(m.new_fixed_size_interval_var(start, end - start, f"closed:{row}:{start}"))
                sizes.append(lost)
            m.add_cumulative(spans, sizes, most)
        for job_id, placed in self.placed.items():
            for way, lit in placed.ways:
                if way.code and way.code.startswith("m"):
                    m.add_implication(lit, self.x[int(way.code[1:])])

def solve(p, M, target, by_name=False, limit=60, workers=4, fixed=None):
    """target: dict task->end boundary index (hard) or None -> all dues on time"""
    wide, blocks = widened(p, M)
    rules = sm._Rules(wide, Adjustments(extra_hi=target or {}), "finish")
    model = M2(rules, blocks, M, by_name)
    if not model.possible: return "IMPOSSIBLE", None, None, 0
    m = model.m
    if target is None:
        for due in rules.dues:
            if due.boundary <= 0: continue
            for t in due.tasks: m.add(model._last_day(t) <= due.boundary)
    if fixed is not None:
        for i, x in enumerate(model.x): m.add(x == (i in fixed))
    else:
        m.minimize(sum(c * x for (_, c, _, _), x in zip(M, model.x)))
    s = cp_model.CpSolver(); s.parameters.num_workers = workers; s.parameters.max_time_in_seconds = limit; s.parameters.random_seed = 42
    t = time.time(); st = s.solve(m); dt = time.time() - t
    name = s.status_name(st)
    if st in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        S = [M[i][0] for i, x in enumerate(model.x) if s.boolean_value(x)]
        return name, S, (s.objective_value, s.best_objective_bound) if fixed is None else None, dt
    return name, None, s.best_objective_bound if fixed is None else None, dt


if __name__ == "__main__":
    p = generate(SyntheticSpec(projects=4, seed=7, deadline_slack=3.0))
    M = measures()
    rules = sm._Rules(p, Adjustments(), "finish")
    for due in rules.dues: print(due.tasks, due.boundary, rules.counter.date_of(rules.base + due.boundary - 1) if due.boundary else None)
    allm = frozenset(range(len(M)))
    print("everything allowed, fixed on:", solve(p, M, None, False, fixed=allm))
    print("nothing:", solve(p, M, None, False, fixed=frozenset()))
    print("all on time, groups:", solve(p, M, None, False))
    print("all on time, names :", solve(p, M, None, True))
