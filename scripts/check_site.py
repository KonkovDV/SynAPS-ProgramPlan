"""Open the built site in Chromium and check what a reader would run into.

    python scripts/build_site.py _site
    python scripts/check_site.py _site

Needs Playwright with Chromium: ``pip install playwright`` and
``python -m playwright install chromium``. The check fails on a script error or
a resource that does not load, on a page wider than the screen, on a link to an
anchor that is not there, on a calculator result that differs from
scripts/site_model.py, and on an edit the report judges otherwise than the
independent check does (benchmarks/page_edits.json). The calculators and the
edits are driven the way a reader drives them: typing into the fields, clicking
the buttons, moving a task with the arrow keys, opening the copied link.
"""

from __future__ import annotations

import argparse
import functools
import json
import random
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import site_model as model
from playwright.sync_api import Browser, BrowserContext, Page, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
WIDTHS = (320, 390, 768, 1024, 1280, 1920, 2560)
PAGE_EDITS = ROOT / "benchmarks" / "page_edits.json"
REPORT = "demo/report.html"
RESULT_IDS = ("r-total", "r-merge", "r-review", "r-tenth", "r-delay-label", "r-delay")
DEFAULTS = {"p": 3, "h": 16, "c": 12, "r": 2000, "d": 24, "dh": 6, "v": 300000, "n": 29}
# Typed text that is not a plain number: the page keeps the digits and caps the value.
ODD_TEXT = ("", "0", "1 000", "12abc", "abc", "-5", "3.7", "99999999999999", "٣")
# Milestone delay prices that sit on the edges of the rounding of millions.
EDGE_PRICES = (
    0, 1, 999, 999_999, 1_000_000, 1_004_999, 1_005_000, 1_234_567, 9_994_999, 9_995_000,
    9_999_999, 10_000_000, 10_050_000, 99_949_999, 99_950_000, 100_000_000, 999_499_999,
    999_500_000, 1_000_000_000,
)  # fmt: skip

_OVERFLOW = """() => {
  const doc = document.documentElement, width = doc.clientWidth;
  const extra = doc.scrollWidth - width;
  if (extra <= 0) { return null; }
  const out = [];
  const scrolls = el => {
    for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
      if (getComputedStyle(p).overflowX !== "visible") { return true; }
    }
    return false;
  };
  for (const el of document.body.querySelectorAll("*")) {
    const r = el.getBoundingClientRect();
    if (r.width > 0 && r.right > width + 1 && !scrolls(el)) {
      const cls = typeof el.className === "string" && el.className.trim()
        ? "." + el.className.trim().split(/\\s+/).join(".") : "";
      const name = el.tagName.toLowerCase() + (el.id ? "#" + el.id : "") + cls;
      out.push(name + " ends at " + Math.round(r.right));
      if (out.length >= 5) { break; }
    }
  }
  return "wider than the screen by " + extra + " px: " + out.join("; ");
}"""

_DEAD_ANCHORS = """() => {
  const here = location.origin + location.pathname, bad = [];
  for (const a of document.querySelectorAll("a[href]")) {
    const u = new URL(a.getAttribute("href"), location.href);
    if (u.origin + u.pathname !== here || u.hash.length < 2) { continue; }
    if (!document.getElementById(decodeURIComponent(u.hash.slice(1)))) { bad.push(a.getAttribute("href")); }
  }
  return bad;
}"""

# Lazy pictures load only near the screen: ask for every one at once and wait for it.
_IMAGES = """() => Promise.all(Array.from(document.images, img => {
  img.loading = "eager";
  return img.decode().then(() => null, () => img.getAttribute("src"));
})).then(bad => bad.filter(Boolean))"""

# The report on other data: the first plan is shown, the edits are set and judged as after a drag.
_JUDGE = """([data, moves]) => {
  boot(data);
  const id = cur().id;
  for (const key in EDIT) { delete EDIT[key]; }
  EDIT[id] = moves;
  return localCheck().map(found => [found.severity, found.code, found.task || null]);
}"""

_TEXTS = "ids => Object.fromEntries(ids.map(id => [id, document.getElementById(id).textContent]))"
_TIMELINE = (
    "() => Array.from(document.querySelectorAll('#p-timeline time[data-start]'), el => el.textContent)"
)


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        pass


@contextmanager
def serve(directory: Path) -> Iterator[str]:
    """Serve a directory on a free local port for as long as the block runs."""
    handler = functools.partial(_QuietHandler, directory=str(directory))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()
        server.server_close()


class Checker:
    def __init__(self, browser: Browser, base: str, site: Path) -> None:
        self.browser = browser
        self.base = base
        self.site = site
        self.problems: list[str] = []
        self.counts = {"pages": 0, "widths": 0, "effect": 0, "pilot": 0, "edits": 0}

    def fail(self, where: str, what: str) -> None:
        self.problems.append(f"{where}: {what}")

    def context(self, **options: Any) -> BrowserContext:
        return self.browser.new_context(permissions=["clipboard-read", "clipboard-write"], **options)

    def open(self, context: BrowserContext, path: str) -> tuple[Page, list[str]]:
        page = context.new_page()
        errors: list[str] = []
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("requestfailed", lambda r: errors.append(f"{r.url} did not load"))
        page.goto(self.base + path, wait_until="load")
        return page, errors

    # Every page, opened afresh at every width, the way a phone or a monitor opens it:
    # loads without errors, shows its pictures, fits the screen, its anchors lead somewhere.
    def pages(self, shots: Path | None) -> None:
        for file in sorted(self.site.rglob("*.html")):
            rel = file.relative_to(self.site).as_posix()
            self.counts["pages"] += 1
            for width in WIDTHS:
                context = self.context(viewport={"width": width, "height": 900})
                page, errors = self.open(context, rel)
                self.counts["widths"] += 1
                if width == WIDTHS[0]:
                    for anchor in page.evaluate(_DEAD_ANCHORS):
                        self.fail(rel, f"link {anchor} points to an anchor the page does not have")
                    for src in page.evaluate(_IMAGES):
                        self.fail(rel, f"picture {src} does not load")
                overflow = page.evaluate(_OVERFLOW)
                if overflow:
                    self.fail(f"{rel} at {width} px", overflow)
                if shots is not None:
                    name = rel.replace("/", "_").removesuffix(".html")
                    page.screenshot(path=str(shots / f"{name}-{width}.png"), full_page=True)
                for error in errors:
                    self.fail(f"{rel} at {width} px", error)
                context.close()

    # Effect calculator.
    def results(self, page: Page) -> dict[str, str]:
        texts: dict[str, str] = page.evaluate(_TEXTS, list(RESULT_IDS))
        return texts

    def type_values(self, page: Page, raw: dict[str, str]) -> None:
        for name, text in raw.items():
            page.fill(f"#c-{name}", text)

    def expect_effect(self, page: Page, where: str, values: dict[str, int]) -> None:
        self.counts["effect"] += 1
        want, got = model.effect(values), self.results(page)
        for key in RESULT_IDS:
            if got[key] != want[key]:
                self.fail(where, f"#{key} shows {got[key]!r}, expected {want[key]!r} for {values}")

    def clipboard(self, page: Page, button: str, status: str) -> str:
        """Click a copy button and return what it put on the clipboard."""
        page.evaluate("navigator.clipboard.writeText('')")
        # A status left by an earlier click would let the wait below pass before this copy is done.
        page.evaluate(f"document.getElementById('{status}').textContent = ''")
        page.click(button)
        page.wait_for_function(f"document.getElementById('{status}').textContent !== ''")
        state = page.text_content(f"#{status}")
        if state != "Скопировано":
            self.fail(button, f"status after a click reads {state!r}")
        text: str = page.evaluate("navigator.clipboard.readText()")
        return text

    def effect(self, cases: int) -> None:
        context = self.context(viewport={"width": 1280, "height": 900})
        page, errors = self.open(context, "index.html")
        self.expect_effect(page, "effect, as loaded", DEFAULTS)
        rng = random.Random(1187)
        for i in range(cases):
            raw: dict[str, str] = {}
            for name, limit in model.LIMITS.items():
                roll = rng.random()
                if roll < 0.15:
                    raw[name] = rng.choice(ODD_TEXT)
                elif roll < 0.55:
                    raw[name] = str(rng.randint(0, min(limit, 50)))
                else:
                    raw[name] = str(rng.randint(0, limit))
            self.type_values(page, raw)
            values = {name: model.read_field(text, name) for name, text in raw.items()}
            self.expect_effect(page, f"effect, random case {i}", values)
        for price in EDGE_PRICES:
            values = {"p": 1, "h": 1, "c": 1, "r": 15 + price % 2 * 10, "d": 0, "dh": 0, "v": price, "n": 1}
            self.type_values(page, {k: str(v) for k, v in values.items()})
            self.expect_effect(page, f"effect, price {price}", values)
        top = {name: limit for name, limit in model.LIMITS.items()}
        self.type_values(page, {k: str(v) for k, v in top.items()})
        self.expect_effect(page, "effect, every field at its limit", top)
        # The copied summary and the link in it bring the same numbers back.
        mine = {"p": 4, "h": 21, "c": 11, "r": 2750, "d": 31, "dh": 5, "v": 450000, "n": 17}
        self.type_values(page, {k: str(v) for k, v in mine.items()})
        lines = self.clipboard(page, "#c-copy", "c-status").split("\n")
        if lines[:-1] != model.effect_summary(mine):
            self.fail(
                "effect, copied summary", f"reads {lines[:-1]!r}, expected {model.effect_summary(mine)!r}"
            )
        link = self.clipboard(page, "#c-link", "c-status")
        if link != lines[-1]:
            self.fail("effect, copied link", f"{link!r} differs from the link in the summary {lines[-1]!r}")
        if not link.endswith("#effect"):
            self.fail("effect, copied link", f"{link!r} does not lead to the calculator")
        shared, shared_errors = self.open(context, link.removeprefix(self.base))
        typed = {name: shared.input_value(f"#c-{name}") for name in model.LIMITS}
        if typed != {k: str(v) for k, v in mine.items()}:
            self.fail("effect, opened link", f"fields read {typed}, expected {mine}")
        self.expect_effect(shared, "effect, opened link", mine)
        # A link with a value over the limit or not a number.
        odd, odd_errors = self.open(context, "index.html?p=5000&h=abc&c=-3&r=1200&n=40#effect")
        self.expect_effect(odd, "effect, link with odd values", {**DEFAULTS, "p": 1000, "r": 1200, "n": 40})
        # «Вернуть пример» brings the example back.
        page.click("#c-reset")
        typed = {name: page.input_value(f"#c-{name}") for name in model.LIMITS}
        if typed != {k: str(v) for k, v in DEFAULTS.items()}:
            self.fail("effect, reset", f"fields read {typed}")
        self.expect_effect(page, "effect, reset", DEFAULTS)
        for where, errs in (("index.html", errors), ("shared link", shared_errors), ("odd link", odd_errors)):
            for error in errs:
                self.fail(f"effect, {where}", error)
        context.close()

    # Pilot dates.
    def expect_pilot(self, page: Page, where: str, chosen: date, plan: dict[str, Any]) -> None:
        self.counts["pilot"] += 1
        rows = page.evaluate(_TIMELINE)
        data = page.text_content("#p-data")
        verdict = page.text_content("#p-verdict")
        late = page.evaluate("document.getElementById('p-verdict').classList.contains('late')")
        if rows != plan["rows"]:
            self.fail(where, f"timeline for {chosen} reads {rows}, expected {plan['rows']}")
        if data != plan["data"]:
            self.fail(where, f"data line for {chosen} reads {data!r}, expected {plan['data']!r}")
        if verdict != plan["verdict"]:
            self.fail(where, f"verdict for {chosen} reads {verdict!r}, expected {plan['verdict']!r}")
        if late != bool(plan["late"]):
            self.fail(where, f"verdict for {chosen} is marked late={late}")

    def pilot(self) -> None:
        html = (self.site / "index.html").read_text(encoding="utf-8")
        calendar, stages = model.page_calendar(html), model.page_stages(html)
        if len(stages) != 4:
            self.fail("pilot", f"the timeline has {len(stages)} dated stages, expected 4")
        context = self.context(viewport={"width": 1280, "height": 900})
        page, errors = self.open(context, "index.html")
        low = date.fromisoformat(page.get_attribute("#p-date", "min") or "")
        high = date.fromisoformat(page.get_attribute("#p-date", "max") or "")
        self.expect_pilot(
            page, "pilot, as loaded", model.DATA_DUE, model.pilot(model.DATA_DUE, stages, calendar)
        )
        day = low
        while day <= high:
            page.fill("#p-date", day.isoformat())
            self.expect_pilot(page, "pilot", day, model.pilot(day, stages, calendar))
            day += timedelta(days=1)
        page.fill("#p-date", "")
        self.expect_pilot(
            page, "pilot, date cleared", model.DATA_DUE, model.pilot(model.DATA_DUE, stages, calendar)
        )
        # The copied timeline and the link in it.
        chosen = date(2027, 2, 24)
        page.fill("#p-date", chosen.isoformat())
        plan = model.pilot(chosen, stages, calendar)
        lines = self.clipboard(page, "#p-copy", "p-status").split("\n")
        names = page.evaluate("() => Array.from(document.querySelectorAll('#p-timeline time[data-start]'),"
                              " el => el.parentNode.querySelector('strong').textContent)")  # fmt: skip
        want = [f"Пилот SynAPS-ProgramPlan, данные к {model.ru(chosen)}"]
        want += [f"{name}: {row}" for name, row in zip(names, plan["rows"], strict=True)]
        want.append(str(plan["verdict"]))
        if lines[:-1] != want:
            self.fail("pilot, copied timeline", f"reads {lines[:-1]!r}, expected {want!r}")
        if not lines[-1].endswith(f"?data={chosen.isoformat()}#pilot"):
            self.fail("pilot, copied link", f"{lines[-1]!r} does not carry the date")
        shared, shared_errors = self.open(context, lines[-1].removeprefix(self.base))
        if shared.input_value("#p-date") != chosen.isoformat():
            self.fail("pilot, opened link", f"date field reads {shared.input_value('#p-date')!r}")
        self.expect_pilot(shared, "pilot, opened link", chosen, plan)
        for wrong in ("2028-01-01", "2026-01-01", "abc"):
            odd, odd_errors = self.open(context, f"index.html?data={wrong}#pilot")
            self.expect_pilot(
                odd,
                f"pilot, link with {wrong}",
                model.DATA_DUE,
                model.pilot(model.DATA_DUE, stages, calendar),
            )
            errors += odd_errors
        for where, errs in (("index.html", errors), ("shared link", shared_errors)):
            for error in errs:
                self.fail(f"pilot, {where}", error)
        context.close()

    # Edits on the report. It opens without a server, so its script judges a moved task by itself.
    def edits(self) -> None:
        context = self.context(viewport={"width": 1280, "height": 900})
        page, errors = self.open(context, REPORT)
        self.move_a_task(page)
        for case in json.loads(PAGE_EDITS.read_text(encoding="utf-8"))["cases"]:
            for edit in case["edits"]:
                self.counts["edits"] += 1
                found = page.evaluate(_JUDGE, [case["data"], edit["moves"]])
                hard = sorted({code for severity, code, _task in found if severity == "hard"})
                late = sorted(task for _severity, code, task in found if code == "DUE_MISSED")
                where = f"edit of plan {case['seed']}, {edit['moves']}"
                if edit.get("refused"):  # the task does not fit the horizon: one rule says it all
                    if edit["hard"][0] not in hard:
                        self.fail(where, f"the page finds {hard}, expected {edit['hard']} among them")
                elif hard != edit["hard"] or late != edit["late"]:
                    self.fail(where, f"the page finds {hard}, late {late}; the check: {edit}")
        for error in errors:
            self.fail(REPORT, error)
        context.close()

    def move_a_task(self, page: Page) -> None:
        """Turn the edit mode on, move the first task a day later with the keyboard, undo it."""
        page.check("#editMode")
        page.focus("[data-move]")
        page.keyboard.press("ArrowRight")
        page.wait_for_function("document.getElementById('editResult').textContent !== ''")
        if page.text_content("#editState") != "правок: 1":
            self.fail(REPORT, f"after one arrow key the edits read {page.text_content('#editState')!r}")
        page.click("#editUndo")
        if page.text_content("#editState") or page.text_content("#editResult"):
            self.fail(REPORT, "an undone edit leaves a result behind")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check the built site in Chromium.")
    parser.add_argument(
        "site", nargs="?", type=Path, default=ROOT / "_site", help="built site (default: _site)"
    )
    parser.add_argument("--cases", type=int, default=150, help="random cases for the effect calculator")
    parser.add_argument("--shots", type=Path, help="save a screenshot of every page at every width here")
    args = parser.parse_args(argv)
    if not (args.site / "index.html").is_file():
        sys.stderr.write(f"{args.site} has no index.html: run scripts/build_site.py first\n")
        return 2
    if args.shots is not None:
        args.shots.mkdir(parents=True, exist_ok=True)
    with serve(args.site) as base, sync_playwright() as pw:
        browser = pw.chromium.launch()
        checker = Checker(browser, base, args.site)
        checker.pages(args.shots)
        checker.effect(args.cases)
        checker.pilot()
        checker.edits()
        browser.close()
    if checker.problems:
        sys.stderr.write("the site does not pass:\n" + "\n".join(checker.problems) + "\n")
        return 1
    c = checker.counts
    print(
        f"site OK: {c['pages']} pages at {len(WIDTHS)} widths, "
        f"{c['effect']} effect results, {c['pilot']} pilot dates, {c['edits']} edits"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
