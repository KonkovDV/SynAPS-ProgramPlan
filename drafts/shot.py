"""The chart of a small programme with both kinds of milestones, deadlines, facts and a baseline."""
import json, logging, sys
logging.disable(logging.CRITICAL)
from datetime import date
from playwright.sync_api import sync_playwright
from synaps_programplan.model import TaskKind, TaskStatus
from synaps_programplan.planner import SolveConfig, plan
from synaps_programplan.report import render_html, report_data
from tests.conftest import dep, program, task as _task
def task(i, days, name, **extra):
    kind = extra.pop('kind', None)
    t = _task(i, days, **extra)
    return t.model_copy(update={'name': name, **({'kind': kind} if kind else {})})
D = date
tasks = [
    task("a", 4, name="Работа до вехи"),
    task("m", 0, name="Веха в конце дня", kind=TaskKind.MILESTONE, deadline=D(2026, 10, 8), baseline_start=D(2026, 10, 7), baseline_finish=D(2026, 10, 7)),
    task("s", 0, name="Веха на начало дня", kind=TaskKind.START_MILESTONE, earliest_start=D(2026, 10, 9), due_date=D(2026, 10, 9), baseline_start=D(2026, 10, 9), baseline_finish=D(2026, 10, 9)),
    task("b", 3, name="Работа после вехи начала", baseline_start=D(2026, 10, 9), baseline_finish=D(2026, 10, 13), due_date=D(2026, 10, 14)),
]
prog = program(tasks, [dep("a", "m"), dep("m", "s"), dep("s", "b")])
res = plan(prog, SolveConfig(time_limit_s=2), scenario_id="A")
print(res.outcome.claim, [(r.task_id, str(r.start), str(r.finish), r.start_index, r.end_index) for r in res.tasks])
data = json.loads(json.dumps(report_data(prog, [res]), default=str))
with sync_playwright() as pw:
    browser = pw.chromium.launch(); page = browser.new_page(viewport={"width": 1100, "height": 900}, device_scale_factor=1)
    errors = []; page.on("pageerror", lambda e: errors.append(str(e)))
    page.set_content(render_html(data))
    page.select_option("#zoom", index=len(page.query_selector_all("#zoom option")) - 1)
    page.wait_for_timeout(200)
    page.evaluate("document.querySelector('#zoom').insertAdjacentHTML('beforeend','<option value=40>x</option>')")
    page.select_option("#zoom", "40"); page.wait_for_timeout(200)
    page.evaluate("document.querySelector('#gantt').scrollLeft=430"); page.wait_for_timeout(200)
    page.query_selector("#gantt").screenshot(path=sys.argv[1])
    print(errors, page.evaluate("[...document.querySelectorAll('#zoom option')].map(o=>o.value)"))
    browser.close()
