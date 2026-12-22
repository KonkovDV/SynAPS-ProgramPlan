import sys, logging, time
logging.disable(logging.CRITICAL)
from synaps_programplan.synthetic import SyntheticSpec, generate
from synaps_programplan import scenarios as SC
from synaps_programplan.planner import SolveConfig
from synaps_programplan.publish import attestation_error
limit = int(sys.argv[1]); n = int(sys.argv[2]) if len(sys.argv) > 2 else 4; what_if = len(sys.argv) > 3
prog = generate(SyntheticSpec(projects=n, seed=7, deadline_slack=3.0))
t = time.time()
res = SC.run_scenarios(prog, SolveConfig(time_limit_s=limit)); spent = time.time() - t
for r in res.plans:
    o = r.outcome; k = r.kpi
    print(f"{r.scenario_id:4} {o.claim.value:9} proofs {o.proofs} gap {o.gap} late {k.tardiness_wd if k else None} finish {k.program_finish if k else None} {r.metadata.get('skill_binding')} {r.metadata.get('second_look')} det {r.metadata.get('determinism_violated')} {o.detail[:80]}", attestation_error(prog, r) if o.ok else "")
print(f"limit {limit}: {spent:.0f}s")
