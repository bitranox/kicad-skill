"""A board whose parts were tidied, routed, drawn and checked to the end: one candidate of ``board align-parts``.

The steps are the ones a user would run by hand, in this order, on a copy in a temporary folder with the board's
project and rules beside it. The user's board and its folder are only read.

1. **Silk print**: the names are placed on a second copy and the DRC asked once, for the print that no later step
   moves. It depends on the placement alone, so a candidate that must fail for it costs seconds and no routing.
2. **Route** every net in order, a partial result kept. What the DRC says of it decides nothing: the redraw takes the
   tracks away again, and a board routed with an error can come out of it whole.
3. **Redraw** the tracks, no net narrower than its tracks stood on the start where that width has a way. The last
   check names each net that is narrower all the same, with both widths.
4. **Ground vias**: the edge row, the lattice and the screw rings, for the grounds poured on both outer layers. A screw
   ring or an edge row the start had must be there again. A gap the row got is told and ends nothing.
5. **Names**: the reference labels beside their parts. One that finds no spot is told and ends nothing.
6. **Check**: the zones filled once more, no open link, and no DRC error the start had not.
7. **Pour check**: no ground's pour in more pieces without its tracks than at the start.

What the start had is measured once, by :func:`measured_start`, the same way as the board made, and handed to
:func:`finished` for each candidate.

**An error the start had.** One of the parts, the print or the outline is the user's and ends nothing as long as it is
the same one: of the same type and between the same items, as
:mod:`~kicad_skill.adapters.operations.board_errors` tells them on two boards. Tracks, vias, poured zones and the screw
rings are laid anew, so an error with one of them is the new board's own, whatever the start had, and ends the
candidate. So does one KiCad names no item for, or an item not on the board.

An error that is there more often than at the start counts as another one. Only what the project rates as an error is
one, here as in the DRC.

**The print that stands.** The first step asks for the errors of the silkscreen whose items both stay where the
placement put them: the texts, drawings and pads of the parts and the drawings of the board. A reference label is left
out: the names are placed again after the vias and may end elsewhere, so an error of one is for the last check. Both
ask :func:`~kicad_skill.adapters.operations.board_errors.new_errors`, so what the first ends, the last would have ended.

**What ends a candidate, and what ends the run.** A "no" of a step, or an exception in it, ends the candidate: the next
placement may do better. What would end every candidate alike is raised: a missing tool, a router that cannot be built,
a stop, a full disk. KiCad and the router tell a full disk or a program that cannot start in the same words as a board
they stumble over, so after a failed run :attr:`FinishSteps.works` tries the machine itself, and raises what it finds.
"""

from __future__ import annotations

import logging
import math
import shutil
import tempfile
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from pydantic import BaseModel

from kicad_skill.adapters.kicad_cli.checks import refill_and_check
from kicad_skill.adapters.kicad_cli.runner import ToolMissingError, ToolStoppedError, run_kicad_cli
from kicad_skill.adapters.kicad_files.text_files import project_text, read_text
from kicad_skill.adapters.krt.provision import KrtBuildError, provision
from kicad_skill.adapters.operations.board_errors import (
    SILK_OVERLAP,
    BoardError,
    BoardItem,
    ErrorKey,
    board_errors,
    first_few,
    named_errors,
    new_errors,
)
from kicad_skill.adapters.operations.ground_vias import (
    GroundViasData,
    GroundViasInput,
    RingData,
    place_ground_vias,
)
from kicad_skill.adapters.operations.place_auto import LabelData, label_run
from kicad_skill.adapters.operations.pour_check import PourCheckData, check_pours, ground_pour_nets
from kicad_skill.adapters.operations.redraw_tracks import KnownOfBoard, RedrawData, redraw_board_tracks
from kicad_skill.adapters.operations.results import Answer, Outcome, RefusedData, Skipped
from kicad_skill.adapters.operations.route_order import route_board_ordered
from kicad_skill.adapters.operations.routed_moves import narrower_nets
from kicad_skill.adapters.operations.routing import drc_summary, run_failure, stage_to_compare
from kicad_skill.adapters.operations.routing_results import RouteData
from kicad_skill.adapters.silk_rules import board_silk_limits
from kicad_skill.domain.ground_names import GROUND_NAMES, is_ground_net
from kicad_skill.domain.pcb.board_groups import shown_name
from kicad_skill.domain.pcb.edge_gaps import EdgeGap, grown_gap
from kicad_skill.domain.pcb.found_lattice import is_thinned
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.ground_lattice import LatticeRules
from kicad_skill.domain.pcb.keep_clear import on_layer, own_copper
from kicad_skill.domain.pcb.net_clearances import net_clearances
from kicad_skill.domain.pcb.polygon import Point, arc_direction, point_segment_distance
from kicad_skill.domain.pcb.redraw_figures import track_figures
from kicad_skill.domain.pcb.roles import GivenRoles
from kicad_skill.domain.pcb.screw_rings import RingRules, mask_circles, screw_holes
from kicad_skill.domain.pcb.track_paths import PAIR, node_of
from kicad_skill.domain.pcb.zones import COPPER_LAYERS
from kicad_skill.domain.routing.kept_widths import stood_widths
from kicad_skill.domain.routing.krt import KrtSourceError
from kicad_skill.domain.routing.order import OrderRequest

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence

    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.adapters.operations.ground_vias import RingLeftOut
    from kicad_skill.adapters.operations.place_auto import LabelledBoard
    from kicad_skill.domain.check.report import DrcReport
    from kicad_skill.domain.pcb.geometry import BoardGeometry, TrackView, ZoneView
    from kicad_skill.domain.pcb.silk import SilkLimits
    from kicad_skill.domain.pcb.track_paths import Node
    from kicad_skill.domain.routing.kept_widths import StoodWidths

__all__ = [
    "BoardState",
    "FinishFailure",
    "FinishReport",
    "FinishStep",
    "FinishSteps",
    "FinishedBoard",
    "ScrewRing",
    "SilkOverlap",
    "StartBoard",
    "StepDone",
    "TrackLook",
    "cannot_finish",
    "finished",
    "machine_works",
    "measured_start",
]

#: A start has an edge row when ground vias stand along at least this share of its outline, and a board made has lost
#: it with less than this share of what the start had. The two differ: a part moved to the edge takes a few vias away.
_ROW_FROM = 0.5
_ROW_KEPT = 0.5
#: The outline is looked at every so many mm.
_ROW_LOOK = 1.0
_LEAST_TURN = 0.5  # degrees: what the rounding of a file makes of a straight run
_SAME = 0.01  # mm: a ring's circle and its hole have one centre, but for the rounding of a file
_RING_MASK = "F.Mask"  # a ring opens both sides alike
_PRINT_FOLDER = "print"  # beside the candidate, in its own folder
_PREFIX = "kicad_skill_finish_"

logger = logging.getLogger(__name__)

#: What stands in the way of every candidate: no other placement mends it. ``KrtSourceError`` is a ``ValueError``.
_ENDS_THE_RUN = (ToolStoppedError, ToolMissingError, KrtBuildError, KrtSourceError, OSError, MemoryError)


class FinishStep(str, Enum):
    """A step of finishing a candidate, as the user reads it."""

    PRINT = "silk print"
    ROUTE = "route all"
    REDRAW = "redraw tracks"
    VIAS = "ground vias"
    NAMES = "place labels"
    CHECK = "drc"
    POURS = "pour check"


class StepDone(BaseModel, frozen=True):
    """One step that ran: its own answer, and how long it took. ``answer`` is ``None`` when it was left out."""

    step: FinishStep
    answer: Answer | None
    seconds: float


class FinishFailure(BaseModel, frozen=True):
    """The step a candidate ended at, and why."""

    step: FinishStep
    reason: str


class TrackLook(BaseModel, frozen=True):
    """How the signal and supply tracks of a board look; the start and the board made are measured the same way.

    Attributes:
        signal_vias: the vias of the nets no zone pours.
        length: how long the tracks of those nets are, mm.
        length_back: how much of it is on the back, mm.
        angular: the bends without an arc.
        slanted_branches: how many branches are not at 90 degrees.
        narrow_gaps: how many gaps are under 0.5 mm.
    """

    signal_vias: int
    length: float
    length_back: float
    angular: int
    slanted_branches: int
    narrow_gaps: int


class ScrewRing(NamedTuple):
    """A ring of ground vias round a screw hole: a round opening in the solder mask with ground vias in it.

    Attributes:
        part: the reference of the hole's part.
        part_id: its UUID; two parts can have one reference.
        number: the number of the hole's pad, ``""`` for a bare hole.
        vias: how many ground vias stand in it.
        named: the hole gets a ring only when its part is named, as a plated one.
        net: the net of those vias: the ground of the ring.
    """

    part: str
    part_id: str
    number: str
    vias: int
    named: bool = False
    net: str = ""


class SilkOverlap(BaseModel, frozen=True):
    """Two things of the silkscreen that lie on each other, by name."""

    first: str
    second: str


@dataclass(frozen=True)
class BoardState:
    """What a board is judged by, its zones filled.

    Attributes:
        open_links: unconnected items.
        errors: the DRC errors of its parts, print and outline (see the module text), by their type and their items,
            and how often each is there.
        splits: for each ground, how many extra pieces its pour is in without its tracks.
        rings: the screw rings.
        edge_row: the share of the outline along which ground vias stand.
        silk_overlaps: the silk overlaps, by what tells one from another on two boards of the same parts.
        look: how its tracks look; ``None`` when no signal is routed.
        edge_vias: the ground vias of the edge row; empty when the board has no row to lose.
    """

    open_links: int
    errors: Mapping[ErrorKey, int]
    splits: dict[str, int]
    rings: tuple[ScrewRing, ...]
    edge_row: float
    silk_overlaps: Mapping[tuple[str, str], SilkOverlap]
    look: TrackLook | None
    edge_vias: tuple[Point, ...]


@dataclass(frozen=True)
class StartBoard:
    """The board the parts were moved on, as every candidate is judged against it.

    Attributes:
        pcb: the board as it was read, in a file. Its project and rules are read and, after a run that failed, the
            file itself is copied (:attr:`FinishSteps.works`); nothing in its folder is written.
        hot: its heat parts (:func:`~kicad_skill.domain.pcb.laid_cooling.heat_parts`).
        state: what it is judged by.
        geometry: it, its routing on it.
        stood: how wide the tracks of its nets are; no net comes out narrower where that width has a way.
    """

    pcb: Path
    hot: frozenset[str]
    state: BoardState
    geometry: BoardGeometry
    stood: StoodWidths


class FinishReport(BaseModel, frozen=True):
    """How finishing one candidate went.

    Attributes:
        steps: the steps that ran, in order.
        failed: where it ended and why; ``None`` for a board that is whole.
        skipped: what was left out, and why.
        look_before: how the tracks of the start look; ``None`` when it was not routed.
        look: how those of the board made look; ``None`` when it was not finished.
        short_rings: the screw rings with fewer vias than a full one. They end nothing.
        names: the label run; ``None`` when it was not reached.
        new_silk_overlaps: the silk overlaps the start has not. They end nothing.
        edge_gap: the gap in the row of ground vias along the edge that grew the most, if clearly. It ends nothing.
    """

    steps: tuple[StepDone, ...]
    failed: FinishFailure | None
    skipped: tuple[Skipped, ...]
    look_before: TrackLook | None
    look: TrackLook | None
    short_rings: tuple[RingData, ...]
    names: LabelData | None
    new_silk_overlaps: tuple[SilkOverlap, ...]
    edge_gap: EdgeGap | None


@dataclass(frozen=True)
class FinishedBoard:
    """A candidate brought to the end, or as far as it came.

    Attributes:
        text: the board, its zones filled; ``None`` when it failed, so that nobody writes it.
        report: how it went.
    """

    text: str | None
    report: FinishReport


def _route(board: Path, order: OrderRequest, settings: KrtSettings) -> Outcome:
    return route_board_ordered(board, order=order, settings=settings, force=True, keep_partial=True)


def _redraw(board: Path, known: KnownOfBoard, settings: KrtSettings) -> Outcome:
    return redraw_board_tracks(board, settings=settings, force=True, known=known)


def _vias(board: Path, request: GroundViasInput) -> Outcome:
    return place_ground_vias(board, request, force=True)


def _names(text: str, limits: SilkLimits) -> LabelledBoard:
    return label_run(text, limits=limits)


def machine_works(board: Path, settings: KrtSettings) -> None:
    """Try what every candidate needs: kicad-cli starts, the router is there, and the disk takes a copy of ``board``.

    Raises:
        KicadCliError: kicad-cli is missing or cannot start.
        KrtSourceError, ToolMissingError, KrtBuildError: the router cannot be built.
        OSError: the temporary folder cannot be written.
    """
    run_kicad_cli(["version"]).checked()
    provision(settings)
    with tempfile.TemporaryDirectory(prefix=_PREFIX, ignore_cleanup_errors=True) as tmp:
        shutil.copyfile(board, Path(tmp) / board.name)


@dataclass(frozen=True)
class FinishSteps:
    """The commands a candidate goes through, each on the board file it is given.

    Attributes:
        route: route every net in order, and keep a partial result.
        redraw: draw the tracks anew.
        vias: lay the ground vias.
        names: place the reference labels of a board's text.
        check: fill the zones, save the board and run the DRC.
        pours: check each ground's pour without its tracks.
        works: raise what stands in the way of every candidate on this machine, if anything does.
    """

    route: Callable[[Path, OrderRequest, KrtSettings], Outcome] = _route
    redraw: Callable[[Path, KnownOfBoard, KrtSettings], Outcome] = _redraw
    vias: Callable[[Path, GroundViasInput], Outcome] = _vias
    names: Callable[[str, SilkLimits], LabelledBoard] = _names
    check: Callable[[Path], DrcReport] = refill_and_check
    pours: Callable[[Path], Outcome] = check_pours
    works: Callable[[Path, KrtSettings], None] = machine_works


def measured_start(text: str, *, pcb: Path, hot: Iterable[str], steps: FinishSteps | None = None) -> StartBoard:
    """What every candidate is judged against: the user's board ``text``, measured on a copy.

    Call it once, before the first candidate. An error of it is no candidate's, so it is raised as it comes.

    Args:
        text: the board as the caller read it, its routing still on it.
        pcb: a file that holds it, with the project and the rules beside it.
        hot: its heat parts.
        steps: the commands to check with; the real ones when left out.

    Raises:
        BoardFileError, BoardGeometryError: the text is not a whole board.
        KicadCliError, ReportError: the DRC could not run or be read.
    """
    run = steps or FinishSteps()
    with tempfile.TemporaryDirectory(prefix=_PREFIX, ignore_cleanup_errors=True) as tmp:
        staged = stage_to_compare(pcb, Path(tmp), text)
        report = run.check(staged)
        filled = read_text(staged)
        splits = _splits(run.pours(staged))
    board = read_board(filled)
    drc, edge_row = drc_summary(report), _edge_row(board)
    state = BoardState(
        open_links=drc.unconnected,
        errors=Counter(one.key for one in board_errors(filled, report) if one.is_given),
        splits=splits,
        rings=_screw_rings(filled, board),
        edge_row=edge_row,
        silk_overlaps=_silk_overlaps(filled, report),
        look=_track_look(board),
        edge_vias=_row_vias(board) if edge_row >= _ROW_FROM else (),
    )
    return StartBoard(pcb, frozenset(hot), state, board, stood_widths(board, net_clearances(project_text(pcb))))


def cannot_finish(start: StartBoard) -> str:
    """Why no placement of ``start`` can be finished without losing something it has; ``""`` when nothing says so.

    Ask before the search: a screw ring on a net whose name says no ground (:func:`is_ground_net`) goes with the old
    routing, and the vias step lays rings on known grounds alone.
    """
    lost = [ring for ring in start.state.rings if not is_ground_net(ring.net)]
    if not lost:
        return ""
    ring = lost[0]
    more = f" and {len(lost) - 1} more" if len(lost) > 1 else ""
    return (
        f"the screw ring of {shown_name(ring.part) or 'a part without a name'}{more} lies on {shown_name(ring.net)}, "
        f"which is not known as a ground by its name ({GROUND_NAMES}), so it cannot be laid again after the routing; "
        "--place-only (MCP request.place_only) routes nothing, and board ground-vias --net lays the ring on that net"
    )


def finished(
    text: str,
    *,
    start: StartBoard,
    roles: GivenRoles | None,
    settings: KrtSettings,
    steps: FinishSteps | None = None,
) -> FinishedBoard:
    """Route, draw and check the board ``text``, a placement of the parts of ``start``, to the end.

    Args:
        text: the board without its old routing (:func:`~kicad_skill.domain.pcb.unrouted.without_routing`), its parts
            moved.
        start: the board it came from.
        roles: the roles the caller knows; the heat parts of ``start`` join them.
        settings: the router build to use.
        steps: the commands to finish with; the real ones when left out.

    Raises:
        ToolMissingError, KrtBuildError, KrtSourceError, KicadCliError, ToolError, OSError: something every other
            candidate would meet as well.
    """
    with tempfile.TemporaryDirectory(prefix=_PREFIX, ignore_cleanup_errors=True) as tmp:
        staged = stage_to_compare(start.pcb, Path(tmp), text)
        return _Candidate(staged, start, _with_hot(roles, start.hot), settings, steps or FinishSteps()).finish()


# --- what a board is judged by


def _splits(outcome: Outcome) -> dict[str, int]:
    data = outcome.data
    return {one.net: one.splits for one in data.nets} if isinstance(data, PourCheckData) else {}


def _ground_vias(board: BoardGeometry) -> list[Point]:
    grounds = set(ground_pour_nets(board))
    return [via.position for via in board.vias if via.net in grounds]


def _ring_net(board: BoardGeometry, hole: Point, radius: float) -> tuple[str, int]:
    """The net of the ring of vias within ``radius`` of ``hole`` and how many it has: a ground before any other net."""
    near = Counter(via.net for via in board.vias if via.net and _apart(via.position, hole) < radius)
    grounds = Counter({net: count for net, count in near.items() if is_ground_net(net)})
    return max((grounds or near).items(), key=lambda one: (one[1], one[0]), default=("", 0))


def _screw_rings(text: str, board: BoardGeometry) -> tuple[ScrewRing, ...]:
    """The rings of the board. Its KiCad group proves none: ``without_routing`` leaves the circle and takes the vias."""
    circles = [one for one in mask_circles(text) if one.layer == _RING_MASK]
    holes = screw_holes(board, RingRules())
    found: list[ScrewRing] = []
    for hole in (*holes.taken, *holes.others):
        radius = max((one.radius for one in circles if _apart(one.centre, hole.centre) < _SAME), default=0.0)
        net, count = _ring_net(board, hole.centre, radius)
        if count:
            named = hole in holes.others
            found.append(ScrewRing(hole.reference, hole.part, hole.number, count, named=named, net=net))
    return tuple(found)


def _apart(a: Point, b: Point) -> float:
    return math.dist((a.x, a.y), (b.x, b.y))


def _edge_row(board: BoardGeometry) -> float:
    """The share of the outline along which ground vias stand as the vias step lays them.

    A via covers what lies within one step of it, so a via that found no place makes no hole in the row.
    """
    if board.outline is None:
        return 0.0
    row, edges, step = _row_vias(board), list(board.outline.edges()), LatticeRules().step
    covered = sum(
        piece for a, b in edges for spot, piece in _along(a, b) if any(_apart(spot, at) <= step for at in row)
    )
    return covered / sum(_apart(a, b) for a, b in edges)


def _row_vias(board: BoardGeometry) -> tuple[Point, ...]:
    """The ground vias no further from the outline than the rules lay and slide one."""
    if board.outline is None:
        return ()
    rules, edges = LatticeRules(), list(board.outline.edges())
    near = rules.edge + rules.slide + _SAME
    return tuple(at for at in _ground_vias(board) if min(point_segment_distance(at, a, b) for a, b in edges) <= near)


def _edge_gap(before: Sequence[Point], board: BoardGeometry) -> EdgeGap | None:
    """The gap in the edge row of ``board`` that grew the most against the row ``before``, if clearly.

    One via that found no place, the two beside it slid away from it, makes a gap one step and two slides longer. That
    is how the row is laid, so only more than that is told.
    """
    rules = LatticeRules()
    beyond = rules.step + 2 * rules.slide + _SAME
    return None if board.outline is None else grown_gap(board.outline, before, _row_vias(board), beyond=beyond)


def _along(a: Point, b: Point) -> Iterator[tuple[Point, float]]:
    """Points along an edge and the length each stands for: a drawn curve is many short edges."""
    long = _apart(a, b)
    count = max(1, math.ceil(long / _ROW_LOOK))
    for k in range(count):
        share = (k + 0.5) / count
        yield Point(a.x + (b.x - a.x) * share, a.y + (b.y - a.y) * share), long / count


def _runs(track: TrackView, at: Point) -> float:
    """Which way ``track`` runs at its end ``at``, degrees, 0 to 180."""
    if track.mid is None:
        return math.degrees(math.atan2(track.end.y - track.start.y, track.end.x - track.start.x)) % 180
    return arc_direction(track.start, track.mid, track.end, at)


def _bends(board: BoardGeometry) -> int:
    """The bends without an arc of the nets no zone pours: where two track ends meet in no pad or via and turn.

    ``round_bends`` would leave out those between an arc and a straight track, which a finished board has.
    """
    poured = {zone.net for zone in board.zones if zone.is_pour}
    ends: dict[tuple[str, str, Node], list[float]] = defaultdict(list)
    for track in board.tracks:
        if track.net not in poured and node_of(track.start) != node_of(track.end):
            for at in (track.start, track.end):
                ends[track.net, track.layer, node_of(at)].append(_runs(track, at))
    copper = {(net, on): own_copper(board, net, on) for net, on, _ in ends}
    return sum(
        1
        for (net, on, node), ways in ends.items()
        if len(ways) == PAIR
        and _LEAST_TURN < abs(ways[0] - ways[1]) < 180 - _LEAST_TURN
        and not any(shape.covers(Point(*node)) for shape in copper[net, on])
    )


def _track_look(board: BoardGeometry) -> TrackLook | None:
    figures = track_figures(board)
    if not figures.length:
        return None
    return TrackLook(
        signal_vias=figures.vias,
        length=figures.length,
        length_back=figures.length_back,
        angular=_bends(board),
        slanted_branches=len(figures.slanted_branches),
        narrow_gaps=len(figures.gaps),
    )


def _silk_overlaps(text: str, report: DrcReport) -> dict[tuple[str, str], SilkOverlap]:
    """The silk overlaps of ``report``, told by their two items: KiCad gives the items of a new board new UUIDs."""
    none = BoardItem("", "")
    found: dict[tuple[str, str], SilkOverlap] = {}
    for one in named_errors(text, report.of_type(SILK_OVERLAP)):
        first, second = [*one.items, none, none][:2]
        # KiCad names the two in either order
        key = min(first.key, second.key), max(first.key, second.key)
        found[key] = SilkOverlap(first=first.name, second=second.name)
    return found


def _print_to_mend(new: Sequence[BoardError]) -> str:
    """What of the print broke a rule and what can be done; empty for none."""
    if not new:
        return ""
    kinds = sorted({one.kind for one in new})
    rated = f"{kinds[0]} as a warning" if len(kinds) == 1 else f"{' and '.join(kinds)} as warnings"
    return (
        f"the print breaks a rule of the project where the start did not: {first_few(new)}; "
        f"no later step moves it. Move the text or drawing, or rate {rated} in the project"
    )


# --- one candidate


class _Done(NamedTuple):
    """What a step came to: its answer, ``None`` when it was left out, and why the candidate ends, if it does."""

    answer: Answer | None
    ends: str = ""


def _with_hot(roles: GivenRoles | None, hot: frozenset[str]) -> GivenRoles | None:
    if not hot:
        return roles
    given = roles or GivenRoles()
    return given.model_copy(update={"heat_sources": given.heat_sources | hot})


def _why(error: Exception) -> str:
    """The message of an error that was foreseen; another one says little without its type, so that goes in front."""
    if type(error).__module__.partition(".")[0] == __name__.partition(".")[0] and str(error):
        return str(error)
    return f"{type(error).__name__}: {error}" if str(error) else type(error).__name__


def _more_splits(now: Mapping[str, int], before: Mapping[str, int]) -> str:
    """Each ground whose pour is in more pieces, as ``GND 2 splits instead of 1``; empty when none is."""
    return ", ".join(
        f"{name} {count} splits instead of {before.get(name, 0)}"
        for name, count in sorted(now.items())
        if count > before.get(name, 0)
    )


def _not_written(outcome: Outcome) -> str:
    """Why the step of ``outcome`` kept its result back."""
    data = outcome.data
    if isinstance(data, RefusedData):
        return data.write.reason
    said = data.not_written if isinstance(data, RedrawData | GroundViasData) else ""
    return said or f"{outcome.command} says no"


@dataclass
class _Candidate:
    """One candidate on its way through the steps; ``staged`` is its board, in a folder of its own."""

    staged: Path
    start: StartBoard
    roles: GivenRoles | None
    settings: KrtSettings
    run: FinishSteps
    skipped: list[Skipped] = field(default_factory=list[Skipped])
    short_rings: tuple[RingData, ...] = ()
    names: LabelData | None = None
    look: TrackLook | None = None
    new_silk_overlaps: tuple[SilkOverlap, ...] = ()
    edge_gap: EdgeGap | None = None

    def finish(self) -> FinishedBoard:
        done: list[StepDone] = []
        failed: FinishFailure | None = None
        for step, action in (
            (FinishStep.PRINT, self._check_print),
            (FinishStep.ROUTE, self._route),
            (FinishStep.REDRAW, self._redraw),
            (FinishStep.VIAS, self._lay_vias),
            (FinishStep.NAMES, self._place_names),
            (FinishStep.CHECK, self._check),
            (FinishStep.POURS, self._check_pours),
        ):
            began = time.perf_counter()
            came_to = self._tried(step, action)
            done.append(StepDone(step=step, answer=came_to.answer, seconds=round(time.perf_counter() - began, 2)))
            if came_to.ends:
                failed = FinishFailure(step=step, reason=came_to.ends)
                break
        return FinishedBoard(None if failed else read_text(self.staged), self._report(done, failed))

    def _report(self, done: Sequence[StepDone], failed: FinishFailure | None) -> FinishReport:
        return FinishReport(
            steps=tuple(done),
            failed=failed,
            skipped=tuple(self.skipped),
            look_before=self.start.state.look,
            look=self.look,
            short_rings=self.short_rings,
            names=self.names,
            new_silk_overlaps=self.new_silk_overlaps,
            edge_gap=self.edge_gap,
        )

    def _tried(self, step: FinishStep, action: Callable[[], _Done]) -> _Done:
        """What ``action`` came to; an exception in it is the candidate's end, unless every other would meet it too."""
        try:
            return action()
        except _ENDS_THE_RUN:
            raise
        except Exception as error:
            logger.warning("finishing a placement: %s failed", step.value, exc_info=True)
            self.run.works(self.start.pcb, self.settings)
            return _Done(None, _why(error))

    def _check_print(self) -> _Done:
        """Ask for the print alone, on a copy: the candidate itself goes on without these names and fillings."""
        folder = self.staged.parent / _PRINT_FOLDER
        folder.mkdir()
        copy = stage_to_compare(self.start.pcb, folder, read_text(self.staged))
        self._name_parts(copy)
        report = self.run.check(copy)
        new = new_errors(board_errors(read_text(copy), report), self.start.state.errors)
        ends = _print_to_mend([one for one in new if one.is_print])
        return _Done(Answer.NO if ends else Answer.YES, ends)

    def _name_parts(self, board: Path) -> LabelData | None:
        """Place the reference labels on the file ``board``."""
        labelled = self.run.names(read_text(board), board_silk_limits(board))
        read_board(labelled.text)  # a text the labels broke is their fault, not the DRC's
        board.write_text(labelled.text, encoding="utf-8")
        return labelled.labels

    def _route(self) -> _Done:
        outcome = self.run.route(self.staged, OrderRequest(given=self.roles), self.settings)
        data = outcome.data
        if isinstance(data, RouteData) and data.write is not None and data.write.written:
            return _Done(outcome.answer)
        self.run.works(self.start.pcb, self.settings)
        said = run_failure(data) if isinstance(data, RouteData) else ""
        return _Done(outcome.answer, said or _not_written(outcome))

    def _redraw(self) -> _Done:
        known = KnownOfBoard(self.roles, self.start.stood)
        outcome = self.run.redraw(self.staged, known, self.settings)
        return _Done(outcome.answer, "" if outcome.answer is Answer.YES else _not_written(outcome))

    def _lay_vias(self) -> _Done:
        before = self.start.state.rings
        grounds = self._grounds_for_vias()
        if not grounds:
            return _Done(None, self._lost(()))
        holes = tuple(dict.fromkeys(ring.part for ring in before if ring.named and ring.part))
        outcome = self.run.vias(self.staged, GroundViasInput(nets=grounds, holes=holes))
        data = outcome.data
        if outcome.answer is not Answer.YES or not isinstance(data, GroundViasData):
            return _Done(outcome.answer, _not_written(outcome))
        self.short_rings = tuple(ring for ring in data.rings if ring.lost)
        return _Done(outcome.answer, self._lost(data.rings_left_out))

    def _grounds_for_vias(self) -> tuple[str, ...]:
        """The grounds poured on both outer layers. The others are named: asked for them, the vias step refuses all."""
        board = read_board(read_text(self.staged))
        layers = {
            net: {on for on in COPPER_LAYERS for z in board.zones if _pours(z, net) and on_layer(z.layers, on)}
            for net in ground_pour_nets(board)
        }
        grounds = tuple(net for net, on in layers.items() if len(on) == len(COPPER_LAYERS))
        needs = "a ground via needs the pour of its net on both outer layers"
        if not layers:
            needs = f"no net with a pour is known as a ground by its name ({GROUND_NAMES})"
        if not grounds:
            self.skipped.append(Skipped(what=FinishStep.VIAS.value, reason=needs))
        else:
            one_sided = (net for net in layers if net not in grounds)
            self.skipped.extend(Skipped(what=f"{FinishStep.VIAS.value} of {net}", reason=needs) for net in one_sided)
        return grounds

    def _lost(self, left_out: Sequence[RingLeftOut]) -> str:
        """The screw rings and the edge row the start had and this board has not, with the reason where one is told."""
        text, before = read_text(self.staged), self.start.state
        board = read_board(text)
        gone = Counter((r.part_id, r.part, r.number) for r in before.rings)
        gone.subtract((r.part_id, r.part, r.number) for r in _screw_rings(text, board) if is_ground_net(r.net))
        reasons = {one.hole.part: ": " + ", ".join(filter(None, (one.reason.value, one.cause))) for one in left_out}
        lost = [f"the screw ring of {p or 'a part without a name'} is gone{reasons.get(p, '')}" for _, p, _ in +gone]
        row = _edge_row(board)
        if before.edge_row >= _ROW_FROM and row < _ROW_KEPT * before.edge_row:
            lost.append(
                f"the row of ground vias along the edge is gone: along {row:.0%} of the outline, "
                f"{before.edge_row:.0%} at the start"
            )
        return "; ".join(lost)

    def _place_names(self) -> _Done:
        self.names = self._name_parts(self.staged)
        return _Done(Answer.NO if self.names is not None and self.names.unchanged else Answer.YES)

    def _check(self) -> _Done:
        report = self.run.check(self.staged)
        text, before = read_text(self.staged), self.start.state
        board = read_board(text)
        self.look, self.edge_gap = _track_look(board), _edge_gap(before.edge_vias, board)
        self.skipped.extend(narrower_nets(self.start.geometry, board))
        self.skipped.extend(_lattices_lost(self.start.geometry, board))
        overlaps = _silk_overlaps(text, report)
        self.new_silk_overlaps = tuple(one for key, one in overlaps.items() if key not in before.silk_overlaps)
        drc = drc_summary(report)
        ends: list[str] = []
        if drc.unconnected:
            ends.append("1 link stays open" if drc.unconnected == 1 else f"{drc.unconnected} links stay open")
        new = new_errors(board_errors(text, report), before.errors)
        if print_ends := _print_to_mend([one for one in new if one.is_print]):
            ends.append(print_ends)
        if others := [one for one in new if not one.is_print]:
            ends.append(f"the DRC finds errors the start's parts, print and outline had not: {first_few(others)}")
        return _Done(Answer.NO if drc.unconnected or drc.errors else Answer.YES, "; ".join(ends))

    def _check_pours(self) -> _Done:
        outcome = self.run.pours(self.staged)
        self.skipped.extend(outcome.skipped)
        splits = _splits(outcome)
        if not splits:
            return _Done(None)
        more = _more_splits(splits, self.start.state.splits)
        ends = f"a ground pour is in more pieces without its tracks than at the start: {more}" if more else ""
        return _Done(outcome.answer, ends)


def _lattices_lost(before: BoardGeometry, board: BoardGeometry) -> list[Skipped]:
    """The nets that had many vias and lost most of them because no step knows them as grounds.

    Not looked at is what the net is: a supply poured and stitched like a ground is named too.
    """
    had, has = (Counter(via.net for via in one.vias if via.net) for one in (before, board))
    return [
        Skipped(
            what=f"vias of {shown_name(net)}",
            reason=f"{has[net]} of {count} are left: the net is not known as a ground by its name ({GROUND_NAMES}), "
            "so its vias are not laid again; where it is one, board ground-vias --net lays them",
        )
        for net, count in sorted(had.items())
        if not is_ground_net(net) and any(_pours(zone, net) for zone in before.zones) and is_thinned(count, has[net])
    ]


def _pours(zone: ZoneView, net: str) -> bool:
    return zone.net == net and zone.is_pour and bool(zone.polygons)
