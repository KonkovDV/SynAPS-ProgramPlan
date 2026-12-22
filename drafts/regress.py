"""The solver regression of repro.py as a programme: does the kernel give the false optimum, does the second model catch it?"""
import sys, logging
logging.disable(logging.CRITICAL)
sys.path.insert(0, ".")
from datetime import date
from synaps_programplan import planner as P
from synaps_programplan.model import CapacityException, ExecutionMode, Demand, ExceptionReason, DependencyType
from tests.conftest import task, dep, program, stand, person, uses, needs
def mode(code, days, *demands): return ExecutionMode(code=code, duration_wd=days, demands=[d for group in demands for d in group])
def make():
    tasks = [
        task("a", 2, modes=[mode("m1", 2), mode("m2", 4, uses("h", 3), uses("s0"))]),
        task("b", 1, modes=[mode("m1", 1, uses("h", 8), uses("s0")), mode("m2", 3, uses("s1"))], earliest_start=date(2026, 10, 19)),
        task("c", 3, modes=[mode("m1", 3, uses("h", 6)), mode("m2", 5, uses("s1"))]),
        task("d", 1, modes=[mode("m1", 1), mode("m2", 3, uses("h", 8))]),
    ]
    links = [dep("a", "b", "FS", 0, max_lag_wd=0), dep("b", "c", "SF", 2), dep("c", "d")]
    res = [person("h", ["x"]).model_copy(update={"capacity_units": 8}), stand("s0"), stand("s1", 2)]
    from synaps_programplan.model import Skill
    return program(tasks, links, res, skills=["x"],
                   capacity_exceptions=[CapacityException(resource_id="s1", start=date(2026, 10, 19), end=date(2026, 10, 23), units_available=0, reason=ExceptionReason.MAINTENANCE)])
if __name__ == "__main__":
    prog = make()
    for look in (False, True):
        real = P._look_again
        if not look: P._look_again = lambda *a, **k: None
        r = P.plan(prog, P.SolveConfig(time_limit_s=5)); P._look_again = real
        print(look, r.outcome.claim.value, r.outcome.proofs, r.outcome.gap, r.outcome.detail, [(x.task_id, x.mode_code, x.start_index, x.end_index) for x in r.tasks], r.metadata.get("second_look"))
