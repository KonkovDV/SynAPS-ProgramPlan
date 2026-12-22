"""Random small programmes that use every feature of the model."""
from __future__ import annotations
import random
from datetime import date, timedelta
from synaps_programplan.model import *

START = date(2026, 10, 5)

def workdays(cal, start, n):
    from synaps_programplan.calendar import WorkCalendar
    c = WorkCalendar.from_model(cal)
    out, d = [], start
    step = 1 if n >= 0 else -1
    need = abs(n) + 1
    while len(out) < need:
        if c.is_workday(d):
            out.append(d)
        d += timedelta(days=step)
    return out[-1]

def make(seed: int, **force) -> OKRProgram:
    r = random.Random(seed)
    on = lambda name, p: force.get(name, r.random() < p)
    base = r.choice([CalendarBase.FIVE_DAY, CalendarBase.FIVE_DAY, CalendarBase.RU_PRODUCTION, CalendarBase.SEVEN_DAY])
    cal = Calendar(id="cal", base=base)
    cals = [cal]
    if on("own_calendar", 0.15):
        cals.append(Calendar(id="own", base=CalendarBase.FIVE_DAY, extra_holidays=[START + timedelta(days=i) for i in (1, 2, 8)]))
    nproj = r.randint(1, 3)
    projects = []
    for i in range(nproj):
        projects.append(Project(id=f"p{i}", code=f"P{i}", name=f"P{i}", priority=r.choice([500, 500, 700]),
            due_date=START + timedelta(days=r.randint(5, 60)) if on("project_due", 0.3) else None,
            deadline=START + timedelta(days=r.randint(60, 200)) if on("project_deadline", 0.15) else None))
    skills = [f"s{i}" for i in range(r.randint(1, 3))]
    resources = []
    stands = []
    for i in range(r.randint(1, 2)):
        stands.append(f"st{i}")
        resources.append(Resource(id=f"st{i}", kind=ResourceKind.STAND, code=f"ST{i}", name=f"st{i}", capacity_units=r.choice([1, 1, 2])))
    people = []
    crew = r.randint(2, 4); crew = force.get('people', crew)
    for i in range(crew):
        people.append(f"h{i}")
        resources.append(Resource(id=f"h{i}", kind=ResourceKind.PERSON, code=f"H{i}", name=f"h{i}", capacity_units=r.choice([10, 10, 8]),
            skills=sorted(r.sample(skills, r.randint(1, len(skills)))),
            calendar_id="own" if len(cals) > 1 and r.random() < 0.4 else None))
    cap = {x.id: x.capacity_units for x in resources}
    held = {s: max([x.capacity_units for x in resources if s in x.skills], default=0) for s in skills}
    changeover = on("changeover", 0.35)
    states, changes = [], []
    if changeover:
        states = [StandState(id=f"q{i}", resource_id="st0", code=f"q{i}") for i in range(r.randint(2, 3))]
        for a in states:
            for b in states:
                if a.id != b.id and r.random() < 0.85:
                    changes.append(Changeover(resource_id="st0", from_state_id=a.id, to_state_id=b.id, duration_wd=r.randint(0, 3)))
        if not changes:
            states, changeover = [], False
    n = r.randint(3, 8); n = force.get('tasks', n)
    exceptions = []
    if on("exceptions", 0.5):
        for _ in range(r.randint(1, 3)):
            res = r.choice(resources)
            s = START + timedelta(days=r.randint(0, 30))
            exceptions.append(CapacityException(resource_id=res.id, start=s, end=s + timedelta(days=r.randint(0, 9)),
                units_available=r.choice([0, 0, res.capacity_units // 2]), reason=r.choice(list(ExceptionReason))))
    def demands(stand_ok=True):
        out = []
        if stand_ok and r.random() < 0.5:
            out.append(Demand(resource_id=r.choice([s for s in stands if not (changeover and s == "st0")] or stands), units=1))
        for _ in range(r.randint(0, 2)):
            if r.random() < 0.5:
                who = r.choice(people)
                out.append(Demand(resource_id=who, units=r.randint(2, min(10, cap[who]))))
            else:
                s = r.choice(skills)
                if held[s]:
                    out.append(Demand(skill_id=s, units=r.randint(2, held[s])))
        by, final = {}, []
        for d in out:   # a named resource must hold the sum
            if d.resource_id:
                if by.get(d.resource_id, 0) + d.units > cap[d.resource_id]:
                    continue
                by[d.resource_id] = by.get(d.resource_id, 0) + d.units
            else:
                k = "~" + d.skill_id
                if by.get(k, 0) + d.units > held[d.skill_id]:
                    continue
                by[k] = by.get(k, 0) + d.units
            final.append(d)
        return final
    tasks = []
    statuses = on("statuses", 0.35)
    refs = on("refs", 0.5)
    for i in range(n):
        kw = {}
        dur = r.choice([0, 1, 1, 2, 3, 4, 5, 6])
        proj = r.choice(projects).id
        kind = TaskKind.MILESTONE if dur == 0 else TaskKind.WORK
        ds = [] if dur == 0 else demands()
        if changeover and dur > 0 and r.random() < 0.6:
            ds = [d for d in ds if d.resource_id not in stands] + [Demand(resource_id="st0", units=1)]
            kw["stand_state_id"] = r.choice(states).id
        elif changeover:
            ds = [d for d in ds if d.resource_id != "st0"]
        status = TaskStatus.PLANNED
        if statuses and dur > 0 and r.random() < 0.35:
            if r.random() < 0.5:
                a = workdays(cal, START, -r.randint(4, 12)); f = workdays(cal, a, dur - 1)
                if f < START:
                    status = TaskStatus.DONE; kw.update(actual_start=a, actual_finish=f)
            else:
                a = workdays(cal, START, -r.randint(0, 5))
                status = TaskStatus.IN_PROGRESS
                kw.update(actual_start=a)
                if r.random() < 0.5:
                    kw["remaining_wd"] = r.randint(1, 5)
        elif dur > 0 and status is TaskStatus.PLANNED and "stand_state_id" not in kw and on("modes", 0.12):
            m = [ExecutionMode(code="fast", duration_wd=max(1, dur - 1), demands=[d for d in demands() if not (changeover and d.resource_id == "st0")]),
                 ExecutionMode(code="slow", duration_wd=dur + 1, demands=[d for d in demands() if not (changeover and d.resource_id == "st0")])]
            kw["modes"] = m; ds = []; dur = m[0].duration_wd
        if status is TaskStatus.PLANNED:
            if r.random() < 0.12:
                kw["earliest_start"] = START + timedelta(days=r.randint(0, 20))
            if r.random() < 0.2:
                kw["due_date"] = START + timedelta(days=r.randint(1, 40))
            if on("deadlines", 0.1):
                kw["deadline"] = START + timedelta(days=r.randint(20, 90))
        if refs and r.random() < 0.7:
            s = workdays(cal, START, r.randint(0, 20)) if status is TaskStatus.PLANNED else kw["actual_start"]
            f = workdays(cal, s, max(0, dur - 1))
            kw.update(planned_start=s, planned_finish=f)
            if status is TaskStatus.PLANNED:
                x = r.random()
                if x < 0.08: kw["pinned"] = True
                elif x < 0.2: kw["shift_limit_wd"] = r.randint(3, 30)
        tasks.append(Task(id=f"t{i}", project_id=proj, name=f"t{i}", duration_wd=dur, kind=kind, demands=ds, status=status, **kw))
    deps = []
    for j in range(1, n):
        for i in r.sample(range(j), min(j, r.choice([0, 1, 1, 2]))):
            t = r.choice(["FS"] * 6 + ["SS", "FF", "SF"])
            lag = r.choice([0, 0, 0, 1, 2, -1])
            ml = lag + r.randint(0, 6) if on("max_lag", 0.08) else None
            deps.append(Dependency(src_task_id=f"t{i}", dst_task_id=f"t{j}", type=DependencyType(t), lag_wd=lag, max_lag_wd=ml, hard=r.random() > 0.05))
    return OKRProgram(program=Program(id="fz", name="fz", calendar_id="cal", horizon_start=START - timedelta(days=30), horizon_end=START + timedelta(days=330), status_date=START),
        calendars=cals, projects=projects, tasks=tasks, dependencies=deps, resources=resources,
        skills=[Skill(id=s, code=s, name=s) for s in skills], stand_states=states, changeovers=changes, capacity_exceptions=exceptions)
