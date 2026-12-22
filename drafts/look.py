"""The product with its second look on random programmes: verdicts, proofs, contradictions, gate, time."""
import sys, logging, collections, time, random
logging.disable(logging.CRITICAL)
sys.path.insert(0, ".")
from pydantic import ValidationError
from scripts.random_programs import random_program as make
from synaps_programplan import planner as P
from synaps_programplan.levers import Adjustments, adjustments_of
from synaps_programplan.publish import attestation_error
from synaps_programplan.second_model import _Rules
lo, hi, budget = int(sys.argv[1]), int(sys.argv[2]), float(sys.argv[3])
force = eval(sys.argv[4]) if len(sys.argv) > 4 else {}; kind = sys.argv[5] if len(sys.argv) > 5 else "finish"
count = collections.Counter(); show = collections.defaultdict(list); spent = [0.0, 0.0]; t0 = time.time(); n = 0
look = P.second_look
def timed(*a, **k):
    t = time.time(); out = look(*a, **k); spent[1] += time.time() - t; return out
P.second_look = timed
for seed in range(lo, hi):
    if time.time() - t0 > budget: print("stopped at", seed); break
    try: prog = make(seed, **force)
    except (ValidationError, ValueError): continue
    rng = random.Random(seed); levers = Adjustments(); objective = kind if kind in ("stability", "due") else "finish"
    if kind == "reserve": levers = Adjustments(capacity_scale={r.id: rng.choice([0.5, 0.8]) for r in prog.resources if r.capacity_units > 1})
    try: res = P.plan(prog, P.SolveConfig(time_limit_s=2, objective=objective), adjustments=levers)
    except ValueError: continue
    n += 1; o = res.outcome
    key = f"{o.claim.value} proofs {o.proofs} {res.metadata.get('skill_binding', '')}"; count[key] += 1
    if o.claim.value in ("FEASIBLE", "ERROR", "REJECTED") or o.proofs == 1: show[key].append((seed, o.gap, o.detail[:70]))
    if o.ok:
        error = attestation_error(prog, res)
        if error: count["GATE"] += 1; show["GATE"].append((seed, error[:200]))
        rules = _Rules(prog, adjustments_of(res), objective); pass
        comp_value = None
    if "wrong" in o.detail: count["CONTRADICTION"] += 1; show["CONTRADICTION"].append((seed, o.detail))
print(f"{n} programmes, {time.time()-t0:.0f}s, second look {spent[1]:.1f}s")
for k, v in sorted(count.items()): print(f"{v:6d}  {k}", show[k][:4] if show[k] else "")
