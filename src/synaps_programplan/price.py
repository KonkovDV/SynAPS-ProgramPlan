"""What a date costs: the cheapest measures that reach it, and why nothing cheaper does.

The date asked for is the finish of one OKR. Every other date stays as good as the accepted plan
has it: no OKR and no dated work ends later than it is due, or than the plan has it when that is
later. A set of measures reaches the date or it does not. When it does there is a plan to show;
when it does not, it is proven that no plan exists.

A measure only gives room (``measures``), so what a set cannot reach no part of it can. That turns
one proof into a fork: with every measure outside the fork the date is still out of reach, hence
whoever reaches it takes at least one measure of the fork, and pays at least for the cheapest way
to take one from every fork known. The search adds forks until that cheapest way itself has a plan.
Then it is the price, and the forks are the proof: a few lines a person can read, each proven by
solvers, some of them with a pencil (``paper``).

This is the implicit hitting set method on the duality of Reiter (1987); a fork is found by
QuickXplain (Junker, 2004).
"""

from __future__ import annotations

import heapq
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import date

from synaps_programplan.calendar import DayCounter, WorkCalendar
from synaps_programplan.levers import Adjustments
from synaps_programplan.measures import (
    Later,
    Measure,
    check_measures,
    later_dates,
    with_measures,
)
from synaps_programplan.model import OKRProgram, TaskStatus, okr_ends, okr_finishes, own_dates
from synaps_programplan.paper import Chain, Window, no_plan_on_paper
from synaps_programplan.planner import SolveConfig, plan
from synaps_programplan.publish import require_attestation
from synaps_programplan.result import Claim, PlanResult
from synaps_programplan.second_model import second_look


@dataclass(frozen=True)
class Fork:
    """At least one of these measures is needed. With none named the date is out of reach at all."""

    measures: tuple[str, ...]
    # Solvers that proved it on their own models: the kernel and the second model.
    proofs: int
    paper: Chain | Window | None


@dataclass(frozen=True)
class NeededFrom:
    """A measure of the set must work from this day on: with the others in force, a day later is late."""

    measure: str
    day: date
    decide_by: date  # the same day less the time from the decision to the first day it works


@dataclass(frozen=True)
class Price:
    """The answer about one date: ``least`` is proven by ``forks``, ``cost`` is the price of a plan."""

    by: date
    least: int
    forks: tuple[Fork, ...]
    # None: no set of measures with a plan was found; with a fork that names nothing there is none.
    cost: int | None = None
    measures: tuple[str, ...] = ()
    finish: date | None = None  # what the plan reaches
    plan: PlanResult | None = None

    @property
    def out_of_reach(self) -> bool:
        return any(not fork.measures for fork in self.forks)

    @property
    def settled(self) -> bool:
        """Nothing is left open: the price is proven, or it is proven that there is none."""
        return self.out_of_reach or self.cost == self.least


class _Dates:
    """Which ends a plan has to keep, in working-day boundaries from the status date."""

    def __init__(self, program: OKRProgram, accepted: PlanResult, project_id: str) -> None:
        calendars = {row.id: WorkCalendar.from_model(row) for row in program.calendars}
        self._counter = DayCounter(calendars[program.program.calendar_id])
        self._base = self._counter.ordinal_on_or_after(program.program.planning_start)
        open_work = {task.id: task for task in program.tasks if task.status is not TaskStatus.DONE}
        # The day of an event on its morning ends one boundary after it.
        self.opens = {key: int(task.opens_day) for key, task in open_work.items()}
        has = {
            row.task_id: row.end_index + self.opens[row.task_id]
            for row in accepted.tasks
            if row.task_id in self.opens
        }
        ends = okr_ends(program)
        self.last: dict[str, list[str]] = {project.id: [] for project in program.projects}
        for key, task in open_work.items():
            if key in ends:
                self.last[task.project_id].append(key)
        if not self.last.get(project_id):
            raise ValueError(f"project {project_id} has no work left: its finish is a fact")
        self.wanted = self.last[project_id]
        self.today = max(has[key] for key in self.wanted)
        self._kept = {
            key: max(has[key], self.boundary(due)) for key, due in own_dates(program).items() if key in has
        }
        for okr in okr_finishes(program):
            tasks = [key for key in okr.tasks if key in has]
            if tasks and okr.project_id != project_id:
                latest = max(has[key] for key in tasks)
                until = latest if okr.due is None else max(latest, self.boundary(okr.due))
                self._kept.update(dict.fromkeys(tasks, until))
        for key in self.wanted:
            self._kept.pop(key, None)

    def boundary(self, day: date) -> int:
        return self._counter.boundary_after(day) - self._base

    def day(self, boundary: int) -> date:
        """The working day that ends at the boundary."""
        return self._counter.date_of(self._base + boundary - 1)

    def levers(self, by: int, later: dict[str, date]) -> Adjustments:
        kept = dict(self._kept)
        for project_id, until in later.items():
            for key in self.last[project_id]:
                if key in kept:
                    kept[key] = max(kept[key], self.boundary(until))
        kept.update(dict.fromkeys(self.wanted, by))
        return Adjustments(extra_hi={key: end - self.opens[key] for key, end in sorted(kept.items())})


class _Search:
    """Asks which sets of measures reach which finish, and never asks what follows from an answer."""

    def __init__(
        self,
        program: OKRProgram,
        accepted: PlanResult,
        measures: Sequence[Measure],
        project_id: str,
        config: SolveConfig,
    ) -> None:
        self.program, self.measures, self.config = program, list(measures), config
        self.dates = _Dates(program, accepted, project_id)
        self.costs = [measure.cost for measure in measures]
        self.all = frozenset(range(len(self.measures)))
        self.forks: list[tuple[frozenset[int], int]] = []  # a fork and the latest finish it holds for
        self.asked = 0
        self._programs: dict[frozenset[int], OKRProgram] = {}
        self._yes: list[tuple[frozenset[int], int]] = [(frozenset(), self.dates.today)]
        self._no: list[tuple[frozenset[int], int]] = []
        self._open: set[tuple[frozenset[int], int]] = set()

    def cost(self, taken: frozenset[int]) -> int:
        return sum(self.costs[index] for index in taken)

    def under(self, taken: frozenset[int], by: int) -> tuple[OKRProgram, Adjustments]:
        """The program with these measures in force, and the ends its plans have to keep."""
        chosen = [self.measures[index] for index in sorted(taken)]
        if taken not in self._programs:
            self._programs[taken] = with_measures(self.program, chosen)
        return self._programs[taken], self.dates.levers(by, later_dates(chosen))

    def reach(self, taken: frozenset[int], by: int) -> bool | None:
        """Is there a plan under these measures with the finish by ``by``? None: not settled in time."""
        if any(known <= taken and finish <= by for known, finish in self._yes):
            return True
        if any(taken <= known and by <= finish for known, finish in self._no):
            return False
        if (taken, by) in self._open:
            return None
        self.asked += 1
        program, levers = self.under(taken, by)
        finish = self._ask(program, levers)
        if finish is None:
            self._open.add((taken, by))
        elif finish < 0:
            self._no.append((taken, by))
        else:
            self._yes.append((taken, finish))
        return None if finish is None else finish >= 0

    def _ask(self, program: OKRProgram, levers: Adjustments) -> int | None:
        """The finish of a plan with these ends, -1 when it is proven that there is none, None otherwise."""
        if no_plan_on_paper(program, levers) is not None:
            return -1
        look = second_look(
            program,
            levers,
            "finish",
            None,
            limit_s=self.config.time_limit_s,
            seed=self.config.seed,
            any_plan=True,
        )
        if look.no_plan:
            return -1
        if look.found is None:
            return None
        return max(look.found.dates[key][1] + self.dates.opens[key] for key in self.dates.wanted)

    def cheapest(self, by: int) -> frozenset[int] | None:
        """The cheapest set that reaches ``by``, as far as it was settled in time; None when none does.

        ``forks`` then holds the proof that nothing is cheaper.
        """
        if self.reach(self.all, by) is False:
            self.forks.append((frozenset(), by))
            return None
        while True:
            taken = _cheapest_cover(self.forks_at(by), self.costs)
            answer = self.reach(taken, by)
            if answer is None:
                return self._some_set(by)
            if answer:
                return taken
            self.forks.append((self._fork(taken, by), by))

    def forks_at(self, by: int) -> list[frozenset[int]]:
        """What is needed to reach a finish is needed for every earlier one."""
        return [fork for fork, finish in self.forks if by <= finish]

    def _some_set(self, by: int) -> frozenset[int] | None:
        """A set with a plan that needs each of its measures, when the cheapest one was not settled."""
        if not self.reach(self.all, by):
            return None
        taken = self.all
        for index in sorted(self.all, key=lambda index: (-self.costs[index], index)):
            if self.reach(taken - {index}, by):
                taken -= {index}
        return taken

    def _fork(self, taken: frozenset[int], by: int) -> frozenset[int]:
        """Measures outside ``taken`` whose absence keeps the date out of reach; none can be left out.

        Of several forks it prefers one of dear measures: that raises the price most.
        """

        def out_of_reach(absent: list[int]) -> bool:
            return self.reach(self.all - frozenset(absent), by) is False

        def shrink(held: list[int], grown: bool, rest: list[int]) -> list[int]:
            if grown and out_of_reach(held):
                return []
            if len(rest) == 1:
                return rest
            first, second = rest[: len(rest) // 2], rest[len(rest) // 2 :]
            low = shrink(held + first, True, second)
            return shrink(held + low, bool(low), first) + low

        rest = sorted(self.all - taken, key=lambda index: (-self.costs[index], index))
        return frozenset(shrink([], False, rest))

    def earliest(self, taken: frozenset[int], by: int) -> int:
        """The earliest finish found under a set that reaches ``by``."""
        late = min(finish for known, finish in self._yes if known <= taken and finish <= by)
        early = 0  # no work ends before the status date
        while late - early > 1:
            middle = (early + late) // 2
            if self.reach(taken, middle):
                late = min(finish for known, finish in self._yes if known <= taken and finish <= middle)
            else:
                early = middle
        return late


def _cheapest_cover(forks: Sequence[frozenset[int]], costs: Sequence[int]) -> frozenset[int]:
    """The cheapest set with a measure of every fork; of equal ones the smallest, then the first."""
    whole = (1 << len(forks)) - 1
    queue: list[tuple[int, int, tuple[int, ...], int]] = [(0, 0, (), 0)]
    seen: set[int] = set()
    while queue:
        cost, size, taken, met = heapq.heappop(queue)
        if met == whole:
            return frozenset(taken)
        if met in seen:
            continue
        seen.add(met)
        open_forks = [fork for at, fork in enumerate(forks) if not met >> at & 1]
        for index in sorted(min(open_forks, key=lambda fork: len(fork))):
            now = met | sum(1 << at for at, fork in enumerate(forks) if index in fork)
            heapq.heappush(queue, (cost + costs[index], size + 1, tuple(sorted((*taken, index))), now))
    raise ValueError("a fork without measures cannot be met")


class Pricing:
    """Questions about the finish of one OKR of a program with an accepted plan."""

    def __init__(
        self,
        program: OKRProgram,
        accepted: PlanResult,
        measures: Sequence[Measure],
        project_id: str,
        config: SolveConfig | None = None,
    ) -> None:
        if project_id not in {project.id for project in program.projects}:
            raise ValueError(f"unknown project {project_id}")
        check_measures(program, measures)
        if any(isinstance(measure, Later) and measure.project_id == project_id for measure in measures):
            raise ValueError(f"a later date for {project_id} is no measure when its own date is asked for")
        require_attestation(program, accepted)
        self.config = config or SolveConfig(time_limit_s=10)
        self._search = _Search(program, accepted, measures, project_id, self.config)
        self._dates = self._search.dates

    @property
    def today(self) -> date:
        """The finish of the OKR in the accepted plan."""
        return self._dates.day(self._dates.today)

    @property
    def asked(self) -> int:
        """Sets of measures a solver or a pencil was asked about so far."""
        return self._search.asked

    def at(self, day: date) -> Price:
        """The cheapest measures that let the OKR finish by this day."""
        return self._price(min(self._dates.boundary(day), self._dates.today))

    def curve(self, most: int = 20) -> Iterator[Price]:
        """The price of every earlier date, from today's finish on: each answer starts where the last ends.

        The first is what the accepted plan leaves unused, at no price. An answer holds for every
        date from ``by`` down to its ``finish``; the next one says what a day earlier takes. The
        last names the date no measures reach, unless ``most`` answers or an unsettled one come first.
        """
        by = self._dates.today
        for _ in range(most):
            price = self._price(by, cheapest_and_earliest=True)
            yield price
            if price.finish is None or not price.settled:
                return
            by = self._dates.boundary(price.finish) - 1

    def _price(self, by: int, *, cheapest_and_earliest: bool = False) -> Price:
        search = self._search
        taken = search.cheapest(by)
        finish = by
        if taken is not None and cheapest_and_earliest:
            finish = search.earliest(taken, by)
            cost = search.cost(taken)
            # Another set at this price may finish earlier still.
            while (other := search.cheapest(finish - 1)) is not None and search.cost(other) <= cost:
                taken, finish = other, search.earliest(other, finish - 1)
        forks = [fork for fork in (self._proven(fork, by) for fork in search.forks_at(by)) if fork.proofs]
        forks = self._needed(forks)
        least = 0 if any(not fork.measures for fork in forks) else self._least(forks)
        price = Price(self._dates.day(by), least, tuple(forks))
        if taken is None:
            return price
        found = self._plan(taken, finish)
        return replace(
            price,
            cost=search.cost(taken),
            measures=tuple(search.measures[index].id for index in sorted(taken)),
            finish=self._dates.day(finish),
            plan=found,
        )

    def _plan(self, taken: frozenset[int], finish: int) -> PlanResult | None:
        """A plan of the program with the measures in force, through the same gate as any other."""
        program, levers = self._search.under(taken, finish)
        result = plan(
            program, self.config, scenario_id="M", label="План с мерами", adjustments=levers, any_plan=True
        )
        if not result.outcome.ok:
            return None
        require_attestation(program, result)
        return result

    def _proven(self, fork: frozenset[int], by: int) -> Fork:
        """The fork with its proofs: the planner is asked for a plan with everything else in force."""
        program, levers = self._search.under(self._search.all - fork, by)
        outcome = plan(program, self.config, adjustments=levers, any_plan=True).outcome
        proofs = outcome.proofs if outcome.claim is Claim.INFEASIBLE else 0
        names = tuple(self._search.measures[index].id for index in sorted(fork))
        return Fork(names, proofs, no_plan_on_paper(program, levers))

    def _least(self, forks: Sequence[Fork]) -> int:
        search = self._search
        index = {measure.id: at for at, measure in enumerate(search.measures)}
        sets = [frozenset(index[name] for name in fork.measures) for fork in forks]
        return search.cost(_cheapest_cover(sets, search.costs))

    def _needed(self, forks: list[Fork]) -> list[Fork]:
        """The forks without which the bound would be lower: the proof as short as it can be cut."""
        nothing = [fork for fork in forks if not fork.measures]
        if nothing:
            return nothing[:1]
        least = self._least(forks)
        # Those with a proof on paper stay longest, and of the others the short ones.
        for fork in sorted(
            forks, key=lambda fork: (fork.paper is not None, -len(fork.measures), fork.measures)
        ):
            rest = [other for other in forks if other is not fork]
            if self._least(rest) == least:
                forks = rest
        return forks
