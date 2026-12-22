"""Calendars of Primavera: ours against MPXJ on random files."""
import random, sys
sys.path.insert(0, "/home/user/SynAPS-ProgramPlan")
from datetime import date, timedelta
from pathlib import Path
from tests.xer_file import DAY, assignment, calendar, days, plan, resource, task
from synaps_programplan.io.xer import read_xer
from synaps_programplan.io.mpp import _read_project
from synaps_programplan.io.calendars import dates
seed = int(sys.argv[1]); rnd = random.Random(seed)
D0 = date(2026, 10, 1)
SH = [(), (), DAY, (("08:00", "12:00"),), (("00:00", "00:00"),), (("20:00", "00:00"), ("00:00", "04:00"))]
def excs(): return {(D0 + timedelta(days=rnd.randint(0, 700))).isoformat(): rnd.choice(SH) for _ in range(rnd.randint(0, 12))}
N = 150; cals = []
for u in range(1, N + 1):
    more = {} if u <= 10 or rnd.random() < .4 else {"base_clndr_id": rnd.randint(1, 10)}
    data = days(rnd.randint(1, 7), excs())
    if rnd.random() < .15: data = ""; more["week_hr_cnt"] = rnd.choice([40, 48, 56, 24, ""])
    if data and rnd.random() < .3: data = data.replace("(0||Exceptions", "\x7f\x7f  (0||VIEW(ShowTotal|N)())\x7f\x7f  (0||Exceptions").replace(")(", ")\x7f\x7f   (") if rnd.random() < .5 else data.replace("s|09:00|f|13:00", "f|13:00|s|09:00")
    cals.append(calendar(u, f"c{u}", data, **more))
tasks = [task(1)]
p = Path(f"/tmp/claude-0/s/264486110037/scratchpad/cal/x{seed}.xer")
p.write_text(plan(tasks, [], [resource(u, f"r{u}", clndr_id=u) for u in range(1, N + 1)], [assignment(1, u) for u in range(1, N + 1)], cals), encoding="cp1251")
(own,), _ = read_xer(p)
theirs = {str(c.getName()): c for c in _read_project(p).getCalendars()}
from java.time import LocalDate
F, L = date(2026, 9, 1), date(2028, 10, 31)
bad = 0
for c in own.resource_calendars.values():
    sp, us = c.days(F, L), c.usual
    w = [d for d in dates(F, L) if ((sp[d].minutes if d in sp else us[d.weekday()]) > 0) != bool(theirs[c.name].isWorkingDate(LocalDate.of(d.year, d.month, d.day)))]
    if w:
        bad += 1
        if bad < 4: print(c.name, [str(x) for x in w[:5]], len(w), c.week, "base", c.base and c.base.name, repr(cals[int(c.name[1:]) - 1]["clndr_data"][:160]), cals[int(c.name[1:]) - 1].get("week_hr_cnt"))
print(seed, "calendars", len(own.resource_calendars), "differ", bad)
