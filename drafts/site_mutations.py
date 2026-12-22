"""Break one rule of the page at a time: the edit comparison must notice each."""
import sys, json
sys.path.insert(0, "scripts")
from pathlib import Path
import check_site as C
from playwright.sync_api import sync_playwright
site = Path(sys.argv[1]); report = site / "demo/report.html"; good = report.read_text(encoding="utf-8")
MUT = {
  "changeover does not hold people": ("b-(lead[t.id]||0)", "b"),
  "links into history are checked": ('||b.status==="DONE"||(b.status==="IN_PROGRESS"&&e.type[1]==="S")', ""),
  "max lag ignored": ("e.max_lag!=null&&gap>e.max_lag", "false"),
  "earliest start ignored": ("t.earliest&&anchor(t)<t.earliest", "false"),
  "fixed date ignored": ("t.held&&b!==t.ref_at", "false"),
  "shift limit off by one": (">t.shift_limit)hard", ">t.shift_limit+1)hard"),
  "due date ignored": ("t.due&&e>bAfter(t.due)", "false"),
  "horizon ignored": ("if(e>n)hard", "if(false)hard"),
  "okr deadline ignored": ("p&&p.deadline&&e>bAfter(p.deadline)", "false"),
  "task deadline ignored": ("t.deadline&&e>bAfter(t.deadline))hard", "false)hard"),
  "closures ignored": ("u>(free[i]||0)", "u>Math.max(...free)"),
}
import base64, hashlib, re
def repin(page):
    bodies = re.findall(r"<script\b[^>]*>(.*?)</script>", page, re.S)
    src = " ".join("'sha256-" + base64.b64encode(hashlib.sha256(b.encode()).digest()).decode() + "'" for b in bodies)
    return re.sub(r"script-src [^;\"]*", "script-src " + src, page, count=1)
with C.serve(site) as base, sync_playwright() as pw:
    browser = pw.chromium.launch()
    for name, (old, new) in MUT.items():
        assert good.count(old) == 1, (name, good.count(old))
        report.write_text(repin(good.replace(old, new)), encoding="utf-8")
        c = C.Checker(browser, base, site); c.edits()
        print(f"{len(c.problems):3d} problems  {name}", "" if c.problems else "   <<< NOT NOTICED")
    browser.close()
report.write_text(good, encoding="utf-8")
