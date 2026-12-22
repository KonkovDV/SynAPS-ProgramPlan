"""Moves of a solved plan that keep every constraint and never worsen its objective.

CP-SAT minimises lateness and then the finish of the program; work that neither
depends on is left wherever the search put it. ``compact`` gives such work a reason:
it starts as early as the rest of the plan allows, and work whose delay counts from an
approved finish (``Adjustments.due_override``) stands as close to it as it can.
"""

from __future__ import annotations

from collections import defaultdict

from synaps_programplan.compiler import (
    Compiled,
    anchor_is_end_dst,
    anchor_is_end_src,
    changeover_leads,
)
from synaps_programplan.model import Dependency, OKRProgram, counted_links

Spans = dict[str, tuple[int, int]]

# Each pass moves every task as far as the others allow, so a move in one pass can free the next.
# Every move brings a task closer to where it is wanted, so the passes end; this only bounds them.
_PASSES = 30


def decided_links(program: OKRProgram, compiled: Compiled) -> list[Dependency]:
    """``between_decided`` links of the program, with their lags as boundaries count them."""
    return between_decided(counted_links(program), compiled)


def between_decided(links: list[Dependency], compiled: Compiled) -> list[Dependency]:
    """Hard links between two dates the plan decides.

    A link into the start of started work is history, and one from its actual start is a bound
    already in the window of the other task (``compile_program``), not a link from the row,
    which starts at index 0 of the axis.
    """
    active = set(compiled.active)
    return [
        edge
        for edge in links
        if edge.hard
        and edge.src_task_id in active
        and edge.dst_task_id in active
        and (edge.dst_task_id not in compiled.fixed_anchor or anchor_is_end_dst(edge.type))
        and (edge.src_task_id not in compiled.fixed_anchor or anchor_is_end_src(edge.type))
    ]


def compact(
    program: OKRProgram, compiled: Compiled, positions: Spans, approved: dict[str, int] | None = None
) -> Spans:
    """``positions`` with every task as early as the others allow, or back at its ``approved`` end.

    ``approved``: task -> the end boundary its lateness counts from. Such a task is not pulled
    before the start that ends it there, and one that stands before it is pushed back, never
    past that boundary: no lateness grows. Without ``approved`` no task moves later at all, so
    the finish cannot grow either. Fixed windows never move.
    """
    board = _Board(program, compiled, positions)
    wanted = {
        task_id: end - (positions[task_id][1] - positions[task_id][0])
        for task_id, end in (approved or {}).items()
        if task_id in positions
    }
    free = [task_id for task_id in positions if not compiled.windows[task_id].fixed]
    for _ in range(_PASSES):
        moved = False
        for task_id in sorted(free, key=lambda t: (board.pos[t][0], t)):
            moved |= board.pull(task_id, wanted.get(task_id, 0))
        for task_id in sorted(wanted.keys() & free, key=lambda t: (-board.pos[t][0], t)):
            moved |= board.push(task_id, wanted[task_id])
        if not moved:
            break
    return board.pos


class _Board:
    """Positions of every task and the units of each capacity row they leave free."""

    def __init__(self, program: OKRProgram, compiled: Compiled, positions: Spans) -> None:
        self.compiled = compiled
        self.pos = dict(positions)
        self.incoming: dict[str, list[Dependency]] = defaultdict(list)
        self.outgoing: dict[str, list[Dependency]] = defaultdict(list)
        for edge in decided_links(program, compiled):
            self.incoming[edge.dst_task_id].append(edge)
            self.outgoing[edge.src_task_id].append(edge)
        # A job books its resources over the changeover before it as well. A job never passes the
        # job before it on its stand, so each lead stays the same while tasks move.
        self.leads = changeover_leads(compiled, self.pos)
        self.jobs: dict[str, list[str]] = defaultdict(list)
        for task_id, (stand, _state) in compiled.stand_task.items():
            if task_id in self.pos and self.length(task_id) > 0:
                self.jobs[stand].append(task_id)
        self.free = {key: list(days) for key, days in compiled.rows.items()}
        for task_id in self.pos:
            self._book(task_id, 1)

    def length(self, task_id: str) -> int:
        start, end = self.pos[task_id]
        return end - start

    def _book(self, task_id: str, sign: int) -> None:
        start, end = self.pos[task_id]
        first = max(0, start - self.leads.get(task_id, 0))
        for key, units in self.compiled.picked[task_id].books.items():
            row = self.free[key]
            for day in range(first, end):
                row[day] -= sign * units

    def _clash(self, task_id: str, start: int) -> int | None:
        """The last day, among the first short day of each row, on which the task does not fit."""
        first = max(0, start - self.leads.get(task_id, 0))
        clash: int | None = None
        for key, units in self.compiled.picked[task_id].books.items():
            row = self.free[key]
            for day in range(first, start + self.length(task_id)):
                if row[day] < units:
                    clash = day if clash is None else max(clash, day)
                    break
        return clash

    def pull(self, task_id: str, floor: int) -> bool:
        """Start the task earlier, at the first day from ``floor`` on that the others allow."""
        start, duration = self.pos[task_id][0], self.length(task_id)
        lower = max(floor, 0, self.compiled.windows[task_id].first_start(duration))
        for edge in self.incoming[task_id]:
            src = self.pos[edge.src_task_id]
            bound = src[anchor_is_end_src(edge.type)] + edge.lag_wd
            lower = max(lower, bound - duration if anchor_is_end_dst(edge.type) else bound)
        for edge in self.outgoing[task_id]:
            if edge.max_lag_wd is not None:
                bound = self.pos[edge.dst_task_id][anchor_is_end_dst(edge.type)] - edge.max_lag_wd
                lower = max(lower, bound - duration if anchor_is_end_src(edge.type) else bound)
        lower = max(lower, self._stand_free_from(task_id))
        if lower >= start:
            return False
        self._book(task_id, -1)
        lead = self.leads.get(task_id, 0)
        while lower < start:
            clash = self._clash(task_id, lower)
            if clash is None:
                break
            lower = clash + lead + 1
        return self._place(task_id, min(lower, start))

    def push(self, task_id: str, ceiling: int) -> bool:
        """Start the task later, at the last day up to ``ceiling`` that the others allow."""
        start, duration = self.pos[task_id][0], self.length(task_id)
        upper = min(ceiling, self.compiled.windows[task_id].last_end(duration) - duration)
        for edge in self.outgoing[task_id]:
            bound = self.pos[edge.dst_task_id][anchor_is_end_dst(edge.type)] - edge.lag_wd
            upper = min(upper, bound - duration if anchor_is_end_src(edge.type) else bound)
        for edge in self.incoming[task_id]:
            if edge.max_lag_wd is not None:
                bound = self.pos[edge.src_task_id][anchor_is_end_src(edge.type)] + edge.max_lag_wd
                upper = min(upper, bound - duration if anchor_is_end_dst(edge.type) else bound)
        upper = min(upper, self._stand_free_until(task_id) - duration)
        if upper <= start:
            return False
        self._book(task_id, -1)
        while upper > start and self._clash(task_id, upper) is not None:
            upper -= 1
        return self._place(task_id, max(upper, start))

    def _place(self, task_id: str, start: int) -> bool:
        """Put the task, taken off the board, at ``start``. True when that moves it."""
        before, duration = self.pos[task_id][0], self.length(task_id)
        self.pos[task_id] = (start, start + duration)
        self._book(task_id, 1)
        return start != before

    def _stand_free_from(self, task_id: str) -> int:
        """Where the changeover owed to the jobs before this one on its stand ends."""
        place = self.compiled.stand_task.get(task_id)
        if place is None or self.length(task_id) == 0:
            return 0
        start = self.pos[task_id][0]
        return max(
            (
                self.pos[job][1] + self._changeover(job, task_id)
                for job in self.jobs[place[0]]
                if job != task_id and self.pos[job][0] < start
            ),
            default=0,
        )

    def _stand_free_until(self, task_id: str) -> int:
        """Where the changeover to the jobs after this one on its stand must begin."""
        horizon = len(self.compiled.axis)
        place = self.compiled.stand_task.get(task_id)
        if place is None or self.length(task_id) == 0:
            return horizon
        start = self.pos[task_id][0]
        return min(
            (
                self.pos[job][0] - self._changeover(task_id, job)
                for job in self.jobs[place[0]]
                if job != task_id and self.pos[job][0] > start
            ),
            default=horizon,
        )

    def _changeover(self, before: str, after: str) -> int:
        stand, state = self.compiled.stand_task[before]
        return self.compiled.changeover_wd.get((stand, state, self.compiled.stand_task[after][1]), 0)
