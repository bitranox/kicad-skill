"""``board align-parts``: put the parts of a placed board in line, route the board anew and write it when it is whole.

1. **Ask** everything that would end every placement alike, the cheapest first, and refuse the board then: the write
   guard, the files named, what :func:`~kicad_skill.adapters.operations.align_checks.aligned_board` asks of the board,
   whether two parts can move, kicad-cli (the start is measured with it) and the router's build at last, which may take
   a minute to make.
2. **Search** with every seed (:func:`~kicad_skill.adapters.operations.align_search.searched`). Only a placement calmer
   than the start that keeps what the start had is a candidate.
3. **Weigh** the first of them: one hardly calmer than the start is not worth routing a board anew, so nothing is
   written then (:func:`~kicad_skill.domain.pcb.row_judge.worth_writing`). It is the first in rank that is asked, for
   a calmer one behind it lacks plug room or names the first has.
4. **Finish** the candidates in the order of their rank (:func:`~kicad_skill.adapters.operations.align_finish.finished`)
   until one is whole or as many were tried as the caller allows; those not worth it are left out. With ``place_only``
   the first candidate is taken as it was placed.
5. **Write** it once, at the end, when the board, its project and its rules are as they were read: the result was
   checked against all of them.

**Three answers.** ``yes``: written. ``no``: nothing was written, and ``not_written`` says whether no calmer placement
was found, or none calm enough to be worth it, or none of those found could be finished, or the write was refused. An
error is something that stands in the way of every placement, of this board or on this machine; nothing was written then
either.

The user's folder is not touched before the write. All work is done in temporary folders, which an interrupt removes as
the processes end.
"""

from __future__ import annotations

import logging
import tempfile
import time
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Final, Protocol

from kicad_skill.adapters.input_files import existing_file
from kicad_skill.adapters.kicad_files.board_as_read import BoardAsRead
from kicad_skill.adapters.kicad_files.guarded_write import check_write
from kicad_skill.adapters.krt.part_rows import RowSearch, part_rows
from kicad_skill.adapters.krt.provision import KrtBuildError, provision
from kicad_skill.adapters.operations.align_checks import ProjectFiles, aligned_board
from kicad_skill.adapters.operations.align_finish import cannot_finish, finished, measured_start
from kicad_skill.adapters.operations.align_report import (
    AlignPartsData,
    FinishedData,
    chosen_data,
    found_data,
    start_data,
    taken_data,
    why_no_candidate,
    why_none_finished,
    why_not_worth_it,
)
from kicad_skill.adapters.operations.align_search import SearchPlan, searched
from kicad_skill.adapters.operations.board_labels import names_left
from kicad_skill.adapters.operations.board_texts import texts_note
from kicad_skill.adapters.operations.board_write import write_board
from kicad_skill.adapters.operations.results import (
    Answer,
    Outcome,
    RefusedData,
    Skipped,
    seconds_since,
    write_data,
)
from kicad_skill.adapters.operations.route_order import order_request
from kicad_skill.adapters.operations.routing_inputs import AlignPartsInput
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.part_kinds import StandReason
from kicad_skill.domain.pcb.pintypes import with_pin_types
from kicad_skill.domain.pcb.roles import PinTypeSource
from kicad_skill.domain.pcb.row_judge import placement_findings, worth_writing
from kicad_skill.domain.pcb.row_problem import PartRole
from kicad_skill.domain.pcb.screw_rings import is_ring_group
from kicad_skill.domain.routing.rules import RouteRules

if TYPE_CHECKING:
    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.adapters.operations.align_checks import AlignBoard
    from kicad_skill.adapters.operations.align_finish import FinishedBoard, StartBoard
    from kicad_skill.adapters.operations.align_search import (
        Candidate,
        NamesLeft,
        RunsSeed,
        SearchResult,
        SearchStart,
    )
    from kicad_skill.domain.pcb.roles import GivenRoles
    from kicad_skill.domain.pcb.row_problem import RowProblem
    from kicad_skill.domain.pcb.unrouted import TakenNet

__all__ = ["AlignSteps", "align_board_parts"]

_COMMAND: Final = "board align-parts"
_LEAST_MOVING: Final = 2  # one part alone makes no row

logger = logging.getLogger(__name__)


class _Searches(Protocol):
    def __call__(
        self, problem: RowProblem, start: SearchStart, plan: SearchPlan, *, run: RunsSeed, names: NamesLeft
    ) -> SearchResult: ...


class _Measures(Protocol):
    def __call__(self, text: str, *, pcb: Path, hot: frozenset[str]) -> StartBoard: ...


class _Finishes(Protocol):
    def __call__(
        self, text: str, *, start: StartBoard, roles: GivenRoles | None, settings: KrtSettings
    ) -> FinishedBoard: ...


class _Engines(Protocol):
    def __call__(self, settings: KrtSettings, *, draws: bool) -> RunsSeed: ...


def _engine(settings: KrtSettings, *, draws: bool) -> RunsSeed:
    """What runs one seed, the router built when it is missing; with ``draws`` it has to draw tracks as well.

    Raises:
        KrtSourceError, ToolMissingError, KrtBuildError: the router could not be built, or was without an engine.
        ToolError: a step of the build could not start or ran past its time.
    """
    installation = provision(settings).installation
    if (lacks := installation.rows_problem) is not None:
        raise KrtBuildError(f"this router cannot put a board's parts into rows: {lacks}")
    if draws and (lacks := installation.drawing_problem) is not None:
        raise KrtBuildError(f"this router cannot draw a board's tracks anew: {lacks} (--place-only draws none)")
    return partial(part_rows, installation)


@dataclass(frozen=True)
class AlignSteps:
    """The long steps of a run.

    Attributes:
        measure: measure the board as it was, with kicad-cli.
        engine: get the router ready.
        search: search with every seed.
        finish: route, draw and check one placement.
    """

    measure: _Measures = measured_start
    engine: _Engines = _engine
    search: _Searches = searched
    finish: _Finishes = finished


def align_board_parts(
    board: str | Path,
    request: AlignPartsInput | None = None,
    *,
    settings: KrtSettings,
    force: bool = False,
    steps: AlignSteps | None = None,
) -> Outcome:
    """Put the parts of the placed ``board`` in line, route it anew and write it.

    Args:
        board: the placed ``.kicad_pcb``, routed or not; its loose tracks go.
        request: what stays, which rows are wanted and how much is tried.
        settings: where the router build is; it is built when it is missing.
        force: write over uncommitted changes (a ``.bak`` keeps them); never past a KiCad lock, and never over a
            change made while the command ran.
        steps: the long steps; the real ones when left out.

    Raises:
        InputError: a file is missing or of another kind, the board has routed blocks, a broken block group or copper
            that is locked or in a group of the user's.
        ValueError: a named part is not on the board; :class:`~kicad_skill.domain.pcb.row_problem.RowProblemError` and
            :class:`~kicad_skill.domain.pcb.redraw_error.RedrawError` for a board the engines do not take.
        BoardFileError, BoardGeometryError: the file is not a whole board.
        KicadCliError, ReportError: kicad-cli is missing, or could not check the board.
        KrtSourceError, ToolMissingError, KrtBuildError: the router could not be built, or was without an engine.
        SeedsFailedError: no seed gave a placement.
    """
    started = time.monotonic()
    request = request or AlignPartsInput()
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    decision = check_write(pcb, force=force)
    if not decision.allowed:
        return Outcome(command=_COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(decision)))
    order = order_request(RouteRules(), roles_file=request.roles, netlist_file=request.netlist)
    read, files = BoardAsRead(pcb), ProjectFiles.read(pcb)
    with tempfile.TemporaryDirectory(prefix="kicad_skill_align_", ignore_cleanup_errors=True) as tmp:
        ready = aligned_board(read.text, files.copied_to(Path(tmp), read.content), request, order)
        run = _Run(request, ready, order.given, settings, steps or AlignSteps(), start_data(str(pcb), ready, request))
        placed = run.placed(read.text)
    data, skipped = run.data, [*ready.skipped, *run.skipped]
    if placed is not None:
        data, lost = _written(data, read, files, placed, force=force)
        skipped += lost
    answer = Answer.YES if data.write is not None and data.write.written else Answer.NO
    data = data.model_copy(update={"seconds": seconds_since(started)})
    return Outcome(command=_COMMAND, answer=answer, data=data, skipped=tuple(skipped))


@dataclass(frozen=True)
class _Placed:
    """The board to write, and the old routing it no longer has."""

    text: str
    taken: tuple[TakenNet, ...]


def _written(
    data: AlignPartsData, read: BoardAsRead, files: ProjectFiles, placed: _Placed, *, force: bool
) -> tuple[AlignPartsData, tuple[Skipped, ...]]:
    """``data`` with the write of ``placed``, or why there was none, and what the user's groups lost by it."""
    if changed := files.changed():
        why = f"{' and '.join(changed)} changed during the run, and the result was checked against what stood there"
        return data.model_copy(update={"not_written": why}), ()
    wrote = write_board(read, placed.text.encode("utf-8"), force=force, redrawn=is_ring_group)
    update = {
        "write": wrote.data,
        "not_written": wrote.not_written,
        "taken_off": taken_data(placed.taken) if wrote.written else [],
        "texts_note": texts_note(read.text) if wrote.written else "",
    }
    return data.model_copy(update=update), wrote.skipped


@dataclass
class _Run:
    """One run past the questions; ``data`` tells what is known so far."""

    request: AlignPartsInput
    ready: AlignBoard
    given: GivenRoles | None
    settings: KrtSettings
    steps: AlignSteps
    data: AlignPartsData
    skipped: list[Skipped] = field(default_factory=list[Skipped])

    def placed(self, text: str) -> _Placed | None:
        """The board to write; ``None`` when there is none, and ``data.not_written`` says why.

        Args:
            text: the board as read, its old routing on it.
        """
        if why := _cannot_move(self.ready):
            self._tell(not_written=why)
            return None
        only = self.request.place_only
        start = None if only else self.steps.measure(text, pcb=self.ready.copy, hot=self.ready.hot)
        if start is not None and (why := cannot_finish(start)):
            self._tell(not_written=why)
            return None
        engine = self.steps.engine(self.settings, draws=not only)
        names = partial(names_left, limits=self.ready.limits)
        result = self.steps.search(self.ready.problem, self.ready.start, self._plan(), run=engine, names=names)
        self.data = found_data(self.data, result)
        if not result.candidates:
            self._tell(not_written=why_no_candidate(result, routed=self.ready.routed, rows=self.request.rows))
            return None
        if worth_writing(result.start, result.candidates[0].figures) is None:
            self._choose(result, result.candidates[0])
            self._tell(not_written=why_not_worth_it(result, routed=self.ready.routed, rows=self.request.rows))
            return None
        return self._as_placed(result) if start is None else self._finished(result, start)

    def _tell(self, **update: object) -> None:
        self.data = self.data.model_copy(update=update)

    def _plan(self) -> SearchPlan:
        asked = self.request
        search = RowSearch(seed=0, row_gap=asked.row_gap, start=asked.keep_start)
        return SearchPlan(tuple(range(asked.seeds)), asked.jobs, search)

    def _choose(self, result: SearchResult, chosen: Candidate, *, finished_as: str | None = None) -> None:
        """Tell of ``chosen``, as it was placed or as it was finished."""
        findings = chosen.figures.findings
        if finished_as is not None:
            findings = placement_findings(read_board(finished_as), self.ready.start.terms.roles)
        self.data = chosen_data(self.data, result, chosen, self.ready, findings=findings)

    def _as_placed(self, result: SearchResult) -> _Placed:
        """The first candidate, its old routing gone and nothing in its place."""
        first = result.candidates[0]
        self._choose(result, first)
        self.skipped += [
            Skipped(what="silk overlaps", reason="no DRC runs with --place-only (MCP request.place_only)"),
            Skipped(
                what="pours",
                reason="they are filled for the old places of the parts: route all fills them anew, and so does "
                "drc --refill-zones --save-board",
            ),
        ]
        return self._without_routing(first)

    def _without_routing(self, chosen: Candidate) -> _Placed:
        bare = self.ready.placed(chosen)
        return _Placed(bare.text, bare.taken)

    def _finished(self, result: SearchResult, start: StartBoard) -> _Placed | None:
        """The first candidate that is worth it and comes to its end whole."""
        tried: list[FinishedData] = []
        worth_it = [one for one in result.candidates if worth_writing(result.start, one.figures) is not None]
        for candidate in worth_it[: self.request.finish_at_most]:
            figure = candidate.figures.alignment.total
            logger.info("finishing the placement of seed %d, figure %d", candidate.seed, figure)
            placed = self._without_routing(candidate)
            done = self.steps.finish(self._typed(placed.text), start=start, roles=self.given, settings=self.settings)
            tried.append(FinishedData(seed=candidate.seed, figure=figure, report=done.report))
            self._tell(finished=list(tried), look_before=done.report.look_before)
            if done.text is not None:
                self._choose(result, candidate, finished_as=done.text)
                self._tell_the_finished(done)
                return replace(placed, text=done.text)
            _log_the_end(tried[-1])
        self._choose(result, result.candidates[0])
        self._tell(not_written=why_none_finished(tried, len(worth_it)))
        return None

    def _typed(self, text: str) -> str:
        """The board ``text`` with the supply pins the netlist told the search of on its pads, as KiCad writes them.

        The router and what draws after it read the board alone, so this is how they know the supply nets of a part
        that says nothing itself. ``place-auto`` hands them on the same way.
        """
        pins = self.ready.start.terms.roles.supply_pins
        return with_pin_types(text, [pin for pin in pins if pin.source is PinTypeSource.NETLIST])

    def _tell_the_finished(self, done: FinishedBoard) -> None:
        report = done.report
        self._tell(look_after=report.look, new_silk_overlaps=list(report.new_silk_overlaps), edge_gap=report.edge_gap)
        if report.names is not None and self.data.after is not None:  # the names as they were placed, not as foreseen
            left = {"names_left": report.names.unchanged}
            self._tell(after=self.data.after.model_copy(update=left))
        self.skipped += report.skipped


def _cannot_move(ready: AlignBoard) -> str:
    """Why no row can be made, before anything runs; ``""`` when two parts or more can move."""
    movable = [
        reference
        for part, reference in zip(ready.problem.parts, ready.problem.references, strict=True)
        if part.role is not PartRole.STANDS
    ]
    if len(movable) >= _LEAST_MOVING:
        return ""
    locked = sum(reason is StandReason.LOCKED for reason in ready.standing.values())
    way = f"; {locked} of them are locked: unlock in KiCad what may move" if locked else ""
    only = f"only {movable[0]} can move" if movable else "no part can move"
    return f"{only}, and a row takes two: data.standing says why each of the others stays{way}"


def _log_the_end(one: FinishedData) -> None:
    if (failed := one.report.failed) is not None:
        logger.warning("seed %d ended at %s: %s", one.seed, failed.step.value, failed.reason)
