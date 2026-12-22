import sys, logging, time
logging.disable(logging.CRITICAL)
from concurrent.futures import ProcessPoolExecutor
from synaps_programplan.synthetic import SyntheticSpec, generate
from synaps_programplan.planner import SolveConfig, plan
def one(job):
    limit, seed = job
    prog = generate(SyntheticSpec(projects=4, seed=7, deadline_slack=3.0))
    t = time.time()
    r = plan(prog, SolveConfig(time_limit_s=limit, seed=seed))
    o, m = r.outcome, r.metadata
    return f"limit {limit:3} seed {seed:3}: {o.claim.value:9} proofs {o.proofs} gap {o.gap} late {r.kpi.tardiness_wd} finish {r.kpi.program_finish} {m['objective']} {m.get('second_look')} {time.time()-t:.0f}s"
if __name__ == "__main__":
    jobs = [(l, s) for l in (12, 20, 30) for s in (7, 42, 1, 2, 3)]
    with ProcessPoolExecutor(3) as pool:
        for line in pool.map(one, jobs):
            print(line, flush=True)
