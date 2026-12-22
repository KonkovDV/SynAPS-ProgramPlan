"""A reserve never bans: without hard dates a programme with a plan has one under the reserve too."""
import collections, logging, random, sys, time
logging.disable(logging.CRITICAL)
sys.path.insert(0, ".")
from pydantic import ValidationError
from scripts.random_programs import random_program as make
from synaps_programplan import planner as P
from synaps_programplan.levers import Adjustments
from synaps_programplan.model import OKRProgram
lo, budget, free = int(sys.argv[1]), float(sys.argv[2]), sys.argv[3] == "free"
def strip(prog):
    data = prog.model_dump()
    for t in data["tasks"]:
        t["deadline"] = t["latest_finish"] = t["shift_limit_wd"] = None
        if t["status"] == "PLANNED": t["pinned"] = False
    for p in data["projects"]: p["deadline"] = None
    for d in data["dependencies"]: d["max_lag_wd"] = None
    data["freeze"]["freeze_until"] = None
    return OKRProgram.model_validate(data)
count, show, t0, seed = collections.Counter(), [], time.time(), lo
while time.time() - t0 < budget:
    seed += 1
    try:
        prog = make(seed)
        if free: prog = strip(prog)
    except (ValidationError, ValueError): continue
    rng = random.Random(seed)
    levers = Adjustments(capacity_scale={r.id: rng.choice([0.2, 0.5, 0.8]) for r in prog.resources if r.capacity_units > 1})
    try:
        base = P.plan(prog, P.SolveConfig(time_limit_s=2))
        kept = P.plan(prog, P.SolveConfig(time_limit_s=2), adjustments=levers)
    except ValueError: continue
    key = f"{base.outcome.claim.value} -> {kept.outcome.claim.value}"
    count[key] += 1
    if base.outcome.ok and not kept.outcome.ok: show.append((seed, kept.outcome.detail[:120]))
print(dict(count)); print(show[:6])
