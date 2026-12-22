"""Random plans of MS Project with leaves, crews by dates and started work: merged, then solved."""
import collections, logging, random, sys, time
logging.disable(logging.CRITICAL)
sys.path.insert(0, "/home/user/SynAPS-ProgramPlan")
from datetime import date, timedelta
from pathlib import Path
from tests.msproject_file import *
from tests.msproject_file import plan as pf
from synaps_programplan.io.mspdi import read_mspdi
from synaps_programplan.io.imported import ImportReport
from synaps_programplan.calendar import WorkCalendar
from synaps_programplan.merge import merge_projects
from synaps_programplan.model import TaskStatus
from synaps_programplan.planner import SolveConfig, plan
from synaps_programplan.conflicts import started_overloads
seed0, limit = int(sys.argv[1]), float(sys.argv[2])
P = Path(f"/tmp/claude-0/s/264486110037/scratchpad/avail/t{seed0}"); P.mkdir(exist_ok=True)
D = date(2026, 10, 5)  # Monday, the status date
iso = lambda n: (D + timedelta(days=n)).isoformat()
def one(seed):
    rnd = random.Random(seed)
    names = ["Иванов", "Петров", "Стенд", "Бригада"]
    projects, reports = [], []
    for k in range(rnd.randint(1, 2)):
        cals = [calendar(1, "Стандартный", week(5), *([exception("2026-11-04", "2026-11-04", "Праздник")] if rnd.random() < .5 else []))]
        res = []
        for u, n in enumerate(names, 1):
            ex, at = [], rnd.randint(-20, 30)
            for _ in range(rnd.randint(0, 6)):
                length = rnd.choice([0, 0, 1, 2, 4, 9, 13])
                ex.append(exception(iso(at), iso(at + length), rnd.choice(["Отпуск", "Ремонт", "x"])))
                at += length + rnd.randint(1, 25)
            cals.append(calendar(u + 1, n, "", *ex, base=1))
            units = 3 if n == "Бригада" else 1
            periods, at = [], -30
            if rnd.random() < .4:
                for _ in range(rnd.randint(1, 3)):
                    length = rnd.randint(5, 60)
                    periods.append(availability(iso(at), iso(at + length), rnd.choice([0.5, 1]) * units)); at += length + rnd.choice([1, 1, 15])
                periods.append(availability(iso(at), "2049-12-31", units))
            res.append(resource(u, n, units, u + 1, *periods))
        tasks, ass = [], []
        started = set()
        for u in range(1, rnd.randint(3, 9)):
            d = rnd.choice([1, 2, 5, 10, 20, 40]); a = rnd.randint(0, 60)
            who = rnd.sample(range(1, 5), rnd.randint(0, 2))
            links = [link(rnd.randint(1, u - 1))] if u > 1 and rnd.random() < .5 else []
            if rnd.random() < .3 and not (set(who) & started & {1, 2, 3}):
                left = rnd.randint(1, d); started |= set(who)
                tasks.append(task(u, 1, "2026-09-28", iso(a + d), d * 8, ActualStart="2026-09-28T09:00:00", PercentComplete=rnd.randint(0, 99), RemainingDuration=f"PT{left * 8}H0M0S"))
            else:
                tasks.append(task(u, 1, iso(a), iso(a + d * 7 // 5), d * 8, *links))
            ass += [assignment(u, w, (rnd.choice([1, 2, 3]) if w == 4 else rnd.choice([.5, 1])) if u not in () else 1) for w in who]
        path = P / f"{k}.xml"; path.write_text(pf(tasks, res, ass, cals, StatusDate="2026-10-05T18:00:00"), encoding="utf-8")
        rep = ImportReport(); projects.append(read_mspdi(path, code=f"p{k}", report=rep)); reports.append(rep)
    program, report = merge_projects(projects, program_id="p", name="п")
    return program, report, projects
seen = collections.Counter(); t0 = time.time(); seed = seed0; n = 0
while time.time() - t0 < limit:
    seed += 4; n += 1
    program, report, projects = one(seed)
    codes = {l.code for l in report.losses}
    for c in codes: seen[c] += 1
    cal = WorkCalendar.from_model(program.calendars[0])
    caps = {r.id: r.capacity_units for r in program.resources}
    # rows of one resource do not repeat a day with other units, and none is empty
    for r in program.resources:
        for row in program.capacity_exceptions:
            if row.resource_id == r.id:
                assert row.units_available < caps[r.id], (seed, row)
                assert cal.count_workdays(row.start, row.end) > 0, (seed, row)
    result = plan(program, SolveConfig(time_limit_s=3))
    seen["claim " + str(result.outcome.claim)] += 1
    begun = started_overloads(program)
    if begun: seen["begun"] += 1
    if bool(begun) == bool(result.outcome.ok) or (begun and result.outcome.claim.value != "INFEASIBLE"):
        seen["BAD"] += 1
        print("BAD", seed, result.outcome.claim, result.outcome.detail[:200], sorted(codes))
print(seed0, "programs", n, dict(seen))
