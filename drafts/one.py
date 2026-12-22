import sys, logging
logging.disable(logging.CRITICAL)
sys.path.insert(0, ".")
from scripts.random_programs import random_program as make
from synaps_programplan import planner as P
force = eval(sys.argv[1])
real = P._verdict
def seen(config, answer, judged, look, unproven):
    print("   value", judged.value, "kernel bounds", [(P._objective_bound(s, config), s.result.status.value, s.restricted, s.result.metadata.get("scalarized_objective_bound")) for s in (answer.run, *answer.whole)], "second", look and (look.bound, look.no_plan, look.found is not None, round(look.work, 4), look.on_clock))
    return real(config, answer, judged, look, unproven)
P._verdict = seen
for seed in map(int, sys.argv[2:]):
    r = P.plan(make(seed, **force), P.SolveConfig(time_limit_s=2))
    print(seed, r.outcome.claim.value, r.outcome.proofs, r.metadata["skill_binding"])
