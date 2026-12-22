import sys, logging, collections, time
logging.disable(logging.CRITICAL); sys.path.insert(0, ".")
from pydantic import ValidationError
from scripts.random_programs import random_program
from synaps_programplan import planner as P
real = P._kernel_solve; n = [0]
def counted(*a): n[0] += 1; return real(*a)
P._kernel_solve = counted
seen = collections.Counter(); t = time.time()
for seed in range(720000, 730000):
    if time.time() - t > 40: break
    try: prog = random_program(seed, changeover=True)
    except (ValidationError, ValueError): continue
    n[0] = 0; r = P.plan(prog, P.SolveConfig(time_limit_s=2)); seen[n[0]] += 1
    if n[0] >= 4: print(seed, n[0], r.outcome.claim.value, r.metadata.get("skill_binding"), len(prog.tasks)); 
print(dict(seen))
