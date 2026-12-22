import sys, logging, time
logging.disable(logging.CRITICAL)
sys.path.insert(0, ".")
from scripts.random_programs import random_program as make
from synaps_programplan import planner as P
from synaps_programplan.publish import attestation_error
from synaps_programplan.wording import verdict
for seed, force in ((510627, {"changeover": True}), (510867, {"changeover": True}), (511499, {"changeover": True}), (500692, {}), (70798, {})):
    prog = make(seed, **force)
    for limit in (2, 8):
        t = time.time(); r = P.plan(prog, P.SolveConfig(time_limit_s=limit)); o = r.outcome
        print(seed, limit, o.claim.value, "proofs", o.proofs, "gap", o.gap, r.metadata.get("skill_binding"), r.metadata.get("second_look"),
              (r.kpi.tardiness_wd, r.kpi.program_finish) if r.kpi else None, f"{time.time()-t:.1f}s", o.detail[:90], attestation_error(prog, r) if o.ok else "")
