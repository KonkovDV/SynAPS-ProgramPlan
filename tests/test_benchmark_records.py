"""The documents quote the greedy-plan boundary the way benchmarks/greedy_sizes.json measured it."""

from __future__ import annotations

import json
from pathlib import Path

from synaps_programplan.versions import SYNAPS_COMMIT

ROOT = Path(__file__).resolve().parents[1]
RECORD = ROOT / "benchmarks" / "greedy_sizes.json"


def _boundary() -> tuple[int, int, int, int]:
    """(last accepted OKR count, its tasks, first refused OKR count, its tasks), sizes in order."""
    rows = json.loads(RECORD.read_text(encoding="utf-8"))["rows"]
    assert [row["projects"] for row in rows] == list(range(1, len(rows) + 1))
    accepted = [row for row in rows if row["ok"]]
    refused = [row for row in rows if not row["ok"]]
    # One boundary: every size below it gets a plan, every size from it on does not.
    assert accepted and refused and accepted[-1]["projects"] + 1 == refused[0]["projects"]
    assert all(row["claim"] == "HEURISTIC_FEASIBLE" for row in accepted)
    assert all("no feasible constructive slot found" in (row["detail"] or "") for row in refused)
    return accepted[-1]["projects"], accepted[-1]["tasks"], refused[0]["projects"], refused[0]["tasks"]


def test_the_greedy_record_is_of_the_pinned_kernel_and_has_one_boundary() -> None:
    record = json.loads(RECORD.read_text(encoding="utf-8"))
    assert record["kernel_commit"] == SYNAPS_COMMIT
    assert record["seed"] == 42 and record["tasks_per_stage"] == 6
    assert _boundary() == (5, 245, 6, 294)


def test_the_documents_quote_the_greedy_boundary() -> None:
    last, last_tasks, first, first_tasks = _boundary()
    quality = (ROOT / "docs" / "quality-assurance.md").read_text(encoding="utf-8")
    assert f"от 1 до {last} ОКР (49–{last_tasks} работ)" in quality
    assert f"с {first} ОКР ({first_tasks} работы)" in quality
    for name in (
        "LIMITS.md",
        "docs/gap-register.md",
        "docs/pilot-and-roadmap.md",
        "docs/acceptance/murder-board.md",
    ):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert f"до {last} ОКР ({last_tasks} работ)" in text, name
        assert "от двух ОКР" not in text, name


def test_the_second_stand_texts_are_the_limit_record() -> None:
    rows = json.loads((ROOT / "benchmarks" / "what_if_limits.json").read_text(encoding="utf-8"))["rows"]
    evidence = json.loads((ROOT / "evidence.json").read_text(encoding="utf-8"))["demo"]["plans"]
    by = {(row["scenario"], row["time_limit_s"]): row for row in rows}
    # The 8 s rows are the demonstration's own plans.
    for scenario in ("A", "E1"):
        assert by[(scenario, 8)]["tardiness_wd"] == evidence[scenario]["tardiness_wd"]
        assert by[(scenario, 8)]["program_finish"] == evidence[scenario]["finish"]
    proven = by[("E1", 300)]
    assert proven["claim"] == "OPTIMAL" and by[("A", 300)]["claim"] == "OPTIMAL"
    assert proven["program_finish"] == evidence["E1"]["finish"]  # the later finish is not the time limit
    removed = by[("A", 300)]["tardiness_wd"] - proven["tardiness_wd"]
    value = (ROOT / "docs" / "customer-value.md").read_text(encoding="utf-8")
    site = (ROOT / "site" / "index.html").read_text(encoding="utf-8")
    assert f"второй стенд снимает {removed} рабочих дня" in value
    assert f"при доказанном оптимуме&nbsp;— {removed}&nbsp;р.д." in site


def test_the_demo_times_in_the_texts_are_the_timing_record() -> None:
    record = json.loads((ROOT / "benchmarks" / "demo_timing.json").read_text(encoding="utf-8"))
    variants, replan = record["variants"], record["replan"]
    assert variants["count"] == 5 and replan["ok"] and replan["task"] == "okr1.TZ.1"
    seconds = f"{round(variants['seconds'])}"
    replan_s = f"{replan['seconds']:.1f}".replace(".", ",")
    pilot = (ROOT / "docs" / "pilot-and-roadmap.md").read_text(encoding="utf-8")
    assert f"пять вариантов с лимитом 8 с на вариант — {seconds} с" in pilot
    assert f"пересчёт {replan_s} с" in pilot
    moved = replan["moved"]
    assert f"Сдвинулось {moved['moved']} работ" in pilot
    assert f"{moved['downstream']} по связям, {moved['resource']} из-за общих ресурсов" in pilot
    assert moved["other"] == 0 and "**ни одной** без связи с правкой" in pilot
    site = (ROOT / "site" / "index.html").read_text(encoding="utf-8")
    assert f"пять вариантов показа (112 работ)&nbsp;— {seconds}&nbsp;с" in site
    questions = (ROOT / "docs" / "acceptance" / "open-questions.md").read_text(encoding="utf-8")
    assert f"пять вариантов считаются за {seconds} с" in questions
    value = (ROOT / "docs" / "customer-value.md").read_text(encoding="utf-8")
    assert f"пересчитана за {replan_s} с: сдвинулось {moved['moved']} работ" in value


def test_the_rcpspmax_records_are_of_the_pinned_kernel_and_the_tables_quote_them() -> None:
    qa = (ROOT / "docs" / "quality-assurance.md").read_text(encoding="utf-8")
    table = {line.split(" | ")[0].strip("| "): line for line in qa.splitlines() if line.startswith("| j")}
    total = 0
    for name in ("j10", "j20", "j30"):
        record = json.loads((ROOT / "benchmarks" / f"rcpspmax_{name}.json").read_text(encoding="utf-8"))
        assert record["kernel_commit"] == SYNAPS_COMMIT, name
        summary = record["summary"]
        assert summary["false_claims"] == 0 and summary["unanswered"] == 0, name
        assert summary["infeasible_proven"] == summary["reference_infeasible"], name
        assert summary["feasible_found"] == summary["reference_feasible"], name
        total += summary["instances"]
        row = table[name]
        found = f"{summary['feasible_found']} из {summary['reference_feasible']}"
        proven = f"{summary['infeasible_proven']} из {summary['reference_infeasible']}"
        assert f"| {summary['instances']} | {found} | {proven} | " in row, name
        assert f"{summary['matched_optimum']} из {summary['with_optimum']}" in row, name
        assert row.endswith(f"| {summary['mean_seconds']:.2f} с |".replace(".", ",")), name
    assert total == 810
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert f"| RCPSP/max j10, j20, j30 | {total} |" in readme
