"""The page's own check against check_moves on random programmes, plans and edits, in Chromium."""
import sys, random, collections, logging, time, json
logging.disable(logging.CRITICAL)
sys.path.insert(0, ".")
from datetime import date
from pathlib import Path
from pydantic import ValidationError
from playwright.sync_api import sync_playwright
from scripts.build_page_edits import IMPLIED
from scripts.random_programs import random_program
from synaps_programplan.planner import SolveConfig, plan
from synaps_programplan.edits import check_moves
from synaps_programplan.compiler import compile_program
from synaps_programplan.model import TaskStatus
from synaps_programplan.report import report_data, render_html
lo, hi, budget = int(sys.argv[1]), int(sys.argv[2]), float(sys.argv[3])
force = eval(sys.argv[4]) if len(sys.argv) > 4 else {}
count = collections.Counter(); show = collections.defaultdict(list); codes = collections.Counter()
JS = """({data, id, moves}) => { boot(data, id); for (const k in EDIT) delete EDIT[k]; EDIT[id] = moves; return localCheck().map(v => [v.severity, v.code, v.message]); }"""
t0 = time.time(); html = None
with sync_playwright() as pw:
    browser = pw.chromium.launch(); page = browser.new_page(); errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    for seed in range(lo, hi):
        if time.time() - t0 > budget: print("stopped at", seed); break
        try: prog = random_program(seed, **force)
        except (ValidationError, ValueError): continue
        try: res = plan(prog, SolveConfig(time_limit_s=1), scenario_id="A")
        except ValueError: continue
        if not res.outcome.ok: count["no plan"] += 1; continue
        data = json.loads(json.dumps(report_data(prog, [res]), default=str))
        if html is None:
            html = render_html(data); page.set_content(html)
        rng = random.Random(seed * 7 + 1)
        axis = compile_program(prog).axis.days
        movable = [r for r in res.tasks if r.status is TaskStatus.PLANNED]
        if not movable: continue
        for k in range(6):
            some = rng.sample(movable, rng.randint(1, min(3, len(movable))))
            last = max(r.end_index for r in res.tasks) + 8
            moves = {}
            for r in some:
                if rng.random() < 0.6: at = r.start_index + rng.choice([-3, -2, -1, 1, 2, 3])
                elif rng.random() < 0.95: at = rng.randint(0, min(last, len(axis) - 1))
                else: at = len(axis) - 1 - rng.randint(0, 3)
                moves[r.task_id] = axis[max(0, min(len(axis) - 1, at))]
            got = page.evaluate(JS, {"data": data, "id": "A", "moves": {t: d.isoformat() for t, d in moves.items()}})
            mine = {c for s, c, _ in got if s == "hard"}; mk = {c for s, c, _ in got if s == "kpi"}
            try:
                r = check_moves(prog, res, moves)
                want = {v["code"] for v in r["violations"] if v["severity"] == "hard"}
                wk = {v["code"] for v in r["violations"] if v["severity"] == "kpi" and set(v["task_ids"]) & set(moves)}
            except ValueError as exc:
                if "горизонт" not in str(exc): count["VALUE ERROR"] += 1; show["VALUE ERROR"].append((seed, str(exc))); continue
                want, wk = {"HORIZON_BROKEN"}, mk; mine &= {"HORIZON_BROKEN"}
            for extra, rule in IMPLIED.items():
                if rule in want: want.discard(extra)
            for c in want: codes[c] += 1
            if mine == want and mk == wk: count["same, hard" if want else "same, clean"] += 1
            else:
                key = "DIFF page only %s server only %s kpi %s/%s" % (sorted(mine - want), sorted(want - mine), sorted(mk - wk), sorted(wk - mk))
                count[key] += 1; show[key].append((seed, {t: d.isoformat() for t, d in moves.items()}, [m for s, c, m in got if s == "hard"][:2]))
    browser.close()
print(f"{time.time() - t0:.0f}s page errors {errors[:3]}")
for k, v in sorted(count.items(), key=lambda x: -x[1]):
    print(f"{v:6d} {k}")
    if k[0].isupper():
        for s in show[k][:3]: print("        ", s)
print(dict(codes))
