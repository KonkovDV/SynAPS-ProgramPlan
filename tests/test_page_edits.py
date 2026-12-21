"""The record the page's own check is compared with (``scripts/build_page_edits.py``) is current.

``scripts/check_site.py`` makes the recorded edits on the published report in Chromium and
expects these answers. Here the answers are computed again from the programmes of the seeds.
"""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

import pytest
from scripts.build_page_edits import AT_LEAST, RECORD, RULES, broken, case

CASES: list[dict[str, Any]] = json.loads(RECORD.read_text(encoding="utf-8"))["cases"]


@pytest.mark.parametrize("recorded", CASES, ids=lambda row: f"seed{row['seed']}")
def test_the_recorded_answers_are_those_of_the_check(recorded: dict[str, Any]) -> None:
    now = json.loads(json.dumps(case(recorded["seed"]), ensure_ascii=False))
    assert now["edits"] == recorded["edits"], "python scripts/build_page_edits.py"
    assert now["data"] == recorded["data"], "python scripts/build_page_edits.py"


def test_the_record_breaks_every_rule_the_page_checks() -> None:
    seen: Counter[str] = Counter()
    for recorded in CASES:
        seen += broken(recorded)
    assert {rule: seen[rule] for rule in RULES if seen[rule] < AT_LEAST} == {}
