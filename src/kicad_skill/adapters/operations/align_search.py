"""The search for a placement in rows over several seeds: each seed's rows on the board, judged, and the best first.

One seed searches in a process of its own (:mod:`~kicad_skill.adapters.krt.part_rows`), which a worker thread waits
for. Everything else is done by the thread that asked:

* It starts the seeds, at most ``jobs`` at once, and it starts the next one before it judges the last. Judging is work
  of this Python, seconds for a board of fifty parts, so a second thread would not make it faster. A free place waits
  for one judging at most.
* It judges each seed's board as it will be written, not as the engine tells of it, and keeps the text of those that
  pass alone.
* It takes an interrupt, which never reaches a worker. The processes are ended first, then the workers remove their
  temporary folders, and only then does the interrupt go on.

What comes out depends on the seeds alone, not on which ends first: the same board and the same seeds give the same
candidates in the same order.
"""

from __future__ import annotations

import logging
import math
import os
import time
from collections import deque
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Protocol

from kicad_skill.adapters.kicad_cli.runner import ToolError, ToolRunner, ToolTimeoutError
from kicad_skill.adapters.krt.part_rows import RowSearch
from kicad_skill.domain.pcb.cooling import cooling_layout
from kicad_skill.domain.pcb.copper_fit import misfits_beside_vias
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import apply_moves
from kicad_skill.domain.pcb.row_judge import SearchEnd, missed, placement_figures, rank
from kicad_skill.domain.pcb.row_problem import PartRole

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

    from kicad_skill.adapters.krt.part_rows import RowAnswer
    from kicad_skill.domain.pcb.copper_fit import StandingVia
    from kicad_skill.domain.pcb.moves import PartMove
    from kicad_skill.domain.pcb.net_clearances import NetClearances
    from kicad_skill.domain.pcb.row_judge import Miss, PlacementFigures, RowTerms
    from kicad_skill.domain.pcb.row_problem import RowProblem

__all__ = [
    "Candidate",
    "NamesLeft",
    "NothingToMoveError",
    "RunsSeed",
    "SearchPlan",
    "SearchResult",
    "SearchStart",
    "SeedResult",
    "SeedsFailedError",
    "searched",
]

logger = logging.getLogger(__name__)

#: How long the thread that asked waits at a time, s. On Windows a wait takes no interrupt before it is over.
_STEP = 0.25

#: Seconds of one seed: this times parts ** 1.4 times (mm2 of board) ** 0.4, for the passes a search has when nothing
#: else is said. The exponents and the high end are from invented boards of 28 to 68 parts on 2700 to 16000 mm2 while
#: other programs kept every core busy; the low end is from other boards on a quiet machine.
_SECONDS = (0.006, 0.02)
_USUAL = RowSearch(seed=0)

#: From here on a time is said in minutes, s.
_MINUTES = 100

#: The engine takes a seed of 64 bits without a sign.
_SEEDS = range(2**64)


class RunsSeed(Protocol):
    """Runs one seed: :func:`~kicad_skill.adapters.krt.part_rows.part_rows` with its build bound."""

    def __call__(self, problem: RowProblem, search: RowSearch, /, *, runner: ToolRunner) -> RowAnswer: ...


class NamesLeft(Protocol):
    """The parts of a board whose names found no place, by the project's limits for silkscreen."""

    def __call__(self, text: str, /) -> Sequence[str]: ...


class NothingToMoveError(ValueError):
    """Every part stands, so no seed can change anything; no process was started."""


@dataclass(frozen=True)
class SearchStart:
    """The board the search starts from, and what it and every candidate are measured by.

    Attributes:
        text: the board as :func:`~kicad_skill.domain.pcb.unrouted.without_routing` leaves it.
        terms: the parts that stand, the hot ones and the plug room. The same for the start and each candidate: a hot
            part told from a moved board could be another one, and the figures would not compare.
        vias: the vias that stay and do not give way.
        clearances: how far copper of two nets keeps apart.
    """

    text: str
    terms: RowTerms
    vias: tuple[StandingVia, ...]
    clearances: NetClearances


@dataclass(frozen=True)
class SearchPlan:
    """Which seeds search, how many at once and how.

    Attributes:
        seeds: the seeds, in any order; one named twice searches once.
        jobs: how many processes run at once. More than there are seeds is as many as there are.
        search: how each seed searches; its own seed is not used.

    Raises:
        ValueError: there is no seed, one the engine cannot take, or no job.
    """

    seeds: tuple[int, ...] = tuple(range(12))
    jobs: int = 4
    search: RowSearch = _USUAL

    def __post_init__(self) -> None:
        if not self.seeds:
            raise ValueError("no seed to search with")
        if wrong := [seed for seed in self.seeds if seed not in _SEEDS]:
            raise ValueError(f"a seed is a whole number from 0 to {_SEEDS[-1]}, not {wrong[0]}")
        if self.jobs < 1:
            raise ValueError(f"at least one seed has to run at a time, not {self.jobs}")


@dataclass(frozen=True)
class SeedResult:
    """What became of one seed: it failed, it missed a gate, or it passed.

    Attributes:
        seed: the seed.
        seconds: how long its process ran. No part of what is compared: two runs of one seed differ in it alone.
        figures: its board's figures; ``None`` when the seed failed.
        missed: the gates it misses.
        names_left: the parts whose names found no place, asked of a board that passes alone: ``None`` is not asked,
            and the ``names_left`` of its ``figures`` is then empty and says nothing.
        same_as: the seed of the candidate with the same moves, when that is another one.
        failure: why the seed gave no board; ``""`` when it gave one.
    """

    seed: int
    seconds: float = field(compare=False)
    figures: PlacementFigures | None = None
    missed: tuple[Miss, ...] = ()
    names_left: tuple[str, ...] | None = None
    same_as: int | None = None
    failure: str = ""

    @property
    def passed(self) -> bool:
        """Whether it gave a board that misses no gate."""
        return self.figures is not None and not self.missed


@dataclass(frozen=True)
class Candidate:
    """A placement that misses no gate.

    Attributes:
        seed: the seed that found it, the lowest one when several did.
        figures: its figures, with the names left on it.
        text: the start with its parts moved.
        moves: what moved.
        rows: the parts of each row, in their order along it.
    """

    seed: int
    figures: PlacementFigures
    text: str
    moves: tuple[PartMove, ...]
    rows: tuple[tuple[str, ...], ...]


@dataclass(frozen=True)
class SearchResult:
    """What the seeds found.

    Attributes:
        start: the figures of the board the search started from.
        seeds: every seed, by its number.
        candidates: the placements that miss no gate, the best first; none when no seed made the board calmer.
    """

    start: PlacementFigures
    seeds: tuple[SeedResult, ...]
    candidates: tuple[Candidate, ...]


class SeedsFailedError(ToolError):
    """No seed gave a board. The message tells every reason once.

    Attributes:
        failed: the seeds that ran, by their number; the others were not started.
    """

    def __init__(self, message: str, failed: tuple[SeedResult, ...]) -> None:
        super().__init__(message)
        self.failed = failed


def searched(
    problem: RowProblem, start: SearchStart, plan: SearchPlan, *, run: RunsSeed, names: NamesLeft
) -> SearchResult:
    """The placements in rows that the seeds of ``plan`` find for ``problem``, judged against ``start``, best first.

    A seed whose process dies, answers wrongly or runs out of time is told of in the result, and the others go on.
    Only when the first seeds, two or as many as run at once, all fail alike are the others not started: what stops
    those would stop each of them.

    Args:
        problem: the board of ``start`` as the engine takes it.
        start: the board, and what it and every candidate are measured by.
        plan: which seeds, how many at once and how they search.
        run: runs one seed.
        names: asked of the start and of every board that misses no gate.

    Raises:
        NothingToMoveError: every part stands.
        ValueError: ``problem`` asks for another plug room than ``start`` is judged by.
        SeedsFailedError: no seed gave a board.
        KrtBuildError: the router's build has no such engine.
        PlacementError, BoardFileError, BoardGeometryError: ``start`` is no whole board or not the one of ``problem``.
    """
    _require_a_search(problem, start, plan)
    figures = _figures(start, start.text)
    judge = _Judge(start, replace(figures, names_left=tuple(names(start.text))), names)
    _log_the_start(problem, plan)

    def ask(seed: int, runner: ToolRunner) -> _Ended:
        began = time.monotonic()
        try:
            answer = run(problem, replace(plan.search, seed=seed), runner=runner)
        except ToolError as error:
            return _Ended(seed, time.monotonic() - began, error)
        return _Ended(seed, time.monotonic() - began, answer)

    # The runner is left first: that ends the processes, and only then can the pool's threads come to their end.
    with ThreadPoolExecutor(_at_once(plan), thread_name_prefix="seed") as pool, ToolRunner() as runner:
        seeds = _Seeds(plan, lambda seed: pool.submit(ask, seed, runner))
        for ended in seeds.ended():
            judge.take(ended)
            left = seeds.count - len(judge.results)
            _log_the_end(judge.results[-1], judge.before, like=seeds.failed_like(ended), left=left)
    if not judge.gave_a_board:
        raise SeedsFailedError(seeds.failures(), judge.by_seed())
    return judge.result()


def _asked(plug_room: float | None) -> str:
    return "the room of its type" if plug_room is None else f"{plug_room} mm"


def _require_a_search(problem: RowProblem, start: SearchStart, plan: SearchPlan) -> None:
    if problem.plug_room != start.terms.plug_room:
        raise ValueError(
            f"the seeds would keep {_asked(problem.plug_room)} at each plug, but are judged by "
            f"{_asked(start.terms.plug_room)}"
        )
    if all(part.role is PartRole.STANDS for part in problem.parts):
        raise NothingToMoveError("no part can move: every one is locked, held by its role or named as fixed")


def _at_once(plan: SearchPlan) -> int:
    return min(plan.jobs, len(set(plan.seeds)))


@dataclass(frozen=True)
class _Ended:
    """A run that ended with an answer or failed."""

    seed: int
    seconds: float
    outcome: RowAnswer | ToolError


class _Seeds:
    """The seeds that wait, those that run, and how the ones that failed did."""

    def __init__(self, plan: SearchPlan, start: Callable[[int], Future[_Ended]]) -> None:
        self._waiting = deque(sorted(set(plan.seeds)))
        self.count = len(self._waiting)
        self._start = start
        self._places = _at_once(plan)
        self._first = max(2, plan.jobs)
        self._running: set[Future[_Ended]] = set()
        self._answered = False
        self._failed: dict[tuple[str, ...], dict[int, str]] = {}

    def ended(self) -> Iterator[_Ended]:
        """Each run when it ended; before it is given, the next seed has its place."""
        ready: deque[_Ended] = deque()
        self._fill()
        while ready or self._running:
            done, self._running = wait(self._running, 0 if ready else _STEP, FIRST_COMPLETED)
            for ended in sorted((run.result() for run in done), key=lambda run: run.seed):
                self._note(ended)
                ready.append(ended)
            self._fill()
            if ready:
                yield ready.popleft()

    def _fill(self) -> None:
        while self._waiting and len(self._running) < self._places and self._may_go_on():
            seed = self._waiting.popleft()
            logger.info("seed %d: started", seed)
            self._running.add(self._start(seed))

    def _may_go_on(self) -> bool:
        """Whether another seed may do better: one answered, two failed differently, or too few were tried to tell."""
        tried = self.count - len(self._waiting)
        return self._answered or len(self._failed) > 1 or tried < self._first

    def _note(self, ended: _Ended) -> None:
        if isinstance(ended.outcome, ToolError):
            self._failed.setdefault(_kind(ended.outcome), {})[ended.seed] = str(ended.outcome)
        else:
            self._answered = True

    def failed_like(self, ended: _Ended) -> int:
        """The seed that was the first to fail as this one did; its own number for the first, or when it answered."""
        return next((next(iter(of)) for of in self._failed.values() if ended.seed in of), ended.seed)

    def failures(self) -> str:
        """Why no seed gave a board, each reason once, in the words of the lowest seed that has it."""
        left = len(self._waiting)
        first, rest = ("the first ", f"; the other {left} were not started") if left else ("", "")
        told = sorted(sorted(of.items()) for of in self._failed.values())
        lines = [f"{_seeds(len(of))} {', '.join(str(seed) for seed, _ in of)}: {of[0][1]}" for of in told]
        ran = self.count - left
        return "\n".join([f"no placement came from {first}{ran} {_seeds(ran)}{rest}", *lines])


def _seeds(count: int) -> str:
    return "seed" if count == 1 else "seeds"


def _kind(error: ToolError) -> tuple[str, ...]:
    """What two failures share when they are the same one.

    A process past its time tells its paths and its seed, so there the kind of error says it. Otherwise the first line
    is what happened and the last one the engine's own word; between them can be paths.

    Example:
        >>> _kind(ToolTimeoutError("/tmp/a did not finish")) == _kind(ToolTimeoutError("/tmp/b did not finish"))
        True
        >>> _kind(ToolError("exited 1:\\n/tmp/a\\nwhy")) == _kind(ToolError("exited 1:\\n/tmp/b\\nwhy"))
        True
        >>> _kind(ToolError("exited 1:\\nwhy")) == _kind(ToolError("exited 1:\\nwhy not"))
        False
    """
    if isinstance(error, ToolTimeoutError):
        return (ToolTimeoutError.__name__,)
    return (type(error).__name__, *_ends(str(error)))


def _ends(reason: str) -> tuple[str, str]:
    """The first and the last line of ``reason``."""
    lines = reason.splitlines() or [""]
    return lines[0], lines[-1]


class _Judge:
    """Judges each answer when it comes, and keeps no board but the text of those that pass."""

    def __init__(self, start: SearchStart, before: PlacementFigures, names: NamesLeft) -> None:
        self._start = start
        self.before = before
        self._names = names
        self.results: list[SeedResult] = []
        self._passed: list[Candidate] = []

    def take(self, ended: _Ended) -> None:
        if isinstance(ended.outcome, ToolError):
            self.results.append(SeedResult(ended.seed, ended.seconds, failure=str(ended.outcome)))
        else:
            self.results.append(self._judged(ended.seed, ended.seconds, ended.outcome))

    def _judged(self, seed: int, seconds: float, answer: RowAnswer) -> SeedResult:
        start = self._start
        # No capacitor goes along with a part: the engine tells of the move of each.
        put = apply_moves(start.text, answer.moves, caps={}, overhang=start.terms.roles.overhang)
        beside = misfits_beside_vias(put.text, (), start.vias, parts=put.moved, clearances=start.clearances)
        figures = _figures(start, put.text)
        end = SearchEnd(answer.legal, answer.broken, put.misfits, beside)
        if misses := missed(self.before, figures, end):
            return SeedResult(seed, seconds, figures, misses)
        left = tuple(self._names(put.text))
        figures = replace(figures, names_left=left)
        self._passed.append(Candidate(seed, figures, put.text, answer.moves, answer.rows))
        return SeedResult(seed, seconds, figures, names_left=left)

    @property
    def gave_a_board(self) -> bool:
        return any(one.figures is not None for one in self.results)

    def by_seed(self) -> tuple[SeedResult, ...]:
        return tuple(sorted(self.results, key=lambda one: one.seed))

    def result(self) -> SearchResult:
        """The seeds by number and the candidates by rank, each placement once."""
        found: dict[tuple[PartMove, ...], Candidate] = {}
        for one in sorted(self._passed, key=lambda one: rank(one.figures, one.seed)):
            found.setdefault(one.moves, one)
        same = {one.seed: found[one.moves].seed for one in self._passed if found[one.moves] is not one}
        seeds = tuple(replace(one, same_as=same.get(one.seed)) for one in self.by_seed())
        return SearchResult(self.before, seeds, tuple(found.values()))


def _figures(start: SearchStart, text: str) -> PlacementFigures:
    """The figures of ``text``, the start or a board made from it, with no name asked."""
    board = read_board(text)
    coolings = cooling_layout(board, start.terms.hot)  # the project's rules place its vias, and only its area counts
    return placement_figures(board, start.terms, coolings=coolings, names_left=())


def _log_the_start(problem: RowProblem, plan: SearchPlan) -> None:
    parts = [part for part, reference in zip(problem.parts, problem.references) if reference]  # noqa: B905 - as many
    logger.info(
        "putting %d of %d parts into rows with %d seeds, %d at a time: %s",
        sum(part.role is not PartRole.STANDS for part in parts),
        len(parts),
        len(set(plan.seeds)),
        _at_once(plan),
        _expected(problem, plan),
    )


def _log_the_end(one: SeedResult, before: PlacementFigures, *, like: int, left: int) -> None:
    if like != one.seed:
        became = f"failed as seed {like} did"
    elif one.figures is None:
        became = f"failed: {' '.join(dict.fromkeys(_ends(one.failure)))}"  # the result has it whole
    elif one.missed:
        became = f"missed: {', '.join(dict.fromkeys(miss.gate.value for miss in one.missed))}"
    else:
        became = f"passed, figure {one.figures.alignment.total} from {before.alignment.total}"
    level = logging.WARNING if one.figures is None else logging.INFO
    logger.log(level, "seed %d: %.0f s, %s; %d %s left", one.seed, one.seconds, became, left, _seeds(left))


def _expected(problem: RowProblem, plan: SearchPlan) -> str:
    """How long the seeds may take, from the size of the board: a range, since other programs may want the cores too."""
    board = problem.board
    size = sum(map(bool, problem.references)) ** 1.4 * ((board.x1 - board.x0) * (board.y1 - board.y0)) ** 0.4
    turns = math.ceil(len(set(plan.seeds)) / min(_at_once(plan), os.cpu_count() or 1))
    low, high = (_spoken(factor * size * turns * plan.search.passes / _USUAL.passes) for factor in _SECONDS)
    return f"about {low}" if low == high else f"about {low} to {high}"


def _spoken(seconds: float) -> str:
    """A time as it is said.

    Example:
        >>> _spoken(0.2), _spoken(89.7), _spoken(100)
        ('1 s', '90 s', '2 min')
    """
    return f"{max(seconds, 1):.0f} s" if seconds < _MINUTES else f"{seconds / 60:.0f} min"
