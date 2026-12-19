"""Схема «Стенд ТС-1: до и после» для сайта, README и презентации.

    python scripts/render_figures.py          # SVG в docs/img: светлая, тёмная, узкая
    python scripts/render_figures.py --png    # ещё PNG 2x для слайда (нужен Playwright)

Узкая схема шириной 360 px — для телефонов: на сайте её выбирает <picture>,
широкая на таком экране сжалась бы до нечитаемых подписей.

Даты, пики и сдвиги не набираются руками: схема рисуется из данных
демонстрации (site/demo/report.html), тех же, что показывает отчёт.
tests/test_figures.py рисует её заново и сравнивает с файлами в docs/img,
так что устаревшая картинка роняет тест. В PNG записан отпечаток светлого
SVG, по нему тест узнаёт и устаревший PNG.

Цвета ОКР проверены на различимость при нарушениях цветового зрения
(соседние ряды, светлая и тёмная тема). Красный означает только
перегрузку стенда, зелёный только её отсутствие.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import html
import json
import re
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "site" / "demo" / "report.html"
OUT = ROOT / "docs" / "img"
NAME = "stand-ts1"
PNG_KEY = "SourceSHA256"

STAND = "stand-1"
SCENARIO = "A"
MONTHS = ("янв", "фев", "мар", "апр", "май", "июн", "июл", "авг", "сен", "окт", "ноя", "дек")
FONT = "'Segoe UI', 'Helvetica Neue', Arial, 'Liberation Sans', sans-serif"

THEMES = {
    "light": {
        "panel": "#ffffff",
        "border": "#d5deea",
        "grid": "#e2e8f0",
        "axis": "#cbd5e1",
        "ink": "#0f1e3d",
        "ink2": "#475569",
        "load": "#94a3b8",
        "over": "#dc2626",
        "band": "0.08",
        "fine": "#15803d",
        "chip": "#eef3fa",
        "series": ("#3b6fe0", "#db2777", "#5b4fc8", "#0e9f8e"),
    },
    "dark": {
        "panel": "#161b22",
        "border": "#30363d",
        "grid": "#21262d",
        "axis": "#3d444d",
        "ink": "#e6edf3",
        "ink2": "#9198a1",
        "load": "#6e7681",
        "over": "#f85149",
        "band": "0.12",
        "fine": "#3fb950",
        "chip": "#21262d",
        "series": ("#5b8def", "#ec4899", "#8b7cf6", "#14a394"),
    },
}


@dataclass(frozen=True)
class Layout:
    """Геометрия схемы, px. Шкала времени идёт от x0 до x1 внутри диаграммы."""

    width: int
    pad_x: int
    pad_top: int
    pad_bottom: int
    head: int  # шапка панели: заголовок и строка состояния
    gap: int
    x0: float
    x1: float
    gutter: float  # колонка справа: пик, ёмкость, сдвиг
    y0: int
    lane: int
    bar: int
    unit: int  # одно испытание в полосе загрузки
    panel_gap: int
    title: int  # размеры шрифта
    status: int
    name: int
    small: int
    chip: int  # ширина плашки сдвига
    status_at: tuple[float, float]  # центр значка состояния
    label_step: int  # подписан каждый n-й месяц
    jan_year: bool  # год и у январской подписи, а не только у первой
    short: bool  # строка состояния без уточнения про стенд


WIDE = Layout(
    width=960,
    pad_x=16,
    pad_top=12,
    pad_bottom=12,
    head=20,
    gap=8,
    x0=70,
    x1=802,
    gutter=814,
    y0=18,
    lane=24,
    bar=18,
    unit=6,
    panel_gap=12,
    title=16,
    status=13,
    name=14,
    small=12,
    chip=84,
    status_at=(256, 22),
    label_step=1,
    jan_year=True,
    short=False,
)
NARROW = Layout(
    width=360,
    pad_x=12,
    pad_top=10,
    pad_bottom=10,
    head=40,
    gap=6,
    x0=58,
    x1=264,
    gutter=272,
    y0=18,
    lane=22,
    bar=16,
    unit=5,
    panel_gap=10,
    title=15,
    status=12,
    name=13,
    small=11,
    chip=64,
    status_at=(19, 42),
    label_step=3,
    jan_year=False,
    short=True,
)

# Файлы в docs/img: имя → тема и геометрия.
FIGURES: dict[str, tuple[str, Layout]] = {
    "light": ("light", WIDE),
    "dark": ("dark", WIDE),
    "narrow-light": ("light", NARROW),
}


@dataclass(frozen=True)
class Work:
    lane: int
    ref: tuple[dt.date, dt.date]
    plan: tuple[dt.date, dt.date]
    shift: int


@dataclass(frozen=True)
class Figure:
    stand: str
    capacity: int
    lanes: tuple[str, ...]
    works: tuple[Work, ...]
    workdays: tuple[dt.date, ...]
    scenario: str

    def load(self, which: str, day: dt.date) -> int:
        return sum(1 for w in self.works if getattr(w, which)[0] <= day <= getattr(w, which)[1])

    def peak(self, which: str) -> int:
        return max(self.load(which, d) for d in self.workdays)

    def overload(self, which: str) -> list[dt.date]:
        """Рабочие дни, когда на стенде больше работ, чем он вмещает."""
        return [d for d in self.workdays if self.load(which, d) > self.capacity]

    def shifts(self, lane: int) -> str:
        values = sorted({w.shift for w in self.works if w.lane == lane})
        sign = "+" if values[0] > 0 else ""
        if len(values) == 1:
            return f"{sign}{values[0]}"
        return f"{sign}{values[0]}–{values[-1]}"

    def span(self) -> tuple[dt.date, dt.date]:
        dates = [d for w in self.works for d in (*w.ref, *w.plan)]
        first, last = min(dates), max(dates)
        start = first.replace(day=1)
        end = dt.date(last.year + (last.month == 12), last.month % 12 + 1, 1)
        return start, end


def _date(value: str) -> dt.date:
    return dt.date.fromisoformat(value)


def report_data(path: Path = REPORT) -> dict[str, Any]:
    """Данные, на которых построен отчёт демонстрации."""
    found = re.search(r'<script[^>]*id="data"[^>]*>(.*?)</script>', path.read_text(encoding="utf-8"), re.S)
    if not found:
        raise SystemExit(f"{path}: нет блока данных")
    data: dict[str, Any] = json.loads(found.group(1))
    return data


def load(path: Path = REPORT) -> Figure:
    """Работы стенда ТС-1: даты исходных планов и плана «Сроки»."""
    data = report_data(path)
    stand = next(r for r in data["resources"] if r["id"] == STAND)
    scenario = next(s for s in data["scenarios"] if s["id"] == SCENARIO)
    order = [p["id"] for p in data["projects"]]
    works = tuple(
        Work(
            lane=order.index(t["project"]),
            ref=(_date(t["ref_start"]), _date(t["ref_finish"])),
            plan=(_date(t["start"]), _date(t["finish"])),
            shift=int(t["shift"]),
        )
        for t in scenario["tasks"]
        if any(d.get("resource") == STAND for d in t.get("demands") or [])
    )
    if not works:
        raise SystemExit(f"{path}: на стенде {STAND} нет работ")
    lanes = tuple(f"ОКР-{i + 1}" for i in range(len(order)))
    label = scenario["label"].split("·", 1)[-1].strip()
    workdays = tuple(_date(d) for d in data["axis"])
    return Figure(stand["name"], int(stand.get("capacity") or 1), lanes, works, workdays, label)


def _n(value: float) -> str:
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def _ru(day: dt.date) -> str:
    return day.strftime("%d.%m.%Y")


def status(fig: Figure, which: str, *, short: bool = False) -> str:
    over = fig.overload(which)
    one = fig.capacity == 1
    if over:
        where = "на одном стенде " if one else f"при ёмкости {fig.capacity} "
        if short:
            where = ""
        return f"до {fig.peak(which)} испытаний сразу {where}· {len(over)} р.д. перегрузки"
    if one:
        return "испытания идут по одному · перегрузки нет"
    return f"не больше {fig.capacity} испытаний сразу · перегрузки нет"


def describe(fig: Figure) -> str:
    """Текст для читалок экрана: то же, что на схеме, словами."""
    over = fig.overload("ref")
    parts = [f"Исходные планы ставят на стенд {fig.stand.split()[-1]} до {fig.peak('ref')} испытаний сразу"]
    if over:
        parts[0] += f": {len(over)} рабочих дней перегрузки с {_ru(over[0])} по {_ru(over[-1])}."
    else:
        parts[0] += "."
    after = fig.overload("plan")
    plan = f"перегрузка {len(after)} р.д." if after else "без перегрузки"
    moves = ", ".join(f"{name} {fig.shifts(i)}" for i, name in enumerate(fig.lanes))
    parts.append(
        f"В принятом плане «{fig.scenario}» испытания идут в очередь, {plan}. Сдвиг в рабочих днях: {moves}."
    )
    return " ".join(parts)


def _text(
    x: float, y: float, body: str, size: int, fill: str, *, bold: bool = False, anchor: str = ""
) -> str:
    weight = ' font-weight="700"' if bold else ""
    align = f' text-anchor="{anchor}"' if anchor else ""
    return (
        f'<text x="{_n(x)}" y="{_n(y)}" font-size="{size}"{weight}{align} fill="{fill}">'
        f"{html.escape(body, quote=False)}</text>"
    )


def _rect(x: float, y: float, w: float, h: float, fill: str, extra: str = "") -> str:
    return f'<rect x="{_n(x)}" y="{_n(y)}" width="{_n(w)}" height="{_n(h)}" fill="{fill}"{extra}/>'


def _panel(fig: Figure, which: str, top: float, t: dict[str, object], g: Layout) -> tuple[list[str], float]:
    series = t["series"]
    assert isinstance(series, tuple)
    start, end = fig.span()
    px = (g.x1 - g.x0) / (end - start).days

    def x(day: dt.date) -> float:
        return g.x0 + (day - start).days * px

    lanes = len(fig.lanes)
    rows = max(fig.peak("ref"), fig.peak("plan"), fig.capacity)
    strip_top = g.y0 + lanes * g.lane + 8
    base = strip_top + rows * g.unit
    plot_h = base + 4
    height = g.pad_top + g.head + g.gap + plot_h + g.pad_bottom
    before = which == "ref"
    out = [f'<g transform="translate(0,{_n(top)})">']
    out.append(_rect(0.5, 0.5, g.width - 1, height - 1, str(t["panel"]), f' rx="12" stroke="{t["border"]}"'))
    title = "Исходные планы ОКР" if before else f"Принятый план «{fig.scenario}»"
    out.append(_text(g.pad_x, g.pad_top + g.title - 1, title, g.title, str(t["ink"]), bold=True))
    over = bool(fig.overload(which))
    cx, cy = g.status_at
    if over:
        out.append(f'<circle cx="{_n(cx)}" cy="{_n(cy)}" r="7" fill="{t["over"]}"/>')
        out.append(_text(cx, cy + 4, "!", 11, str(t["panel"]), bold=True, anchor="middle"))
    else:
        out.append(f'<circle cx="{_n(cx)}" cy="{_n(cy)}" r="7" fill="{t["fine"]}"/>')
        out.append(
            f'<path d="M{_n(cx - 3.4)} {_n(cy)}l2.4 2.4 4.2-4.6" fill="none" stroke="{t["panel"]}" '
            'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>'
        )
    out.append(_text(cx + 14, cy + 4.5, status(fig, which, short=g.short), g.status, str(t["ink"])))

    out.append(f'<g transform="translate({g.pad_x},{g.pad_top + g.head + g.gap})">')
    days = fig.overload(which)
    if days:
        band_end = days[-1] + dt.timedelta(days=1)
        out.append(
            _rect(
                x(days[0]),
                16,
                x(band_end) - x(days[0]),
                base - 16,
                str(t["over"]),
                f' fill-opacity="{t["band"]}"',
            )
        )
    month, index = start, 0
    while month <= end:
        out.append(_rect(x(month), 16, 1, base - 16, str(t["grid"])))
        if month < end and index % g.label_step == 0:
            label = MONTHS[month.month - 1]
            if month == start or (g.jan_year and month.month == 1):
                label += f" {month.year}"
            out.append(_text(x(month) + 4, 12, label, g.small, str(t["ink2"])))
        month = dt.date(month.year + (month.month == 12), month.month % 12 + 1, 1)
        index += 1

    for i, name in enumerate(fig.lanes):
        row = g.y0 + i * g.lane
        out.append(f'<circle cx="4" cy="{_n(row + g.lane / 2)}" r="4" fill="{series[i]}"/>')
        out.append(_text(13, row + g.lane / 2 + 5, name, g.name, str(t["ink"]), bold=True))
    for w in sorted(fig.works, key=lambda w: (w.lane, getattr(w, which)[0])):
        first, last = getattr(w, which)
        left, right = x(first), x(last + dt.timedelta(days=1))
        out.append(
            _rect(
                left + 1,
                g.y0 + w.lane * g.lane + (g.lane - g.bar) / 2,
                right - left - 2,
                g.bar,
                series[w.lane],
                ' rx="4"',
            )
        )

    out.append(_text(0, strip_top + 2 * g.unit + 4, "Загрузка", g.small, str(t["ink2"])))
    day, run = start, None
    runs: list[tuple[dt.date, dt.date, int]] = []
    while day <= end:
        n = fig.load(which, day) if day < end else -1
        if run is None or n != run[2]:
            if run is not None and run[2] > 0:
                runs.append((run[0], day, run[2]))
            run = (day, day, n)
        day += dt.timedelta(days=1)
    for first, stop, n in runs:
        left, width = x(first), x(stop) - x(first)
        inside = min(n, fig.capacity)
        out.append(_rect(left, base - inside * g.unit, width, inside * g.unit, str(t["load"])))
        if n > fig.capacity:
            out.append(_rect(left, base - n * g.unit, width, (n - fig.capacity) * g.unit, str(t["over"])))
    out.append(_rect(g.x0, base, g.x1 - g.x0, 1, str(t["axis"])))
    cap_y = base - fig.capacity * g.unit
    out.append(
        f'<line x1="{_n(g.x0)}" y1="{_n(cap_y)}" x2="{_n(g.x1)}" y2="{_n(cap_y)}" stroke="{t["ink2"]}" '
        'stroke-width="1.5" stroke-dasharray="6 4"/>'
    )
    out.append(_text(g.gutter, cap_y + 4, f"ёмкость {fig.capacity}", g.small, str(t["ink2"])))
    if over:
        peak = fig.peak(which)
        out.append(_text(g.gutter, base - peak * g.unit + 4, f"пик {peak}", g.small, str(t["ink2"])))
    else:
        out.append(_text(g.gutter, 12, "Сдвиг, р.д.", g.small, str(t["ink2"])))
        chip_h = g.lane - 4
        for i in range(lanes):
            row = g.y0 + i * g.lane
            out.append(_rect(g.gutter, row + 2, g.chip, chip_h, str(t["chip"]), f' rx="{_n(chip_h / 2)}"'))
            label = fig.shifts(i)
            out.append(
                _text(
                    g.gutter + g.chip / 2,
                    row + 2 + chip_h / 2 + 4.5,
                    label,
                    g.status,
                    str(t["ink"]),
                    bold=True,
                    anchor="middle",
                )
            )
    out.append("</g></g>")
    return out, height


def render(fig: Figure, theme: str, layout: Layout = WIDE) -> str:
    """SVG схемы: сверху исходные планы, снизу принятый план."""
    t = THEMES[theme]
    g = layout
    top, top_h = _panel(fig, "ref", 0, t, g)
    bottom, bottom_h = _panel(fig, "plan", top_h + g.panel_gap, t, g)
    height = top_h + g.panel_gap + bottom_h
    title = f"Стенд {fig.stand.split()[-1]}: исходные планы ОКР и принятый план «{fig.scenario}»"
    head = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{g.width}" height="{_n(height)}" '
        f'viewBox="0 0 {g.width} {_n(height)}" role="img" aria-labelledby="t d" font-family="{FONT}">'
    )
    lines = [
        head,
        f'<title id="t">{html.escape(title, quote=False)}</title>',
        f'<desc id="d">{html.escape(describe(fig), quote=False)}</desc>',
        *top,
        *bottom,
        "</svg>",
    ]
    return "\n".join(lines) + "\n"


def svg_path(key: str) -> Path:
    return OUT / f"{NAME}-{key}.svg"


def png_path() -> Path:
    return OUT / f"{NAME}.png"


def png_text(data: bytes) -> dict[str, str]:
    """Текстовые поля PNG (tEXt): ключ → значение."""
    fields: dict[str, str] = {}
    pos = 8
    while pos + 8 <= len(data):
        size, kind = struct.unpack(">I4s", data[pos : pos + 8])
        body = data[pos + 8 : pos + 8 + size]
        if kind == b"tEXt" and b"\0" in body:
            key, value = body.split(b"\0", 1)
            fields[key.decode("latin-1")] = value.decode("latin-1")
        pos += 12 + size
    return fields


def png_size(data: bytes) -> tuple[int, int]:
    width, height = struct.unpack(">II", data[16:24])
    return width, height


def _with_text(data: bytes, key: str, value: str) -> bytes:
    body = key.encode("latin-1") + b"\0" + value.encode("latin-1")
    chunk = struct.pack(">I", len(body)) + b"tEXt" + body + struct.pack(">I", zlib.crc32(b"tEXt" + body))
    end = data.rindex(b"IEND") - 4
    return data[:end] + chunk + data[end:]


def svg_size(svg: str) -> tuple[int, int]:
    """Ширина и высота SVG в пикселях, как их задаёт render()."""
    found = re.search(r'width="(\d+)" height="([\d.]+)"', svg)
    if not found:
        raise ValueError("SVG без размеров")
    return int(found.group(1)), round(float(found.group(2)))


def write_png(svg: str, path: Path) -> None:
    from playwright.sync_api import sync_playwright

    width, height = svg_size(svg)
    page_html = f'<html><body style="margin:0;background:#ffffff">{svg}</body></html>'
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=2)
        page.set_content(page_html)
        shot = page.screenshot(clip={"x": 0, "y": 0, "width": width, "height": height})
        browser.close()
    digest = hashlib.sha256(svg.encode("utf-8")).hexdigest()
    path.write_bytes(_with_text(shot, PNG_KEY, digest))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--png", action="store_true", help="ещё PNG 2x светлой темы для презентации")
    args = parser.parse_args()
    fig = load()
    OUT.mkdir(parents=True, exist_ok=True)
    for key, (theme, layout) in FIGURES.items():
        svg_path(key).write_text(render(fig, theme, layout), encoding="utf-8")
        print(svg_path(key).relative_to(ROOT))
    if args.png:
        write_png(render(fig, "light"), png_path())
        print(png_path().relative_to(ROOT))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
