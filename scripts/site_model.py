"""What the two calculators on the site must show, written once in Python.

The page computes in JavaScript in the reader's browser. ``scripts/check_site.py``
drives the page and compares it with these functions, and ``tests/test_site.py``
checks the numbers the page shows before any script runs.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta

NB = "\u00a0"

# Field names of the effect calculator and the largest value each one takes.
LIMITS = {
    "p": 1_000,
    "h": 10_000,
    "c": 366,
    "r": 1_000_000,
    "d": 10_000,
    "dh": 1_000,
    "v": 1_000_000_000,
    "n": 2_000,
}

DATA_DUE = date(2027, 1, 15)
CARD_END = date(2027, 3, 31)


def js_round(x: float) -> int:
    """``Math.round`` of JavaScript for a number that is not negative: ties go up."""
    whole = math.floor(x)
    return whole + 1 if x - whole >= 0.5 else whole


def group(n: int) -> str:
    """Digits in groups of three, joined by a no-break space."""
    text, out = str(n), ""
    while len(text) > 3:
        out = NB + text[-3:] + out
        text = text[:-3]
    return text + out


def _scaled(value: int, digits: int) -> str:
    whole, frac = divmod(value, 10**digits)
    tail = str(frac).rjust(digits, "0").rstrip("0")
    return group(whole) + ("," + tail if tail else "")


def rub(x: float) -> str:
    """Roubles as the page writes them: ``960 000 ₽`` or ``1,44 млн ₽``."""
    whole = js_round(x)
    if whole >= 1_000_000:
        if whole < 10_000_000:
            value = _scaled(js_round(whole / 1e4), 2)
        elif whole < 100_000_000:
            value = _scaled(js_round(whole / 1e5), 1)
        else:
            value = group(js_round(whole / 1e6))
        return f"{value}{NB}млн{NB}₽"
    return f"{group(whole)}{NB}₽"


def read_field(raw: str, name: str) -> int:
    """A typed field as the page reads it: digits only, empty is 0, capped at the limit."""
    digits = re.sub(r"[^0-9]", "", raw)
    return min(int(digits) if digits else 0, LIMITS[name])


def effect(values: dict[str, int]) -> dict[str, str]:
    """Texts of the result card, keyed by element id."""
    merge = values["p"] * values["h"] * values["c"] * values["r"]
    review = values["d"] * values["dh"] * values["r"]
    delay = values["n"] * values["v"]
    return {
        "r-total": rub(merge + review),
        "r-merge": rub(merge),
        "r-review": rub(review),
        "r-tenth": rub((merge + review) / 10),
        "r-delay-label": f"{group(values['n'])}{NB}р.д. просрочки вех",
        "r-delay": rub(delay),
    }


def effect_summary(values: dict[str, int]) -> list[str]:
    """Lines that the button «Скопировать итог» copies, before the link."""
    merge = values["p"] * values["h"] * values["c"] * values["r"]
    review = values["d"] * values["dh"] * values["r"]
    cycles = plural(values["c"], "цикл", "цикла", "циклов")
    return [
        "Цена ручной сводки программы ОКР, расчёт на сайте SynAPS-ProgramPlan",
        f"Сводка: {values['p']} чел. × {values['h']} ч × {values['c']} {cycles} × {rub(values['r'])}"
        f" = {rub(merge)} в год",
        f"Разбор отклонений: {values['d']} × {values['dh']} ч × {rub(values['r'])} = {rub(review)} в год",
        f"Вместе: {rub(merge + review)} в год, каждые 10 % — {rub((merge + review) / 10)}",
        f"Просрочка вех: {values['n']} р.д. × {rub(values['v'])} = {rub(values['n'] * values['v'])}",
    ]


def plural(n: int, one: str, few: str, many: str) -> str:
    a, b = n % 10, n % 100
    if a == 1 and b != 11:
        return one
    if 2 <= a <= 4 and not 12 <= b <= 14:
        return few
    return many


def ru(day: date) -> str:
    return day.strftime("%d.%m.%Y")


def span(a: date, b: date) -> str:
    """A date range the way the pilot timeline writes it."""
    if a.year != b.year:
        return f"{ru(a)}–{ru(b)}"
    if a.month != b.month:
        return f"{a.day:02d}.{a.month:02d}–{ru(b)}"
    return f"{a.day}–{ru(b)}"


@dataclass(frozen=True)
class Workdays:
    days_off: frozenset[date]
    working_weekends: frozenset[date]

    def working(self, day: date) -> bool:
        if day in self.working_weekends:
            return True
        if day in self.days_off:
            return False
        return day.weekday() < 5

    def after(self, day: date, count: int) -> date:
        """The working day ``count`` working days after ``day``."""
        while count > 0:
            day += timedelta(days=1)
            if self.working(day):
                count -= 1
        return day

    def between(self, start: date, end: date) -> int:
        """Working days after ``start`` up to and including ``end``."""
        count, day = 0, start
        while day < end:
            day += timedelta(days=1)
            if self.working(day):
                count += 1
        return count


def pilot(chosen: date, stages: Iterable[tuple[date, date]], calendar: Workdays) -> dict[str, object]:
    """The timeline, the data line and the verdict for a data handover date."""
    late = calendar.between(DATA_DUE, chosen) if chosen > DATA_DUE else 0
    rows = [span(calendar.after(a, late), calendar.after(b, late)) for a, b in stages]
    end = calendar.after(CARD_END, late)
    if late:
        days = plural(late, "рабочий день", "рабочих дня", "рабочих дней")
        verdict = f"Пилот закончится {ru(end)}, на {late} {days} позже срока карточки запроса."
    else:
        verdict = f"Пилот закончится {ru(end)}, в{NB}срок карточки запроса."
    return {"rows": rows, "data": f"До {ru(max(chosen, DATA_DUE))}", "verdict": verdict, "late": late}


def page_calendar(html: str) -> Workdays:
    """The production calendar written into the page script."""
    lists = {}
    for name in ("DAYS_OFF", "WORKING_WEEKENDS"):
        match = re.search(rf"var {name} = \[([^\]]*)\]", html)
        if match is None:
            raise ValueError(f"{name} not found in the page")
        lists[name] = frozenset(
            date.fromisoformat(x) for x in re.findall(r'"(\d{4}-\d{2}-\d{2})"', match.group(1))
        )
    return Workdays(lists["DAYS_OFF"], lists["WORKING_WEEKENDS"])


def page_stages(html: str) -> list[tuple[date, date]]:
    """Planned stage dates of the timeline, from its ``data-start`` and ``data-end``."""
    pairs = re.findall(r'data-start="(\d{4}-\d{2}-\d{2})" data-end="(\d{4}-\d{2}-\d{2})"', html)
    return [(date.fromisoformat(a), date.fromisoformat(b)) for a, b in pairs]
