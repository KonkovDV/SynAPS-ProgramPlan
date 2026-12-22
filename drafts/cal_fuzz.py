import random, sys
sys.path.insert(0, "/home/user/SynAPS-ProgramPlan")
from datetime import date, timedelta
from pathlib import Path
from tests.msproject_file import *
from tests.msproject_file import plan as pf
from synaps_programplan.io.mspdi import read_mspdi
from synaps_programplan.io.mpp import read_mpp
from synaps_programplan.io.calendars import dates
rnd = random.Random(int(sys.argv[1]))
D0 = date(2026, 10, 1)
iso = lambda n: (D0 + timedelta(days=n)).isoformat()
def month_end(n):
    d = D0 + timedelta(days=n)
    nxt = date(d.year + d.month // 12, d.month % 12 + 1, 1)
    return (nxt - timedelta(days=1)).isoformat()
def exc():
    if len(sys.argv) > 2:  # nothing that overlaps by ranges, recurrences to the end of a month
        if rnd.random() < .3:
            return singles(20)
        out = singles(0)
        for k in rnd.sample([1, 7, 2, 3, 4, 5, 6], rnd.randint(0, 3)):
            a = rnd.randint(0, 200)
            out.append(recurrence(k, iso(a), month_end(a + rnd.randint(20, 700))))
        return out
    out, at = [], 0
    for _ in range(rnd.randint(0, 5)):   # single ones, apart
        at += rnd.randint(1, 60); n = rnd.randint(0, 20)
        out.append(exception(iso(at), iso(at + n), "e", DAY if rnd.random() < .3 else (), Type=rnd.choice([1, 9]), Period=1)); at += n + 1
    kinds = [1, 7, 2, 3, 4, 5, 6]
    for k in rnd.sample(kinds, rnd.randint(0, 3)):
        a = rnd.randint(0, 200); b = a + rnd.randint(20, 700)
        f = {"Type": k}
        if k in (1, 7): f["Period"] = rnd.randint(2, 9)
        if k == 2: f |= {"Month": rnd.randint(0, 11), "MonthDay": rnd.randint(1, 31)}
        if k == 3: f |= {"MonthItem": rnd.randint(3, 9), "MonthPosition": rnd.randint(0, 4), "Month": rnd.randint(0, 11)}
        if k == 4: f |= {"Period": rnd.randint(1, 4), "MonthDay": rnd.randint(1, 31)}
        if k == 5: f |= {"Period": rnd.randint(1, 4), "MonthItem": rnd.randint(3, 9), "MonthPosition": rnd.randint(0, 4)}
        if k == 6: f |= {"Period": rnd.randint(1, 4), "DaysOfWeek": rnd.randint(1, 127)}
        out.append(exception(iso(a), iso(b), "r", DAY if rnd.random() < .4 else (), **f))
    return out
def singles(most):
    out, at = [], 0
    for _ in range(rnd.randint(0, 5)):
        at += rnd.randint(1, 60); n = rnd.randint(0, most)
        out.append(exception(iso(at), iso(at + n), "e", DAY if rnd.random() < .3 else (), Type=rnd.choice([1, 9]), Period=1)); at += n + 1
    return out
def recurrence(k, a, b):
    f = {"Type": k}
    if k in (1, 7): f["Period"] = rnd.randint(2, 9)
    if k == 2: f |= {"Month": rnd.randint(0, 11), "MonthDay": rnd.randint(1, 31)}
    if k == 3: f |= {"MonthItem": rnd.randint(3, 9), "MonthPosition": rnd.randint(0, 4), "Month": rnd.randint(0, 11)}
    if k == 4: f |= {"Period": rnd.randint(1, 4), "MonthDay": rnd.randint(1, 31)}
    if k == 5: f |= {"Period": rnd.randint(1, 4), "MonthItem": rnd.randint(3, 9), "MonthPosition": rnd.randint(0, 4)}
    if k == 6: f |= {"Period": rnd.randint(1, 4), "DaysOfWeek": rnd.randint(1, 127)}
    return exception(a, b, "r", DAY if rnd.random() < .4 else (), **f)
def wk():
    days = [k for k in range(1, 8) if rnd.random() < .5]
    return "".join(weekday(k, DAY if rnd.random() < .6 else ()) for k in days)
def spans():
    if rnd.random() < .6: return ""
    out, at = [], 0
    for _ in range(rnd.randint(1, 3)):
        at += rnd.randint(1, 100); n = rnd.randint(6, 60)
        out.append(f"<WorkWeek><TimePeriod><FromDate>{iso(at)}T00:00:00</FromDate><ToDate>{iso(at+n)}T23:59:00</ToDate></TimePeriod><Name>w</Name><WeekDays>{wk() or weekday(2, DAY)}</WeekDays></WorkWeek>"); at += n + 1
    return "<WorkWeeks>" + "".join(out) + "</WorkWeeks>"
N = 120
cals = [calendar(1, "c1", week(5), *exc())]
for u in range(2, N + 1):
    base = -1 if u <= 10 else rnd.randint(1, 10)
    days = week(rnd.randint(4, 7)) if base < 0 else wk()
    cals.append(calendar(u, f"c{u}", days, *exc(), base=base).replace("</Calendar>", spans() + "</Calendar>"))
res = [resource(u, f"r{u}", 1, u) for u in range(1, N + 1)]
p = Path(f"/tmp/claude-0/s/264486110037/scratchpad/cal/f{sys.argv[1]}.xml")
p.write_text(pf([task(1, 1, "2026-10-05", "2026-10-09", 40)], res, [], cals), encoding="utf-8")
a, b = read_mspdi(p, code="x"), read_mpp(p, code="x")
from java.time import LocalDate
from org.mpxj.reader import UniversalProjectReader
theirs = {str(c.getName()): c for c in UniversalProjectReader().read(str(p)).getCalendars()}
F, L = date(2026, 9, 1), date(2028, 12, 31)
n = bad = 0
for x in (a, b):
    for key, own in x.resource_calendars.items():
        sp, us = own.days(F, L), own.usual
        w = [d for d in dates(F, L) if ((sp[d].minutes if d in sp else us[d.weekday()]) > 0) != bool(theirs[own.name].isWorkingDate(LocalDate.of(d.year, d.month, d.day)))]
        n += 1
        if w: bad += 1; print("xml" if x is a else "mpp", key, own.name, w[:4], len(w))
print(sys.argv[1], "calendars", n, "differ", bad)
