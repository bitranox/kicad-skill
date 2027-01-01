"""Draw a board's tracks anew, look at the filled board, and ask for what it lacks: the loop of ``board redraw-tracks``.

One round is one drawing: the engine draws every net at the width there is a way for, the supply tracks grow where
there is room, the bends become round, a straight is cut where a branch on it would read as loose
(:mod:`~kicad_skill.domain.pcb.track_joints`), the ground vias are laid as the board had them, and KiCad fills and
checks the result. What is wrong at the grounds then, a pad the pours do not join or one with too few relief spokes, is
asked for in the next drawing (:mod:`~kicad_skill.domain.pcb.redraw_asks`), and once more with narrower ground ways
when the wide ones a caller asked for do not fit. When the nets do not fit beside each other
in the first drawing, the supply nets are drawn once more at their class's width.

**A run makes at most** :data:`MOST_DRAWINGS` **drawings**, counted in :class:`Pencil` alone, and no clock ends it. The
best board of them is kept (:meth:`Candidate.rank`), not the last: a ground way moves other tracks, and may cost more
than it gives. No file of the board is written here.
"""

from __future__ import annotations

import tempfile
from dataclasses import dataclass, field, replace
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, Final

from kicad_skill.adapters.kicad_cli.checks import refill_and_check
from kicad_skill.adapters.krt.calm_draw import Drawing, calm_draw, widest_ways
from kicad_skill.adapters.operations.block_guard import blocks_not_whole
from kicad_skill.adapters.operations.board_errors import CheckedBoard
from kicad_skill.adapters.operations.ground_vias import GroundViasState, PlacedVias, ground_state, lay_again, worse
from kicad_skill.adapters.operations.routing import stage_board, stage_to_compare
from kicad_skill.domain.pcb.block_judge import starved_places
from kicad_skill.domain.pcb.copper_lock import copper_items
from kicad_skill.domain.pcb.found_lattice import FoundLattice, found_lattice
from kicad_skill.domain.pcb.geometry import ViaView, read_board
from kicad_skill.domain.pcb.net_islands import joined_pads, unpoured_places
from kicad_skill.domain.pcb.redraw_asks import DrawingAsks, pour_room, relief_room
from kicad_skill.domain.pcb.redraw_necks import PourLimit, Widened, widen_within_pours
from kicad_skill.domain.pcb.redraw_problem import (
    RedrawProblem,
    RedrawRequest,
    RedrawRules,
    drawn_copper,
    redraw_problem,
    with_copper,
)
from kicad_skill.domain.pcb.redraw_refusal import unfinished
from kicad_skill.domain.pcb.redraw_widths import SupplyWidth, drawn_widths
from kicad_skill.domain.pcb.round_bends import RoundedBends, round_bends
from kicad_skill.domain.pcb.track_joints import cut_at_joints
from kicad_skill.domain.pcb.widen_tracks import DEFAULT_KEEP, PourState, pour_state

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from kicad_skill.adapters.krt.provision import KrtInstallation
    from kicad_skill.domain.check.report import DrcReport
    from kicad_skill.domain.pcb.net_islands import BoardPad
    from kicad_skill.domain.pcb.redraw_keep import KeptCopper
    from kicad_skill.domain.pcb.redraw_problem import NetCopper

__all__ = ["MOST_DRAWINGS", "Candidate", "FilledBoard", "MadeBoard", "Pencil", "RedrawPlan", "redraw"]

#: How often the board is drawn again for what the grounds lack.
_GROUND_DRAWINGS: Final = 3
#: The first drawing, one with narrow supply tracks, and those for the grounds.
MOST_DRAWINGS: Final = 2 + _GROUND_DRAWINGS
#: The largest radius of one arc over two corners, in track widths: the engine keeps its corners apart, so a wider one
#: would only cut into the room beside it.
_WIDEST_ARC: Final = 3.2


@dataclass
class Pencil:
    """The engine, and how many drawings it made: the one place they are counted."""

    installation: KrtInstallation
    drawings: int = 0

    def draw(self, problem: RedrawProblem) -> Drawing:
        """The engine's drawing of ``problem``.

        Raises:
            ToolError: the engine died, ran past its time or gave no usable answer.
            RuntimeError: no drawing is left.
        """
        if self.drawings >= MOST_DRAWINGS:
            raise RuntimeError(f"a run makes at most {MOST_DRAWINGS} drawings")
        self.drawings += 1
        return calm_draw(self.installation, problem.engine_input)

    def widths(self, problem: RedrawProblem) -> dict[str, float]:
        """The width each net of ``problem`` can be drawn at, none wider than asked for there."""
        return drawn_widths(problem, widest_ways(self.installation, problem.engine_input))


@dataclass(frozen=True)
class FilledBoard:
    """A board KiCad filled and checked.

    Attributes:
        text: it, as KiCad saved it.
        report: its DRC.
        state: how good it is.
    """

    text: str
    report: DrcReport
    state: GroundViasState

    @property
    def checked(self) -> CheckedBoard:
        """It with its DRC, to compare errors by."""
        return CheckedBoard(self.text, self.report)

    @cached_property
    def starved(self) -> frozenset[BoardPad]:
        """The pads with too few relief spokes."""
        return frozenset(starved_places(self.report, read_board(self.text)))

    def unpoured(self, grounds: Sequence[str]) -> frozenset[BoardPad]:
        """The pads of ``grounds`` that no pour of theirs reaches."""
        return frozenset(pad for net in grounds for pad in unpoured_places(self.text, net))

    def pours(self, grounds: Sequence[str]) -> dict[str, PourState]:
        """The filled copper of each of ``grounds``."""
        return {net: pour_state(self.text, net) for net in grounds}


@dataclass(frozen=True)
class RedrawPlan:
    """What stays the same for every drawing of a run.

    Attributes:
        pcb: the board's file; its project and rules files are copied beside every staged board.
        text: the board as it was read.
        project: its ``.kicad_pro`` text.
        rules: what the engine is asked for.
        nets: the nets asked for; every net when none is named.
        wanted: the width each supply net and each net with a width of the caller's should have.
        grounds: every ground of the board with a pour.
        kept: what stays of the board's copper.
        wide_grounds: the width a way between the pads of some grounds should have, instead of their classes'.
    """

    pcb: Path
    text: str
    project: str | None
    rules: RedrawRules
    nets: tuple[str, ...]
    wanted: Mapping[str, SupplyWidth]
    grounds: tuple[str, ...]
    kept: KeptCopper
    wide_grounds: Mapping[str, float] = field(default_factory=dict[str, float])

    def problem(self, widths: Mapping[str, float], asks: DrawingAsks) -> RedrawProblem:
        """The board as a drawing problem, some nets at ``widths``.

        Raises:
            RedrawError, BoardFileError, BoardGeometryError: as :func:`redraw_problem` does.
        """
        request = RedrawRequest(nets=self.nets, widths=widths, links=asks.links, room=asks.room)
        return redraw_problem(self.text, self.project, self.rules, request)

    @property
    def widths(self) -> dict[str, float]:
        """The width each net of ``wanted`` should have, mm."""
        return {net: width.wanted for net, width in self.wanted.items()}

    @cached_property
    def lattice(self) -> FoundLattice:
        """The lattice the loose ground vias of the board stand in."""
        views = (one.view for one in self.kept.taken)
        return found_lattice([one for one in views if isinstance(one, ViaView) and one.net in self.kept.relaid])

    @cached_property
    def before(self) -> FilledBoard:
        """The board as it was read, filled and checked the same way as every new one."""
        return self.filled(self.text)

    def filled(self, text: str) -> FilledBoard:
        """The board ``text`` filled and checked by KiCad beside the board's own project and rules."""
        with tempfile.TemporaryDirectory(prefix="kicad_skill_redraw_") as tmp:
            staged = stage_to_compare(self.pcb, Path(tmp), text)
            report = refill_and_check(staged)
            filled = staged.read_text(encoding="utf-8")
        return self.judged(filled, report)

    def judged(self, filled: str, report: DrcReport) -> FilledBoard:
        """The board ``filled``, whose DRC is ``report``, with how good it is."""
        return FilledBoard(filled, report, ground_state(self.pcb, filled, report, self.grounds))


@dataclass(frozen=True)
class MadeBoard:
    """A drawing made into a board.

    Attributes:
        board: it, filled and checked.
        widened: the copper of each net, and what stayed narrow of it.
        rounded: its bends.
        placed: the ground vias laid.
        fault: why it may not replace the board; ``""`` when it may.
    """

    board: FilledBoard
    widened: Widened
    rounded: RoundedBends
    placed: tuple[PlacedVias, ...]
    fault: str


@dataclass(frozen=True)
class Candidate:
    """One drawing, and the board it was made into.

    Attributes:
        number: which drawing of the run it was, from 1.
        problem: what the engine was asked, each net at the width there is a way for.
        asked: the width each of its nets should have had in this drawing, mm.
        asks: the ground ways and the room it was asked for beside the nets.
        missing: the nets it has no way for; a ground asked for a way is none of them.
        touching: the pairs of nets whose tracks still touch.
        made: the board, only of a drawing with every way and no touch.
    """

    number: int
    problem: RedrawProblem
    asked: Mapping[str, float]
    asks: DrawingAsks
    missing: tuple[str, ...] = ()
    touching: tuple[tuple[str, str], ...] = ()
    made: MadeBoard | None = None

    @property
    def not_written(self) -> str:
        """Why it may not replace the board; ``""`` when it may."""
        return self.made.fault if self.made else unfinished(self.problem, self.missing, self.touching)

    def rank(self) -> tuple[int | bool, ...]:
        """The better, the smaller: whole drawings first, then those that may be written, then by what is wrong.

        Of two alike the earlier one is better: it has fewer ground ways.
        """
        faults = len(self.missing) + len(self.touching)
        if self.made is None:
            return (faults, True, 0, 0, 0, 0, 0, self.number)
        state = self.made.board.state
        return (
            0,
            bool(self.made.fault),
            state.drc.errors,
            state.drc.unconnected,
            state.hole_to_hole,
            sum(state.pour_splits.values()),
            len(state.starved),
            self.number,
        )


def redraw(plan: RedrawPlan, pencil: Pencil) -> Candidate:
    """The best board of a run: drawn, and drawn again for what the grounds lack, at most three times.

    Raises:
        ToolError: the engine died, ran past its time or gave no usable answer.
        RedrawError: the engine's answer lies too near to something: a fault of the engine, not of the board.
        KicadCliError, ReportError: a refill or a DRC could not run or be read.
    """
    widths = plan.widths
    narrow = {net: width.narrow for net, width in plan.wanted.items()}
    found = [_drawn(plan, pencil, widths, DrawingAsks())]
    if found[0].made is None and _is_narrower(found[0].problem, narrow):
        found.append(_drawn(plan, pencil, narrow, DrawingAsks()))
        if found[1].rank() < found[0].rank():
            widths = narrow
    last, wide = min(found, key=Candidate.rank), plan.wide_grounds
    for _ in range(_GROUND_DRAWINGS):
        if last.made is not None:
            asks = _asked_next(plan, last, last.made.board)
            if asks == last.asks:
                break
        elif wide.keys() & last.asks.links.keys():
            # the wide ways may be what gets into the way of the others
            asks, wide = last.asks, dict[str, float]()
        else:
            break
        last = _drawn(plan, pencil, {**widths, **_ways_wide(wide, asks)}, asks)
        found.append(last)
    return min(found, key=Candidate.rank)


def _ways_wide(wide: Mapping[str, float], asks: DrawingAsks) -> dict[str, float]:
    """The width of ``wide`` for each ground asked for a way; the others are not drawn at all."""
    return {net: width for net, width in wide.items() if net in asks.links}


def _is_narrower(problem: RedrawProblem, narrow: Mapping[str, float]) -> bool:
    """A net of ``problem`` would be drawn narrower with ``narrow``; else the drawing would come out the same."""
    return any(narrow.get(net.name, net.width) < net.width for net in problem.nets)


def _asked_next(plan: RedrawPlan, last: Candidate, board: FilledBoard) -> DrawingAsks:
    """What the next drawing is asked for after ``board``, made of ``last``: only grounds the caller had drawn get ways.

    A pad no pour reaches gets room, and no way for its own sake, of a ground poured on one side; where both sides
    pour, a way and its vias do.
    """
    starved = board.starved - plan.before.starved
    walled = board.unpoured(plan.kept.one_sided) - plan.before.unpoured(plan.kept.one_sided)
    view, gaps = read_board(board.text), last.problem.gaps
    room = relief_room(board.text, view, sorted(starved, key=_pad_order))
    room |= pour_room(board.text, view, sorted(walled, key=_pad_order), clearance=lambda net: gaps.of(net).clearance)
    joined = joined_pads(board.text, (*plan.kept.relaid, *plan.kept.one_sided))
    return last.asks.after(joined, room, only_room=walled)


def _pad_order(pad: BoardPad) -> tuple[str, str, float, float]:
    return (pad.reference, pad.number, pad.at.x, pad.at.y)


def _drawn(plan: RedrawPlan, pencil: Pencil, widths: Mapping[str, float], asks: DrawingAsks) -> Candidate:
    """One drawing at ``widths``, or less where no way is that wide, made into a board when it is whole."""
    wide = plan.problem(widths, asks)
    asked = {net.name: net.width for net in wide.nets}
    problem = plan.problem(pencil.widths(wide), asks)
    drawing = pencil.draw(problem)
    names = [net.name for net in problem.nets]
    missing = tuple(
        name for name, way in zip(names, drawing.ways, strict=True) if not way.found and name not in asks.links
    )
    touching = tuple((names[one], names[other]) for one, other in drawing.touching)
    candidate = Candidate(pencil.drawings, problem, asked, asks, missing, touching)
    if missing or touching:
        return candidate
    return replace(candidate, made=_made(plan, candidate, drawn_copper(problem, drawing.ways)))


def _made(plan: RedrawPlan, candidate: Candidate, copper: Sequence[NetCopper]) -> MadeBoard:
    """The board with ``copper``, the answer to the problem of ``candidate``: widened, rounded, filled and judged."""
    problem = candidate.problem
    kept = problem.kept.text

    def pours(tried: Sequence[NetCopper]) -> dict[str, PourState]:
        with tempfile.TemporaryDirectory(prefix="kicad_skill_redraw_") as tmp:
            staged = stage_board(plan.pcb, Path(tmp), with_copper(kept, problem, tried))
            refill_and_check(staged)
            filled = staged.read_text(encoding="utf-8")
        return {net: pour_state(filled, net) for net in plan.grounds}

    limit = PourLimit(plan.before.pours(plan.grounds), DEFAULT_KEEP)
    widened = widen_within_pours(problem, copper, {**candidate.asked, **plan.widths}, limit=limit, pours=pours)
    text = with_copper(kept, problem, [one.copper for one in widened.nets])
    new = {item.uuid for item in copper_items(text)} - {item.uuid for item in copper_items(kept)}
    rounded = round_bends(text, gaps=problem.gaps, widest=_WIDEST_ARC, only=new)
    drawn = cut_at_joints(rounded.text, standing=kept)
    placed: tuple[PlacedVias, ...] = ()
    if problem.kept.relaid:
        laid = lay_again(plan.pcb, drawn, problem.kept.relaid, plan.lattice)
        board, placed = plan.judged(laid.text, laid.report), laid.placed
    else:
        board = plan.filled(drawn)
    fault = worse(plan.before.state, board.state, new="the new tracks") or blocks_not_whole(plan.text, board.text)
    return MadeBoard(board, widened, rounded, placed, fault)
