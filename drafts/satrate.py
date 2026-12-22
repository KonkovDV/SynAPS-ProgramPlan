"""satrate.py OUT lo hi budget presolve(0/1): the claimed optimum of each random model, one JSON line each."""
import json, sys, time
sys.path.insert(0, "drafts")
from satfuzz import build, run
out, lo, hi, budget, pre = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), float(sys.argv[4]), sys.argv[5] == "1"
t0 = time.time()
with open(out, "w") as f:
    for seed in range(lo, hi):
        if time.time() - t0 > budget: break
        st, v = run(build(seed), **({} if pre else {"cp_model_presolve": False}))
        f.write(json.dumps([seed, st, None if v is None else round(v, 3)]) + "\n")
