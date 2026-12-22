"""scale_try.py LIMIT size size …: the planner on the programmes of bench_scale, with the time and gain of the second model."""
import sys, time, logging, resource
logging.disable(logging.CRITICAL)
from datetime import date
from synaps_programplan import planner as P, second_model as S
from synaps_programplan.synthetic import SyntheticSpec, generate
limit = int(sys.argv[1]); real = P.second_look
def spy(program, levers, objective, plan, **kw):
    rules = S._Rules(program, levers, objective); before = plan and rules.score(plan)
    looks = S._LOOKS; t0 = time.time(); out = None
    # one look at a time, only to time them
    solve = S.cp_model.CpSolver.solve
    def timed(self, m, *a):
        t = time.time(); r = solve(self, m, *a)
        print(f"     look: {time.time()-t:.1f}s det {self.response_proto.deterministic_time:.1f} status {self.status_name(r)} obj {self.objective_value if r in (2,4) and m.has_objective() else None} bound {self.best_objective_bound if m.has_objective() else None}", flush=True); return r
    S.cp_model.CpSolver.solve = timed
    try: out = real(program, levers, objective, plan, **kw)
    finally: S.cp_model.CpSolver.solve = solve
    after = rules.score(out.found) if out.found else None
    print(f"   choices {rules.choices} second look {time.time()-t0:.1f}s before {before} after {after} bound {out.bound} on_clock {out.on_clock}", flush=True); return out
P.second_look = spy
rk = P.solve_schedule
def ks(*a, **k):
    t = time.time(); r = rk(*a, **k); print(f"     kernel {time.time()-t:.1f}s {r.status.value} {k.get('solver_config')}", flush=True); return r
P.solve_schedule = ks
for n in map(int, sys.argv[2:]):
    prog = generate(SyntheticSpec(projects=n, tasks_per_stage=6, people_per_skill=max(2, n//2), stands=max(2, n//3), vacations=n, maintenance=max(1, n//4), deadline_slack=3.0, horizon_end=date(2031,12,26)))
    t = time.time(); r = P.plan(prog, P.SolveConfig(time_limit_s=limit, seed=42)); dt = time.time() - t
    o = r.outcome
    print(n, len(prog.tasks), f"{dt:.1f}s", o.claim.value, o.proofs, o.gap, o.detail, r.metadata.get("skill_binding"), r.metadata.get("second_look"), "det", r.metadata["determinism_violated"], "tard", r.kpi and r.kpi.tardiness_wd, r.kpi and r.kpi.program_finish, "rss MB", resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024, flush=True)
