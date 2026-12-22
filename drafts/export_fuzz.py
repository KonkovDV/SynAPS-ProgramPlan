"""Export random accepted plans, read them back with our reader and with MPXJ, compare."""
import json, logging, sys, time, tempfile
logging.disable(logging.CRITICAL)
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
import xml.etree.ElementTree as ET

import jpype, mpxj
from scripts.random_programs import random_program
from synaps_programplan.calendar import WorkCalendar
from synaps_programplan.conflicts import analyze
from synaps_programplan.compiler import program_calendar, resource_calendar
from synaps_programplan.io.imported import ImportReport
from synaps_programplan.io.mspdi import NS, read_mspdi
from synaps_programplan.merge import merge_projects
from synaps_programplan.io.plan_mspdi import write_plan_mspdi
from synaps_programplan.model import TaskStatus
from synaps_programplan.planner import NothingToPlan, SolveConfig, plan

jpype.startJVM()
from java.io import FileInputStream
from java.time import LocalDate
from org.mpxj.reader import UniversalProjectReader

ORDER = json.load(open("/tmp/claude-0/s/264486110037/scratchpad/order.json"))
N = f"{{{NS}}}"
seed0, seconds = int(sys.argv[1]), float(sys.argv[2])
out = Path(tempfile.mkdtemp()) / "plan.xml"
stop = time.time() + seconds
seen, bad, history, lost, five = 0, 0, 0, Counter(), Counter()
WorkCalendar.base_is_seven = property(lambda self: self.is_workday(date(2027, 3, 13)) and self.is_workday(date(2027, 3, 14)))


def check_order(node, path, say):
    tags = [child.tag.removeprefix(N) for child in node]
    known = ORDER.get(path)
    if known:
        last = -1
        for tag in tags:
            if tag not in known:
                say(f"unknown element {path}/{tag}")
                continue
            place = known.index(tag)
            if place < last:
                say(f"order {path}: {tag}")
            last = max(last, place)
    for child in node:
        check_order(child, f"{path}.{child.tag.removeprefix(N)}", say)


def day(value):
    return None if value is None else date.fromisoformat(str(value)[:10])


seed = seed0
while time.time() < stop:
    seed += 1
    try:
        program = random_program(seed)
    except ValueError:
        continue
    try:
        result = plan(program, SolveConfig(time_limit_s=5, solver="greedy" if seed % 3 else "auto"))
    except NothingToPlan:
        continue
    if not result.outcome.ok:
        continue
    seen += 1
    said = []
    say = said.append
    write_plan_mspdi(program, result, out)
    root = ET.parse(out).getroot()
    check_order(root, "Project", say)
    rows = {row.task_id: row for row in result.tasks}
    tasks = {task.id: task for task in program.tasks}

    # ---- MPXJ
    file = UniversalProjectReader().read(str(out))
    by_id = {str(t.getText(1)): t for t in file.getTasks() if t.getUniqueID() and not t.getSummary()}
    if set(by_id) != set(rows):
        say(f"tasks {sorted(by_id)} != {sorted(rows)}")
    for key, row in rows.items():
        t = by_id.get(key)
        if t is None:
            continue
        if day(t.getStart()) != row.start or day(t.getFinish()) != row.finish:
            say(f"{key} dates {t.getStart()} {t.getFinish()} != {row.start} {row.finish}")
        if bool(t.getMilestone()) != row.is_milestone:
            say(f"{key} milestone")
        want = Counter()
        for d in tasks[key].demands_for(row.mode_code):
            want[d.resource_id or row.bound.get(d.skill_id)] += d.units
        got = {}
        for a in t.getResourceAssignments():
            if a.getResource() is not None:
                got[str(a.getResource().getCode())] = float(str(a.getUnits()))
        res = {r.id: r for r in program.resources}
        need = {res[k].code: 100 * u / res[k].units_in_one for k, u in want.items() if k}
        if got != need:
            say(f"{key} assignments {got} != {need}")
        if t.getDuration() is not None:
            minutes = float(t.getDuration().convertUnits(jpype.JClass("org.mpxj.TimeUnit").DAYS, file.getProjectProperties()).getDuration())
            work = program_calendar(program)
            real = work.count_workdays(row.start, row.finish) if not row.is_milestone else 0
            if row.status is not TaskStatus.DONE and minutes != real and not (row.status is TaskStatus.IN_PROGRESS):
                say(f"{key} duration {minutes} != {real}")
    # days of calendars
    first, last = program.program.horizon_start, program.program.horizon_end
    away = {}
    for e in program.capacity_exceptions:
        r = next(x for x in program.resources if x.id == e.resource_id)
        if e.units_available == 0:
            away.setdefault(e.resource_id, []).append((e.start, e.end))
    main = program_calendar(program)
    base = file.getDefaultCalendar()
    d = first
    while d <= last:
        jd = LocalDate.of(d.year, d.month, d.day)
        if bool(base.isWorkingDate(jd)) != main.is_workday(d):
            say(f"calendar {d}")
            break
        d += timedelta(days=1)
    for r in file.getResources():
        if r.getCode() is None:
            continue
        mine = next(x for x in program.resources if x.code == str(r.getCode()))
        cal = resource_calendar(program, mine.id) or main
        d = first
        while d <= last:
            jd = LocalDate.of(d.year, d.month, d.day)
            closed = any(a <= d <= b for a, b in away.get(mine.id, []))
            if bool(r.getCalendar().isWorkingDate(jd)) != (cal.is_workday(d) and not closed):
                say(f"resource {mine.id} {d} mpxj={bool(r.getCalendar().isWorkingDate(jd))}")
                break
            d += timedelta(days=1)

    # ---- our reader
    report = ImportReport()
    try:
        imported = read_mspdi(out, code="X", report=report)
        again, merged = merge_projects([imported], program_id="x", name="x")
    except ValueError as exc:
        say(f"import refused: {exc}")
        again = None
    if again is not None:
        lost.update(item.code for item in [*report.losses, *merged.losses])
        names = {t.name: t for t in again.tasks}
        people = {r.name: r for r in again.resources}
        for key, row in rows.items():
            t = names.get(row.name)
            if t is None:
                say(f"{key} is lost by our import")
                continue
            if t.status is not row.status:
                say(f"{key} status {t.status} != {row.status}")
            if row.status is TaskStatus.PLANNED:
                if (t.planned_start, t.planned_finish) != (row.start, row.finish):
                    say(f"{key} planned {t.planned_start} {t.planned_finish} != {row.start} {row.finish}")
                if (t.baseline_start, t.baseline_finish) != (row.reference_start, row.reference_finish):
                    say(f"{key} baseline {t.baseline_start} {t.baseline_finish} != {row.reference_start} {row.reference_finish}")
                if t.pinned != tasks[key].pinned or (not t.pinned and t.earliest_start != tasks[key].earliest_start):
                    say(f"{key} bounds {t.pinned} {t.earliest_start} != {tasks[key].pinned} {tasks[key].earliest_start}")
                if not program_calendar(program).base_is_seven and t.duration_wd != row.end_index - row.start_index:
                    say(f"{key} length {t.duration_wd} != {row.end_index - row.start_index}")
            elif row.status is TaskStatus.IN_PROGRESS:
                if t.actual_start != row.start:
                    say(f"{key} actual start {t.actual_start} != {row.start}")
                if t.remaining_wd != row.end_index - row.start_index and not program_calendar(program).base_is_seven:
                    say(f"{key} left {t.remaining_wd} != {row.end_index - row.start_index}")
            elif (t.actual_start, t.actual_finish) != (row.start, row.finish):
                say(f"{key} facts {t.actual_start} {t.actual_finish} != {row.start} {row.finish}")
            okr = next(p.deadline for p in program.projects if p.id == tasks[key].project_id)
            want = min((d for d in (okr, tasks[key].hard_finish) if d), default=None)
            if row.status is not TaskStatus.DONE and t.deadline not in (want, tasks[key].hard_finish):
                say(f"{key} deadline {t.deadline} != {want}")
        if not program_calendar(program).base_is_seven:
            bare = [t.model_copy(update={"baseline_start": None, "baseline_finish": None}) for t in again.tasks]
            by = {t.name: t for t in bare}
            again_ids = {t.id: t.name for t in bare}
            for item in analyze(again.model_copy(update={"tasks": bare})).conflicts:
                if item.kind == "LINK_BROKEN" and by[again_ids[item.tasks[1]]].status is not TaskStatus.PLANNED:
                    history += 1
                    continue
                say(f"conflict {item.kind} {item.message}")
            five.update(item.code for item in report.losses)
        for r in program.resources:
            mine = people.get(r.name)
            if mine is None or mine.capacity_units / mine.units_in_one != r.capacity_units / r.units_in_one:
                say(f"{r.id} capacity {mine and mine.capacity_units} != {r.capacity_units}")
    if said:
        bad += 1
        print(seed, said[:6])
print(f"seeds {seed0}..{seed}: {seen} plans, {bad} differ, {history} links into history; losses {dict(lost)}, of five-day weeks {dict(five)}")
