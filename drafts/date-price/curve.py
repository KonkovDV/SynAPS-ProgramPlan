import json, sys, time, logging
logging.disable(logging.CRITICAL)
from synaps_programplan.model import OKRProgram
from synaps_programplan.result import PlanResult
from synaps_programplan.measures import MeasureList
from synaps_programplan.planner import SolveConfig
from synaps_programplan.price import Pricing
S = "/tmp/claude-0/s/264486110037/scratchpad/show"
p = OKRProgram.model_validate_json(open(f"{S}/program.json").read())
accepted = PlanResult.model_validate_json(open(f"{S}/plan_A.json").read())
measures = MeasureList.model_validate_json(open("/tmp/claude-0/s/264486110037/scratchpad/price/measures_demo.json").read())
t = time.time()
pr = Pricing(p, accepted, measures.measures, sys.argv[1], SolveConfig(time_limit_s=10))
print("сегодня", pr.today)
for a in pr.curve():
    print(f"[{time.time()-t:5.0f}s, вопросов {pr.asked}] до {a.by}: не меньше {a.least}, найдено {a.cost} {a.measures} -> {a.finish} {a.plan.outcome.claim if a.plan else None}")
    for f in a.forks:
        print("      ", " или ".join(f.measures) or "НИКАК", "| доказали", f.proofs, "|", "" if f.paper is None else (f"окно {f.paper.name}: нужно {f.paper.need}, есть {f.paper.have}, работ {len(f.paper.shares)}" if hasattr(f.paper, "shares") else f"цепочка из {len(f.paper.steps)}: нужно {f.paper.need}, есть {f.paper.have}"))
print(f"{time.time()-t:.0f}s, вопросов {pr.asked}")
