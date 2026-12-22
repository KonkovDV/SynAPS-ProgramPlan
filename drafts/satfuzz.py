"""satfuzz.py lo hi budget: small random scheduling models; default CP-SAT against the same model without presolve."""
import random, sys, time, collections
from ortools.sat.python import cp_model
SWITCHES = {
    "no precedences in disjunctive": {"use_precedences_in_disjunctive_constraint": False},
    "no inprocessing probing": {"inprocessing_probing_dtime": 0.0},
    "no sat inprocessing": {"use_sat_inprocessing": False},
    "all feasible kept in presolve": {"keep_all_feasible_solutions_in_presolve": True},
    "no disjunctive in cumulative": {"use_disjunctive_constraint_in_cumulative": False},
    "strong propagation": {"use_strong_propagation_in_disjunctive": True},
    "dynamic precedence": {"use_dynamic_precedence_in_disjunctive": True},
}
def build(seed):
    r = random.Random(seed); m = cp_model.CpModel(); H = 60
    people = [r.choice([8, 10]) for _ in range(r.randint(1, 3))]; stands = [1] * r.randint(0, 2)
    caps = people + stands; use = [[] for _ in caps]; S, E = [], []
    n = r.randint(3, 7)
    for j in range(n):
        lo = r.choice([0, 0, 0, r.randint(1, 12)]); s = m.new_int_var(lo, H, f"s{j}"); e = m.new_int_var(lo, H, f"e{j}")
        ways = [r.randint(1, 5) for _ in range(r.choice([1, 2, 2, 3]))]; lits = []
        for i, size in enumerate(ways):
            x = m.new_bool_var(f"x{j}_{i}"); lits.append(x); m.add(e == s + size).only_enforce_if(x)
            iv = m.new_optional_interval_var(s, size, e, x, f"i{j}_{i}")
            for k, c in enumerate(caps):
                if r.random() < 0.35: use[k].append((iv, 1 if c == 1 else r.randint(2, c)))
        m.add_exactly_one(lits); S.append(s); E.append(e)
    for j in range(1, n):
        for i in r.sample(range(j), min(j, r.choice([0, 1, 1, 2]))):
            a, b = r.choice([(E[i], S[j]), (E[i], S[j]), (E[i], S[j]), (S[i], S[j]), (E[i], E[j]), (S[i], E[j])]); lag = r.choice([0, 0, 0, 1, 2, -1])
            m.add(b - a >= lag)
            if r.random() < 0.15: m.add(b - a <= lag + r.randint(0, 4))
    for k, c in enumerate(caps):
        ivs, qs = [iv for iv, _ in use[k]], [q for _, q in use[k]]
        for _ in range(r.choice([0, 0, 1])):
            ivs.append(m.new_fixed_size_interval_var(r.randint(0, 20), r.randint(1, 6), "closed")); qs.append(c)
        if ivs: m.add_cumulative(ivs, qs, c)
    late = []
    for j in range(n):
        if r.random() < 0.6 or j == n - 1:
            t = m.new_int_var(0, 200, f"l{j}"); m.add(t >= E[j] - r.choice([0, 0, r.randint(1, 15)])); late.append(t)
    m.minimize(sum(late)); return m
def run(m, **opts):
    s = cp_model.CpSolver(); s.parameters.num_workers = 1; s.parameters.max_time_in_seconds = 5
    for k, v in opts.items(): setattr(s.parameters, k, v)
    st = s.solve(m); return s.status_name(st), s.objective_value if st in (2, 4) else None
if __name__ == "__main__":
    lo, hi, budget = int(sys.argv[1]), int(sys.argv[2]), float(sys.argv[3]); t0 = time.time(); n = 0; wrong = []; left = collections.Counter()
    for seed in range(lo, hi):
        if time.time() - t0 > budget: break
        m = build(seed); n += 1
        a = run(m); b = run(m, cp_model_presolve=False, use_precedences_in_disjunctive_constraint=False)
        if "OPTIMAL" not in (a[0], b[0]) and "INFEASIBLE" not in (a[0], b[0]): continue
        if a != b:
            wrong.append((seed, a, b))
            for name, opts in SWITCHES.items():
                if run(m, **opts) != b: left[name] += 1
    print("models", n, "disagree", len(wrong), wrong[:6]); print("still wrong with", dict(left))
