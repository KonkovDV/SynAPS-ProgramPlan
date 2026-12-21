"""Readiness of critical elements (КЭ) along an accepted plan.

A critical element is a part of the product whose technology readiness level
(УГТ, ГОСТ Р 58048) decides whether the ОКР can move on. A task names the
element and the level the element reaches once the task is finished; a level
is reached when every task marked with it is finished. This module reads those
marks off a plan: for each element, the date each level is reached, the date the
program holds it to, and the working days of reserve or delay.

``checker.py`` checks the order of levels on its own. Here the order is only
reported, so the planner sees which level comes before a lower one.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import date, timedelta

from synaps_programplan.calendar import WorkCalendar
from synaps_programplan.model import OKRProgram, Task, planned_dates
from synaps_programplan.result import PlanResult


@dataclass(frozen=True)
class ReadinessStep:
    element: str
    level: int
    reached: date
    task_ids: tuple[str, ...]
    names: tuple[str, ...]
    target: date | None
    hard: bool
    margin_wd: int | None
    out_of_order: bool

    def as_dict(self) -> dict[str, object]:
        return {
            "element": self.element,
            "level": self.level,
            "reached": self.reached.isoformat(),
            "tasks": list(self.task_ids),
            "names": list(self.names),
            "target": self.target.isoformat() if self.target else None,
            "hard": self.hard,
            "margin_wd": self.margin_wd,
            "out_of_order": self.out_of_order,
        }


def readiness_marks(program: OKRProgram) -> dict[str, dict[int, list[Task]]]:
    """Tasks that mark a readiness level, by element and level."""
    marks: dict[str, dict[int, list[Task]]] = {}
    for task in program.tasks:
        if task.critical_element is None or task.trl_level is None:
            continue
        marks.setdefault(task.critical_element, {}).setdefault(task.trl_level, []).append(task)
    return marks


def readiness_map(program: OKRProgram, plan: PlanResult) -> list[ReadinessStep]:
    """One row per element and level, in the order of elements and levels."""
    marks = readiness_marks(program)
    if not marks:
        return []
    rows = {row.task_id: row for row in plan.tasks}
    calendar = _calendar(program)
    planned = planned_dates(program)
    steps: list[ReadinessStep] = []
    for element in sorted(marks):
        latest_below: date | None = None
        for level in sorted(marks[element]):
            tasks = [task for task in marks[element][level] if task.id in rows]
            if not tasks:
                continue
            reached = max(rows[task.id].finish for task in tasks)
            target, hard = _target(tasks, planned)
            steps.append(
                ReadinessStep(
                    element=element,
                    level=level,
                    reached=reached,
                    task_ids=tuple(task.id for task in tasks),
                    names=tuple(task.name for task in tasks),
                    target=target,
                    hard=hard,
                    margin_wd=None if target is None else _margin(calendar, reached, target),
                    out_of_order=latest_below is not None and reached < latest_below,
                )
            )
            latest_below = reached if latest_below is None else max(latest_below, reached)
    return steps


def unlinked_levels(program: OKRProgram) -> list[tuple[str, int, int, list[str]]]:
    """Pairs of neighbouring levels that no hard link puts in order.

    Without such a link the solver is free to finish the higher level first, and
    the plan then gets a ``READINESS_ORDER`` warning. Returns the element, the
    lower and the higher level, and the tasks of the higher level that no task
    of the lower level reaches through hard links.
    """
    marks = readiness_marks(program)
    if not marks:
        return []
    successors: dict[str, list[str]] = {}
    for edge in program.dependencies:
        if edge.hard:
            successors.setdefault(edge.src_task_id, []).append(edge.dst_task_id)
    out: list[tuple[str, int, int, list[str]]] = []
    for element in sorted(marks):
        levels = sorted(marks[element])
        for lower, higher in zip(levels, levels[1:], strict=False):
            reached = _reachable([task.id for task in marks[element][lower]], successors)
            loose = [task.id for task in marks[element][higher] if task.id not in reached]
            if loose:
                out.append((element, lower, higher, loose))
    return out


def _reachable(sources: list[str], successors: dict[str, list[str]]) -> set[str]:
    seen = set(sources)
    queue = deque(sources)
    while queue:
        for nxt in successors.get(queue.popleft(), []):
            if nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)
    return seen


def _target(tasks: list[Task], planned: dict[str, date]) -> tuple[date | None, bool]:
    """The earliest date the program holds the level to; hard when a deadline sets it.

    A planned date earlier than the deadline wins. An accepted plan always meets
    its deadlines, so only the planned date can show that a level runs late.
    """
    candidates: list[tuple[date, bool]] = []
    for task in tasks:
        if task.hard_finish is not None:
            candidates.append((task.hard_finish, True))
        if task.id in planned:
            candidates.append((planned[task.id], False))
    if not candidates:
        return None, False
    target = min(day for day, _hard in candidates)
    return target, any(hard for day, hard in candidates if day == target)


def _margin(calendar: WorkCalendar, reached: date, target: date) -> int:
    """Working days of reserve (positive) or delay (negative), as lateness is counted."""
    if reached <= target:
        return calendar.count_workdays(reached + timedelta(days=1), target)
    return -max(1, calendar.count_workdays(target + timedelta(days=1), reached))


def _calendar(program: OKRProgram) -> WorkCalendar:
    row = next(c for c in program.calendars if c.id == program.program.calendar_id)
    return WorkCalendar.from_model(row)
