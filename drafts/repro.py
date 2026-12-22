"""The shrunk model by hand: four jobs, each done in one of two ways."""
import sys
from ortools.sat.python import cp_model
def build(resource="cumulative", fixed=True, slim=False):
    m = cp_model.CpModel(); H = 25
    def job(name, ways, lo=0):
        s = m.new_int_var(lo, H, "s" + name); e = m.new_int_var(lo, H, "e" + name); lits = []; ivs = []
        for i, size in enumerate(ways):
            x = m.new_bool_var(f"{name}{i}"); lits.append(x); m.add(e == s + size).only_enforce_if(x)
            ivs.append(m.new_optional_interval_var(s, size, e, x, f"i{name}{i}"))
        m.add_exactly_one(lits); return s, e, lits, ivs
    a, b, c, d = job("a", (2, 4)), job("b", (1, 3), lo=10), job("c", (3, 5)), job("d", (1, 3))
    m.add(b[0] == a[1]); m.add(c[1] - b[0] >= 2); m.add(d[0] >= c[1])
    m.add_cumulative([a[3][0], b[3][0], c[3][0], d[3][1]], [3, 8, 6, 8], 8)       # one person
    m.add_cumulative([a[3][1], b[3][0]], [1, 1], 1)                                  # stand 0
    if fixed:
        m.add_cumulative([b[3][1], c[3][1]] + [m.new_fixed_size_interval_var(10, 5, "closed")], [1, 1, 2], 2)
    late = m.new_int_var(0, 100, "late"); m.add(late >= d[1]); m.minimize(late)
    return m
def run(m, **opts):
    s = cp_model.CpSolver(); s.parameters.num_workers = 1; s.parameters.max_time_in_seconds = 10
    for k, v in opts.items(): setattr(s.parameters, k, v)
    st = s.solve(m); return s.status_name(st), s.objective_value if st in (2, 4) else None
if __name__ == "__main__":
    for fixed in (True, False):
        m = build(fixed=fixed); print("fixed", fixed, "presolve", run(m), "no presolve", run(m, cp_model_presolve=False))
    m = build()
    for opts in ({"keep_all_feasible_solutions_in_presolve": True}, {"max_presolve_iterations": 1}, {"cp_model_probing_level": 0}, {"symmetry_level": 0}, {"presolve_use_bva": False},
                 {"cp_model_use_sat_presolve": False}, {"use_sat_inprocessing": False}, {"infer_all_diffs": False}, {"find_big_linear_overlap": False}, {"presolve_extract_integer_enforcement": True},
                 {"merge_no_overlap_work_limit": 0.0}, {"merge_at_most_one_work_limit": 0.0}, {"presolve_substitution_level": 0}, {"presolve_probing_deterministic_time_limit": 0.0},
                 {"search_branching": 2}, {"use_disjunctive_constraint_in_cumulative": False}, {"use_precedences_in_disjunctive_constraint": False}, {"use_objective_lb_search": True}):
        try: print(opts, run(m, **opts))
        except Exception as exc: print(opts, "ERR", exc)

    print("-- presolve and search switches, one at a time and with other settings")
    for opts in ({"cp_model_presolve": True, "random_seed": 1}, {"random_seed": 2}, {"random_seed": 42}, {"num_workers": 8}, {"linearization_level": 2}, {"linearization_level": 0},
                 {"use_precedences_in_disjunctive_constraint": False}, {"use_strong_propagation_in_disjunctive": True}, {"use_dynamic_precedence_in_disjunctive": True},
                 {"use_hard_precedences_in_cumulative": True}, {"use_overload_checker_in_cumulative": True}, {"exploit_all_precedences": True},
                 {"use_disjunctive_constraint_in_cumulative": False}, {"inprocessing_probing_dtime": 0.0}, {"inprocessing_minimization_dtime": 0.0}, {"inprocessing_dtime_ratio": 0.0}):
        try: print(opts, run(m, **opts))
        except Exception as exc: print(opts, "ERR", str(exc)[:80])
