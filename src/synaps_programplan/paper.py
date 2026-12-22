"""Proofs on paper: a program has no plan, shown by adding up days and with no solver.

Two arguments a person can check with a pencil. A chain: works that follow one another take longer
than the days there are. A window: between two dates some works have to take more of a resource than
the resource has. Both leave rules out (maximum lags, changeovers, who does what), and a program
with no plan under fewer rules has none under all of them. The reverse does not hold: many programs
without a plan have no proof this short.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from synaps_programplan.levers import Adjustments
from synaps_programplan.model import DependencyType, OKRProgram, event_day
from synaps_programplan.second_model import Rules


@dataclass(frozen=True)
class ChainStep:
    task_id: str
    days: int  # the fewest it takes
    wait: int  # at least this many days from the start of the work before it to its own


@dataclass(frozen=True)
class Chain:
    """Works one after another from day ``start``: they need ``need`` days, and there are ``have``."""

    start: int
    steps: tuple[ChainStep, ...]
    need: int  # the waits and the days of the last work
    have: int


@dataclass(frozen=True)
class Share:
    """What one work takes inside a window however early or late it is done."""

    task_id: str
    earliest: int  # it cannot start before this boundary
    latest: int  # it has to end by this one
    days: int  # of it at least fall inside the window
    units: int


@dataclass(frozen=True)
class Window:
    """From day ``start`` up to ``end`` the works take ``need`` unit-days, and there are ``have``."""

    kind: str  # "resource" or "skill"
    name: str
    start: int
    end: int
    need: int
    have: int
    shares: tuple[Share, ...]


@dataclass(frozen=True)
class _Reach:
    earliest: dict[str, int]  # start
    latest: dict[str, int]  # end
    # The work whose link sets the earliest start, and the days between the two starts.
    after: dict[str, tuple[str, int]]


def no_plan_on_paper(program: OKRProgram, levers: Adjustments) -> Chain | Window | None:
    """A proof on paper that no plan keeps to the levers, or None when none this short was found."""
    rules = Rules(program, levers, "finish")
    reach = _reach(rules)
    return _longest_chain(rules, reach) or _tightest_window(rules, reach)


def _reach(rules: Rules) -> _Reach:
    """Earliest starts and latest ends that the links leave, whichever way each work is done."""
    jobs = rules.jobs
    tasks = {task.id: task for task in rules.program.tasks}
    short = {key: min(way.days for way in job.ways) for key, job in jobs.items()}
    long = {key: max(way.days for way in job.ways) for key, job in jobs.items()}
    earliest = {key: job.lo for key, job in jobs.items()}
    latest = {key: _own_end(rules, key) for key in jobs}
    after: dict[str, tuple[str, int]] = {}
    links = [
        (
            edge.src_task_id,
            edge.dst_task_id,
            edge.type in (DependencyType.FS, DependencyType.FF),
            edge.type in (DependencyType.FF, DependencyType.SF),
            edge.lag_wd + event_day(edge, tasks[edge.src_task_id], tasks[edge.dst_task_id]),
        )
        for edge in rules.program.dependencies
        if edge.hard and edge.dst_task_id in jobs
    ]
    # The links have no cycle, so a pass per work is the most it takes.
    for _ in range(len(jobs) + 1):
        moved = False
        for src, dst, from_end, into_end, lag in links:
            if jobs[dst].started and not into_end:
                continue  # history: the work has begun
            if src not in jobs:
                since = rules.done[src][1 if from_end else 0]
            elif from_end:
                since = earliest[src] + short[src]
            else:
                begun = jobs[src].begun
                since = earliest[src] if begun is None else begun
            start = since + lag - (long[dst] if into_end else 0)
            if start > earliest[dst]:
                earliest[dst], moved = start, True
                after.pop(dst, None)
                if src in jobs:
                    after[dst] = (src, start - earliest[src])
            if src in jobs and (from_end or jobs[src].begun is None):
                until = latest[dst] - (0 if into_end else short[dst]) - lag + (0 if from_end else long[src])
                if until < latest[src]:
                    latest[src], moved = until, True
        if not moved:
            break
    return _Reach(earliest, latest, after)


def _own_end(rules: Rules, task_id: str) -> int:
    """The latest end the work itself allows, links aside."""
    job = rules.jobs[task_id]
    return min(job.hi, job.last_start + max(way.days for way in job.ways))


def _longest_chain(rules: Rules, reach: _Reach) -> Chain | None:
    """The chain that misses its date by most: links from the first work to one with a date to keep."""
    short = {key: min(way.days for way in job.ways) for key, job in rules.jobs.items()}
    over = {key: reach.earliest[key] + short[key] - _own_end(rules, key) for key in rules.jobs}
    last = max(sorted(over), key=over.__getitem__, default=None)
    if last is None or over[last] <= 0:
        return None
    steps: list[ChainStep] = []
    here = last
    while here in reach.after:
        before, wait = reach.after[here]
        steps.append(ChainStep(here, short[here], wait))
        here = before
    steps.append(ChainStep(here, short[here], 0))
    start = reach.earliest[here]
    need = sum(step.wait for step in steps) + short[last]
    return Chain(start, tuple(reversed(steps)), need, _own_end(rules, last) - start)


def _tightest_window(rules: Rules, reach: _Reach) -> Window | None:
    """The window with the largest shortage for its size, over every resource and every skill."""
    users: dict[tuple[str, str], list[tuple[str, list[tuple[int, int]]]]] = defaultdict(list)
    for key, job in rules.jobs.items():
        asked = [
            (way.days, {**rules.rows(way), **{("whole", name): units for name, units in way.named.items()}})
            for way in job.ways
        ]
        for row in {row for _days, rows in asked for row in rows}:
            ways = [(days, rows.get(row, 0)) for days, rows in asked]
            if all(days and units for days, units in ways):
                users[row].append((key, ways))
    best: tuple[float, Window] | None = None
    for row in sorted(users):
        found = _shortage(rules, reach, row, users[row])
        if found is not None and (best is None or found[0] > best[0]):
            best = found
    return None if best is None else best[1]


def _shortage(
    rules: Rules, reach: _Reach, row: tuple[str, str], users: list[tuple[str, list[tuple[int, int]]]]
) -> tuple[float, Window] | None:
    # One line per way of a work; a work takes the least of its ways.
    lines = [(at, days, units) for at, (_key, ways) in enumerate(users) for days, units in ways]
    work, days, units = (np.array(column) for column in zip(*lines, strict=True))
    first = np.flatnonzero(np.diff(work, prepend=-1))
    starts = np.array([reach.earliest[key] for key, _ways in users])[work]
    ends = np.array([reach.latest[key] for key, _ways in users])[work]
    until = np.unique(np.concatenate([ends, starts + days]))
    supply = np.concatenate([[0], np.cumsum(rules.units(row))])
    best: tuple[float, int, int] | None = None

    def inside(a: int, b: NDArray[np.int64]) -> NDArray[np.int64]:
        """Days of each line inside [a, b): done as early as it can be, or as late, or all of the window."""
        room: NDArray[np.int64] = np.minimum(starts + days - a, b[:, None] - (ends - days))
        room = np.minimum(np.minimum(days, b[:, None] - a), room)
        out: NDArray[np.int64] = np.maximum(room, 0)
        return out

    for a in np.unique(np.concatenate([starts, ends - days])):
        b = until[(until > a) & (until < len(supply))]
        if a < 0 or not len(b):
            continue
        need = np.minimum.reduceat(inside(a, b) * units, first, axis=1).sum(axis=1)
        have = supply[b] - supply[a]
        short = np.where(need > have, (need - have) / np.maximum(1, have), 0.0)
        k = int(np.argmax(short))
        if short[k] > 0 and (best is None or short[k] > best[0]):
            best = (float(short[k]), int(a), int(b[k]))
    if best is None:
        return None
    share, a, b = best
    taken = inside(a, np.array([b]))[0]
    shares = []
    for at, (key, _ways) in enumerate(users):
        least = min(np.flatnonzero(work == at), key=lambda line: taken[line] * units[line])
        if taken[least]:
            shares.append(
                Share(key, int(starts[least]), int(ends[least]), int(taken[least]), int(units[least]))
            )
    need = sum(row.days * row.units for row in shares)
    kind = "skill" if row[0] == "group" else "resource"
    return share, Window(kind, row[1], a, b, need, int(supply[b] - supply[a]), tuple(shares))
