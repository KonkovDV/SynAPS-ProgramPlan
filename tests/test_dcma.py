"""Each of the fourteen DCMA checks passes a clean plan and fails the violation it names."""

from __future__ import annotations

import json
from datetime import date
from typing import Any

import pytest

from synaps_programplan.api import analyze_program
from synaps_programplan.cli import main
from synaps_programplan.dcma import CRITICAL_DELAY_WD, Verdict, _decimal, assess
from synaps_programplan.model import OKRProgram, TaskStatus
from synaps_programplan.synthetic import SyntheticSpec, generate
from tests.conftest import dep, program, stand, task, uses


def _clean(**changes: dict[str, Any]) -> OKRProgram:
    """Start and finish milestones around two resourced works, all finish-to-start.

    ``changes`` maps a task id to the fields it gets on top of the clean plan.
    """
    fields: dict[str, dict[str, Any]] = {
        "s": {"duration": 0},
        "a": {"duration": 10, "demands": uses("st")},
        "b": {"duration": 10, "demands": uses("st")},
        "f": {"duration": 0},
    }
    for task_id, extra in changes.items():
        fields[task_id] = {**fields[task_id], **extra}
    tasks = [task(task_id, row.pop("duration"), **row) for task_id, row in fields.items()]
    return program(tasks, [dep("s", "a"), dep("a", "b"), dep("b", "f")], resources=[stand()])


def _with_links(*links: Any, extra_tasks: list[Any] | None = None) -> OKRProgram:
    base = _clean()
    return program(
        [*base.tasks, *(extra_tasks or [])],
        list(links),
        resources=[stand()],
    )


def _verdict(prog: OKRProgram, number: int, scope: str = "program") -> Verdict:
    return assess(prog).scope(scope).check(number).verdict


def _with_deadline(prog: OKRProgram, deadline: date) -> OKRProgram:
    data = prog.model_dump()
    data["projects"][0]["deadline"] = deadline
    return OKRProgram.model_validate(data)


def test_a_clean_plan_passes_every_check_it_has_data_for() -> None:
    found = assess(_clean()).program
    assert [check.number for check in found.checks] == list(range(1, 15))
    assert found.failed == ()
    skipped = {check.number for check in found.checks if check.verdict is Verdict.NOT_APPLICABLE}
    # Without a baseline or a directive date the baseline checks do not pass, they do not apply.
    assert skipped == {11, 13, 14}
    assert found.passed == found.applicable == 11


@pytest.mark.parametrize(
    ("number", "prog"),
    [
        (1, _with_links(dep("s", "a"), dep("a", "b"), dep("b", "f"), extra_tasks=[task("loose", 5)])),
        (2, _with_links(dep("s", "a"), dep("a", "b", lag=-2), dep("b", "f"))),
        (3, _with_links(dep("s", "a"), dep("a", "b", lag=3), dep("b", "f"))),
        (4, _with_links(dep("s", "a"), dep("a", "b", "SS"), dep("b", "f"))),
        (5, _clean(a={"latest_finish": date(2027, 6, 1)})),
        (7, _clean(b={"deadline": date(2026, 10, 9)})),
        (8, _clean(a={"duration": 50})),
        (9, _clean(a={"planned_start": date(2026, 9, 28), "planned_finish": date(2026, 10, 9)})),
        (10, _clean(b={"demands": []})),
    ],
)
def test_each_planted_violation_fails_its_own_check(number: int, prog: OKRProgram) -> None:
    assert assess(_clean()).program.check(number).verdict is Verdict.PASS
    found = assess(prog).program
    assert found.check(number).verdict is Verdict.FAIL, found.check(number)


def test_high_float_points_at_a_short_branch_beside_a_long_chain() -> None:
    long_chain = _clean(a={"duration": 40}, b={"duration": 40})
    prog = program(
        [*long_chain.tasks, task("side", 5, demands=uses("st"))],
        [*long_chain.dependencies, dep("s", "side"), dep("side", "f")],
        resources=[stand()],
    )
    check = assess(prog).program.check(6)
    assert check.verdict is Verdict.FAIL
    assert check.tasks == ("side",)


def test_float_is_measured_against_the_end_of_the_tasks_own_okr() -> None:
    # A short OKR beside a long one: its work is not "high float" just because the other ends later.
    short = [
        task("s1", 0, project="p1"),
        task("w1", 10, project="p1", demands=uses("st")),
        task("f1", 0, project="p1"),
    ]
    long = [
        task("s2", 0, project="p2"),
        task("w2", 200, project="p2", demands=uses("st")),
        task("f2", 0, project="p2"),
    ]
    links = [dep("s1", "w1"), dep("w1", "f1"), dep("s2", "w2"), dep("w2", "f2")]
    found = assess(program([*short, *long], links, resources=[stand()]))
    assert found.program.check(6).verdict is Verdict.PASS
    assert found.scope("p2").check(8).verdict is Verdict.FAIL  # 200 working days is a long task
    assert found.scope("p1").check(8).verdict is Verdict.PASS


def test_the_critical_path_test_delays_the_first_critical_work() -> None:
    check = assess(_clean()).program.check(12)
    assert check.verdict is Verdict.PASS
    assert check.tasks == ("a",)
    assert f"на {CRITICAL_DELAY_WD} р.д." in check.value


def test_the_critical_path_test_fails_when_durations_do_not_drive_the_finish() -> None:
    # a starts b; b alone sets the finish, so a longer a does not move the end by the full delay.
    prog = program(
        [task("a", 10, demands=uses("st")), task("b", 30, demands=uses("st"))],
        [dep("a", "b", "SS")],
        resources=[stand(capacity=2)],
    )
    check = assess(prog).program.check(12)
    assert check.verdict is Verdict.FAIL
    assert "580 р.д." in check.value


def test_missed_tasks_and_bei_read_the_baseline() -> None:
    late = _clean(a={"baseline_start": date(2026, 9, 1), "baseline_finish": date(2026, 9, 30)})
    found = assess(late).program
    assert found.check(11).verdict is Verdict.FAIL
    assert found.check(14).verdict is Verdict.FAIL
    assert found.check(14).value.startswith("0,00")

    on_time = _clean(
        a={
            "baseline_start": date(2026, 9, 1),
            "baseline_finish": date(2026, 9, 30),
            "status": TaskStatus.DONE,
            "actual_start": date(2026, 9, 1),
            "actual_finish": date(2026, 9, 30),
        },
        b={"baseline_start": date(2026, 10, 5), "baseline_finish": date(2026, 10, 16)},
    )
    found = assess(on_time).program
    assert found.check(11).verdict is Verdict.PASS
    assert found.check(14).verdict is Verdict.PASS


def test_cpli_compares_the_work_left_with_the_time_to_the_directive_date() -> None:
    # 21 working days of work, 15 to the deadline: CPLI 15/21.
    tight = assess(_with_deadline(_clean(), date(2026, 10, 23))).program.check(13)
    assert tight.verdict is Verdict.FAIL
    assert tight.value.startswith("худший по ОКР") and "0,71" in tight.value
    roomy = assess(_with_deadline(_clean(), date(2027, 6, 1))).program.check(13)
    assert roomy.verdict is Verdict.PASS


def test_a_violation_is_reported_for_its_own_okr_and_the_program() -> None:
    p1 = [task("a1", 5, project="p1", demands=uses("st")), task("m1", 0, project="p1")]
    p2 = [task("a2", 5, project="p2"), task("m2", 0, project="p2")]
    prog = program([*p1, *p2], [dep("a1", "m1"), dep("a2", "m2")], resources=[stand()])
    found = assess(prog)
    assert found.scope("p1").check(10).verdict is Verdict.PASS
    assert found.scope("p2").check(10).verdict is Verdict.FAIL
    assert found.program.check(10).verdict is Verdict.FAIL
    assert found.program.check(10).tasks == ("a2",)


def test_the_demo_program_shows_which_okr_plans_to_fix_first() -> None:
    # The program of the demo command: four OKR, seed 7, as in ``SynAPS-ProgramPlan demo``.
    prog = generate(
        SyntheticSpec(
            projects=4,
            seed=7,
            deadline_slack=3.0,
            enterprises=("Конструкторское бюро", "Опытный завод", "Испытательная станция", "Серийный завод"),
        )
    )
    found = assess(prog)
    assert [scope.scope for scope in found.scopes] == ["program", *(p.id for p in prog.projects)]
    assert all(len(scope.checks) == 14 for scope in found.scopes)
    failing = {scope.scope: [check.number for check in scope.failed] for scope in found.scopes}
    assert failing == {"program": [1, 6, 13], "okr1": [], "okr2": [], "okr3": [1, 6, 13], "okr4": [1, 6, 13]}
    assert found.program.check(1).value == "6 из 84 (7,1 %)"
    assert found.program.check(6).value == "20 из 84 (23,8 %)"
    assert found.scope("okr3").check(13).value.startswith("0,79: работы по связям на 313 р.д.")
    # 283 / 299 is under the floor of 0,95 and must not read as 0,95.
    assert found.scope("okr4").check(13).value.startswith("0,94")
    # Rounding down takes off what is measured, not the noise of a product: 1.15 * 100 < 115.
    assert [_decimal(value) for value in (1.15, 0.29, 283 / 299, 0.9999)] == ["1,15", "0,29", "0,94", "0,99"]


def test_the_command_line_prints_a_table_and_json(tmp_path, capsys) -> None:
    path = tmp_path / "program.json"
    path.write_text(_clean(b={"demands": []}).model_dump_json(), encoding="utf-8")

    assert main(["dcma", str(path)]) == 0
    text = capsys.readouterr().out
    assert text.startswith("Проверка графика по 14 пунктам DCMA, дата статуса 05.10.2026")
    assert (
        "10. Ресурсы: работы без назначенных людей и стендов — 1 из 2 (50,0 %); порог 0; за порогом" in text
    )

    assert main(["dcma", str(path), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert [scope["scope"] for scope in payload["scopes"]] == ["program", "p1"]
    assert payload["scopes"][0]["checks"][9]["verdict"] == "fail"

    assert main(["analyze", str(path)]) == 0
    assert json.loads(capsys.readouterr().out)["dcma"]["scopes"][0]["passed"] == 10


def test_the_analysis_service_returns_the_assessment() -> None:
    body = _clean().model_dump_json().encode()
    payload = analyze_program(body)
    dcma = payload["dcma"]
    assert isinstance(dcma, dict)
    assert dcma["status_date"] == "2026-10-05"
