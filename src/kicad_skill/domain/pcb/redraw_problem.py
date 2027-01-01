"""A board as a drawing problem for the track engine, and the engine's answer as tracks and vias on a board.

:func:`redraw_problem` reads which nets are drawn, how wide and with which via, and everything a new track has to stay
clear of. :attr:`RedrawProblem.engine_input` is that as the plain rows the engine takes (``grid_router.calm_draw``, the
router's patch ``10-calm-draw.patch``), in millimetres from the corner of the board's outline. :func:`with_ways` puts
the answer on the board, after measuring every line of it against the same obstacles with this package's own geometry.

**Drawn** are the nets :func:`~kicad_skill.domain.pcb.redraw_keep.kept_copper` names, and what stays of the board's
copper is what it keeps. :func:`redraw_problem` asks it of the board as it is, for the old tracks tell how wide a net
is; :func:`with_ways` puts the answer on :attr:`RedrawProblem.kept`'s ``text``, the board with the kept copper alone,
and takes no other.

**Obstacles** are the pads by their outline, the holes, the edge and the cut-outs, the keep-outs, each barring only what
it names, and round each screw hole the opening of the solder mask that a ring of ground vias bares there. All copper
that stays stands too, by its own width; that of a drawn net bars the other nets, and its own tracks may touch it. A
teardrop is no obstacle: KiCad fills it round other copper like any zone.

**The gap between copper of two nets** is the larger of the clearances their net classes ask for
(:class:`~kicad_skill.domain.pcb.net_gaps.NetGaps`). So an obstacle says what its own copper asks for, and each net that
is drawn adds its own: for the engine in the row of the net, here through :meth:`RedrawProblem.facing`.

**Joined already** are the pads and the kept copper of a drawn net that touch, as
:func:`~kicad_skill.domain.pcb.net_islands.joined_copper` reads it. They are one group for the engine, which joins the
groups; a track may end at each pad, at both ends of each kept track and at each kept via. A net of one group needs no
track (:attr:`DrawnNet.is_joined`), and the engine answers it with a way that is found and empty.

**A ground with a pour** is drawn only when :attr:`RedrawRequest.links` names it: its pads then fall apart although the
pour stands, and the groups are those the pour leaves.

Not seen, as elsewhere in this package: copper drawings and texts, rules of a ``.kicad_dru`` file, clearances of a
single pad or zone. A hole in a keep-out counts as barred with it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from enum import Enum
from itertools import chain, combinations, groupby, pairwise
from typing import TYPE_CHECKING, NamedTuple

from kicad_skill.domain.board import copper_layers
from kicad_skill.domain.pcb.frame import turn
from kicad_skill.domain.pcb.geometry import TrackView, ViaView, read_board
from kicad_skill.domain.pcb.ground_lattice import ViaSize
from kicad_skill.domain.pcb.keep_clear import (
    board_minimums,
    disc_shape,
    edge_shape,
    filled_shape,
    hole_to_hole_gap,
    on_layer,
    track_shape,
)
from kicad_skill.domain.pcb.net_gaps import NetGap, NetGaps, net_gaps
from kicad_skill.domain.pcb.net_islands import BoardPad, JoinedCopper, joined_copper
from kicad_skill.domain.pcb.owned_groups import NO_ID, mm, numbered, used_ids
from kicad_skill.domain.pcb.polygon import Box, Point
from kicad_skill.domain.pcb.redraw_error import RedrawError, RedrawReason
from kicad_skill.domain.pcb.redraw_keep import KeptCopper, board_zones, is_joinable, kept_copper
from kicad_skill.domain.pcb.screw_rings import ring_rules, screw_holes
from kicad_skill.domain.pcb.zones import COPPER_LAYERS, insert_items
from kicad_skill.domain.routing.raw_names import board_names, with_raw_nets
from kicad_skill.domain.routing.steer import net_class_sizes
from kicad_skill.domain.sexpr import quoted

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.keep_clear import Shape
    from kicad_skill.domain.pcb.pads import PadView
    from kicad_skill.domain.pcb.polygon import Polygon
    from kicad_skill.domain.pcb.screw_rings import RingRules

__all__ = [
    "USUAL_WIDTH",
    "Bars",
    "CopperRun",
    "DrawnNet",
    "EngineInput",
    "Grid",
    "NetCopper",
    "Obstacle",
    "RedrawProblem",
    "RedrawRequest",
    "RedrawRules",
    "Terminal",
    "Way",
    "copper_obstacles",
    "drawn_copper",
    "redraw_problem",
    "with_copper",
    "with_ways",
]

XY = tuple[float, float]
EngineRow = tuple[object, ...]

_FRONT, _BACK = range(len(COPPER_LAYERS))
_LAYERS = (_FRONT, _BACK)
#: Sets the UUIDs of these tracks apart from another command's.
_SPACE = "kicad_skill:redraw-tracks"
#: The width KiCadRoutingTools gives a track where no net class names one, mm.
USUAL_WIDTH = 0.3
#: Two places of one pad are the same this near to each other, mm: a save moves it by the last digit.
_SAME_PAD = 1e-3
#: The engine rounds to a grid of doubles and KiCad stores nanometres: this much less than the clearance is none.
_ROUNDING = 1e-5
_DIGITS = 6
_PIECES_TO_JOIN = 2
#: The engine's word for a hole that stands beside new vias.
_HOLES = "holes"
#: The group of ground copper that no pad touches.
_NO_GROUP = -1


@dataclass(frozen=True)
class RedrawRules:
    """What the engine is asked for. A price is in millimetres of a straight track on the front with room beside it.

    Attributes:
        slant: the factor on a 45 degree piece.
        bend_45: the price of a bend of 45 degrees.
        bend_90: the price of a bend of 90 degrees.
        room: the room wanted beside a track, mm.
        room_price: what a millimetre of track costs more where it has none.
        back: the factor on the back.
        via: the price of a via.
        starts: the via prices the drawings start from; the best drawing by the prices above is kept.
        pad_zone: how far round its own pad a track should run straight, mm.
        pad_slant: what a slanted millimetre costs more there.
        pad_bend: what a bend at the edge of its own pad costs more; it falls to nothing a track's width away, so that
            the arc drawn for it later has room to start outside the pad.
        branch_run: the price of starting a branch on a run.
        branch_via: the price of starting a branch at a via of the net.
        rounds: the most rounds of drawing nets anew that touch.
        tidy: passes that draw every net once more when none touch.
        better: passes that look for a cheaper way past the others.
        step: the grid, mm.
        fine_cells: the most cells of one layer drawn at ``step``.
        coarse_step: the grid of a board with more, mm.
        most_cells: the most cells of one layer, counted at ``step``; a larger board is refused.
        keepout_room: how far a track stays off a keep-out: KiCad counts one that touches its edge as inside, mm.
    """

    slant: float = 2.5
    bend_45: float = 0.8
    bend_90: float = 9.0
    room: float = 1.0
    room_price: float = 3.0
    back: float = 1.6
    via: float = 18.0
    starts: tuple[float, ...] = (7.0, 12.0, 18.0, 30.0)
    pad_zone: float = 0.5
    pad_slant: float = 6.0
    pad_bend: float = 1.0
    branch_run: float = 0.6
    branch_via: float = 0.3
    rounds: int = 40
    tidy: int = 4
    better: int = 1
    step: float = 0.1
    fine_cells: int = 600_000
    coarse_step: float = 0.2
    most_cells: int = 2_000_000
    keepout_room: float = 0.01


@dataclass(frozen=True)
class Grid:
    """The cells of one layer: the first at ``origin``, the others ``step`` apart."""

    origin: Point
    columns: int
    rows: int
    step: float

    @property
    def cells(self) -> int:
        """How many one layer has."""
        return self.columns * self.rows


class Bars(str, Enum):
    """What an obstacle keeps away, in the engine's words."""

    TRACKS = "tracks"
    VIAS = "vias"
    BOTH = "both"


@dataclass(frozen=True)
class Obstacle:
    """Something new copper stays clear of.

    Attributes:
        shape: where it is, and the gap every net's new copper keeps to it: for copper what ``asks`` says and
            ``beyond``. A net whose own clearance is larger keeps more (:meth:`beside`).
        layer: 0 for the front, 1 for the back. One that bars vias bars them wherever it lies.
        bars: what it keeps away.
        net: the drawn net it belongs to, which may touch it; ``""`` for none.
        hole_gap: for a hole, what the hole of a via keeps to its rim, mm.
        name: what it is, for people.
        asks: for copper the clearance of its own net; ``None`` for an edge, a hole and a keep-out, whose gap no net
            class changes.
        beyond: how much further than the clearance of the two nets copper stays off it, mm.
    """

    shape: Shape
    layer: int
    bars: Bars
    net: str = ""
    hole_gap: float = 0.0
    name: str = ""
    asks: NetGap | None = None
    beyond: float = 0.0

    def beside(self, clearance: float) -> Obstacle:
        """It with the gap copper of a net with that ``clearance`` keeps to it."""
        gap = self.shape.gap if self.asks is None else max(self.shape.gap, clearance + self.beyond)
        return self if gap == self.shape.gap else replace(self, shape=replace(self.shape, gap=gap))


@dataclass(frozen=True)
class Terminal:
    """A place where a track may end: its layers, 0 and 1, and the number of the group of joined copper it is on."""

    at: Point
    layers: tuple[int, ...]
    group: int


@dataclass(frozen=True)
class DrawnNet:
    """A net that is drawn.

    Attributes:
        name: its name as KiCad shows it.
        width: the width of its new tracks, mm; copper that stays keeps its own.
        via: its new vias.
        pads: its pads.
        terminals: where its tracks may end: at its pads, then at its kept tracks and vias.
    """

    name: str
    width: float
    via: ViaSize
    pads: tuple[PadView, ...]
    terminals: tuple[Terminal, ...]

    @property
    def is_joined(self) -> bool:
        """Its pads and its kept copper are one piece already, so that nothing is left to draw."""
        return len({terminal.group for terminal in self.terminals}) < _PIECES_TO_JOIN


class EngineInput(NamedTuple):
    """The arguments of ``grid_router.calm_draw``, in its order; a net is its number in ``nets``."""

    grid: tuple[int, int, float]
    shapes: tuple[EngineRow, ...]
    pads: tuple[EngineRow, ...]
    nets: tuple[EngineRow, ...]
    starts: tuple[float, ...]
    options: dict[str, float]


class Way(NamedTuple):
    """What the engine drew of one net, as it tells it: positions in millimetres from the grid's origin.

    Attributes:
        found: every pad of the net is joined; if not, nothing of it is drawn.
        price: what the way costs.
        lines: runs of straight pieces, each with its layer.
        vias: where its vias are.
    """

    found: bool
    price: float
    lines: Sequence[tuple[int, Sequence[XY]]]
    vias: Sequence[XY]


@dataclass(frozen=True)
class RedrawProblem:
    """A board to draw.

    Attributes:
        grid: the cells it is drawn on.
        nets: the nets that are drawn, by name.
        obstacles: what new copper stays clear of.
        gaps: the clearances of the board's nets.
        hole_to_hole: what it asks between the rims of two holes, mm.
        rules: what the engine is asked for.
        kept: what stays of the board's copper, and the board with that alone, on which the answer goes.
    """

    grid: Grid
    nets: tuple[DrawnNet, ...]
    obstacles: tuple[Obstacle, ...]
    gaps: NetGaps
    hole_to_hole: float
    rules: RedrawRules
    kept: KeptCopper

    def facing(self, net: str, new: Iterable[Obstacle] = ()) -> list[Obstacle]:
        """What copper of ``net`` stays clear of, each with the gap between the two: all but its own.

        ``new`` is copper that was drawn by now, as :func:`copper_obstacles` tells it.
        """
        clearance = self.gaps.of(net).clearance
        return [one.beside(clearance) for one in chain(self.obstacles, new) if one.net != net]

    @property
    def engine_input(self) -> EngineInput:
        """It as the engine takes it."""
        number = {net.name: index for index, net in enumerate(self.nets)}
        return EngineInput(
            (self.grid.columns, self.grid.rows, self.grid.step),
            tuple(self._shape_row(obstacle, number.get(obstacle.net)) for obstacle in self.obstacles),
            tuple(self._pad_rows(number)),
            tuple(map(self._net_row, self.nets)),
            self.rules.starts,
            self._options(),
        )

    def _shape_row(self, obstacle: Obstacle, net: int | None) -> EngineRow:
        shape = obstacle.shape
        # what a via keeps to a hole follows from its own hole and its net's clearance, so the engine works it out
        bars = _HOLES if obstacle.hole_gap else obstacle.bars.value
        beyond = None if obstacle.asks is None else obstacle.beyond
        return (net, obstacle.layer, bars, shape.half + shape.slack, shape.gap, beyond, *self._outline(shape))

    def _net_row(self, net: DrawnNet) -> EngineRow:
        clearance = self.gaps.of(net.name).clearance
        return (net.width, net.via.diameter, net.via.drill, self._terminals(net), clearance)

    def _pad_rows(self, number: Mapping[str, int]) -> Iterator[EngineRow]:
        for net in self.nets:
            for pad in net.pads:
                outline = self._outline(filled_shape(pad.outline, 0.0))
                yield from ((number[net.name], at, pad.outline_slack, *outline) for at in _sides(pad.layers))

    def _terminals(self, net: DrawnNet) -> tuple[EngineRow, ...]:
        return tuple(
            (*self._local(one.at), _FRONT in one.layers, _BACK in one.layers, one.group) for one in net.terminals
        )

    def _outline(self, shape: Shape) -> tuple[tuple[XY, ...] | tuple[tuple[float, ...], ...], tuple[XY, ...]]:
        lines = tuple((*self._local(a), *self._local(b)) for a, b in shape.lines)
        return lines, tuple(map(self._local, shape.solid.points)) if shape.solid is not None else ()

    def _local(self, point: Point) -> XY:
        # to the nanometre, so a board drawn elsewhere on the page gives the engine the same numbers
        origin = self.grid.origin
        return (round(point.x - origin.x, _DIGITS), round(point.y - origin.y, _DIGITS))

    def _options(self) -> dict[str, float]:
        rules = self.rules
        return {
            "slant": rules.slant,
            "bend_45": rules.bend_45,
            "bend_90": rules.bend_90,
            "room": rules.room,
            "room_price": rules.room_price,
            "back": rules.back,
            "via": rules.via,
            "pad_zone": rules.pad_zone,
            "pad_slant": rules.pad_slant,
            "pad_bend": rules.pad_bend,
            "branch_run": rules.branch_run,
            "branch_via": rules.branch_via,
            "rounds": rules.rounds,
            "tidy": rules.tidy,
            "better": rules.better,
            "hole_gap": self.gaps.hole,
            "hole_to_hole": self.hole_to_hole,
        }


@dataclass(frozen=True)
class RedrawRequest:
    """What one drawing of a board is asked for.

    Attributes:
        nets: the nets to draw, as KiCad shows their names; every net when none is named.
        widths: the track width of some nets, mm; the others have the one most of their length has today, a net
            without tracks and a ground its class's.
        links: the grounds that get ways although a pour of theirs stands, each with the group of its pads that are
            joined without one, as :func:`~kicad_skill.domain.pcb.net_islands.joined_pads` tells it.
        room: how much further than the clearance other nets stay off some pads, mm.
    """

    nets: tuple[str, ...] = ()
    widths: Mapping[str, float] = field(default_factory=dict[str, float])
    links: Mapping[str, Mapping[BoardPad, int]] = field(default_factory=dict[str, "Mapping[BoardPad, int]"])
    room: Mapping[BoardPad, float] = field(default_factory=dict[BoardPad, float])


def redraw_problem(
    text: str, project: str | None, rules: RedrawRules, request: RedrawRequest | None = None
) -> RedrawProblem:
    """The board ``text`` as a drawing problem.

    Args:
        text: the ``.kicad_pcb`` text, all its tracks still on it: they tell how wide a net is. One whose old copper
            was taken off before cannot be told from a board that never had any.
        project: the ``.kicad_pro`` text, for the clearances and the net classes.
        rules: what the engine is asked for.
        request: what this drawing is asked for; every net at its width of today when not given.

    Raises:
        RedrawError: the board cannot be drawn, or a width cannot be used.
        BoardFileError: the text is not a whole board, or declares no copper layer.
        BoardGeometryError: a pad, a zone or an edge line of it cannot be read.
    """
    request = request or RedrawRequest()
    layers = copper_layers(text)
    if len(layers) > len(COPPER_LAYERS):
        raise RedrawError(
            RedrawReason.LAYERS, f"only two copper layers can be drawn, the board has {', '.join(layers)}"
        )
    board = read_board(text)
    outline = _outline(board)
    grid = _grid(outline.box, rules)
    kept = kept_copper(text, request.nets, project=project)
    pads = _drawn_pads(board, {*kept.drawn, *request.links})
    _check_widths(request.widths, board, pads)
    _check_places(board, outline, pads)
    _check_kept(board, outline, kept, pads)
    left = replace(
        board,
        tracks=tuple(one.view for one in kept.kept if isinstance(one.view, TrackView)),
        vias=tuple(one.view for one in kept.kept if isinstance(one.view, ViaView)),
    )
    raw = {shown: name for name, shown in board_names(text).items()}
    sizes = _Sizes(board, project, request, least=board_minimums(project).get("min_track_width", 0.0))
    drawn = tuple(
        sizes.net(name, raw.get(name, name), tuple(own), _terminals(left, name, request.links.get(name)))
        for name, own in sorted(pads.items())
    )
    gaps = net_gaps(project, raw)
    collector = _Collector(gaps, hole_to_hole_gap(project), frozenset(pads), request.room)
    obstacles = (
        *collector.pads(board),
        *collector.standing(left),
        *collector.edges((outline, *board.cutouts)),
        *collector.keepouts(board, rules.keepout_room),
        *collector.screws(board, ring_rules(project)),
    )
    return RedrawProblem(grid, drawn, obstacles, gaps, collector.hole_to_hole, rules, kept)


def _outline(board: BoardGeometry) -> Polygon:
    if board.outline is None or board.open_outline:
        raise RedrawError(RedrawReason.NO_OUTLINE, "the board has no closed outline, or an edge line that closes none")
    return board.outline


def _grid(box: Box, rules: RedrawRules) -> Grid:
    def of(step: float) -> Grid:
        columns, rows = (math.ceil(round(length / step, _DIGITS)) + 1 for length in (box.width, box.height))
        return Grid(Point(box.x0, box.y0), columns, rows, step)

    fine = of(rules.step)
    if fine.cells > rules.most_cells:
        raise RedrawError(
            RedrawReason.TOO_LARGE,
            f"the board has {fine.cells} cells of {rules.step:g} mm on a layer, more than the limit of "
            f"{rules.most_cells}",
        )
    return fine if fine.cells <= rules.fine_cells else of(rules.coarse_step)


def _joinable(board: BoardGeometry) -> Iterator[tuple[str, PadView]]:
    """Every pad a track can end on, with its part's reference."""
    for part in board.footprints:
        yield from ((part.reference, pad) for pad in part.pads if is_joinable(pad))


def _drawn_pads(board: BoardGeometry, drawn: Collection[str]) -> dict[str, list[PadView]]:
    """The pads of every net that is drawn, in file order."""
    pads: dict[str, list[PadView]] = {net: [] for net in drawn}
    for _, pad in _joinable(board):
        if pad.net in pads:
            pads[pad.net].append(pad)
    return pads


def _as_asked(asked: Collection[BoardPad], pad: BoardPad) -> BoardPad:
    """``pad`` as it is written in ``asked``, which was read from the board as KiCad saved it; itself when not there.

    KiCad writes a pad by its place in the part, so where it lies can be a nanometre off after a save.
    """
    if pad in asked:
        return pad
    namesakes = (one for one in asked if (one.reference, one.number) == (pad.reference, pad.number))
    near = {one: math.dist((one.at.x, one.at.y), (pad.at.x, pad.at.y)) for one in namesakes}
    return min((one for one, off in near.items() if off <= _SAME_PAD), key=near.__getitem__, default=pad)


def _terminals(left: BoardGeometry, net: str, links: Mapping[BoardPad, int] | None) -> tuple[Terminal, ...]:
    """Where a track of ``net`` may end on the board with the kept copper alone, the groups numbered from 0.

    ``links`` are the groups of a ground's pads with its pours. Its copper that stays belongs to the pad it touches;
    what touches none is the pour's to join, and no track is drawn to it.
    """
    joined = joined_copper(left, net)
    placed = [(part.reference, pad) for part in left.footprints for pad in part.pads if pad.net == net]
    pads = [pad for _, pad in placed]
    if links is not None:
        of_pad = {
            group: links[_as_asked(links, BoardPad(reference, pad.number, pad.centre))]
            for (reference, pad), group in zip(placed, joined.pads, strict=True)
        }
        joined = _regrouped(joined, of_pad)
    tracks = [track for track in left.tracks if track.net == net]
    vias = [via for via in left.vias if via.net == net]
    ends = [
        *((_landing(pad), _sides(pad.layers), group) for pad, group in zip(pads, joined.pads, strict=True)
          if is_joinable(pad)),
        *((at, _sides((track.layer,)), group) for track, group in zip(tracks, joined.tracks, strict=True)
          for at in (track.start, track.end)),
        *((via.position, _LAYERS, group) for via, group in zip(vias, joined.vias, strict=True)),
    ]  # fmt: skip
    number = {group: place for place, group in enumerate(dict.fromkeys(group for *_, group in ends if group >= 0))}
    return tuple(Terminal(at, layers, number[group]) for at, layers, group in ends if group >= 0)


def _regrouped(joined: JoinedCopper, groups: Mapping[int, int]) -> JoinedCopper:
    """``joined`` with other numbers for its groups, a negative one for a group that ``groups`` does not name."""
    pads, vias, tracks = (
        tuple(groups.get(one, _NO_GROUP) for one in kind) for kind in (joined.pads, joined.vias, joined.tracks)
    )
    return JoinedCopper(pads, vias, tracks)


def _check_widths(widths: Mapping[str, float], board: BoardGeometry, drawn: Collection[str]) -> None:
    known = {pad.net for _, pad in _joinable(board)}
    for net, width in widths.items():
        if net not in known:
            raise RedrawError(RedrawReason.UNKNOWN_NET, f"no pad of the board is on a net {net}")
        if net not in drawn:
            raise RedrawError(
                RedrawReason.NOT_DRAWN, f"net {net} is not drawn: it has a pour or a single pad, or was not asked for"
            )
        if not 0 < width < math.inf:
            raise RedrawError(RedrawReason.BAD_SIZE, f"the tracks of net {net} cannot be {width} mm wide")


def _check_places(board: BoardGeometry, outline: Polygon, drawn: Collection[str]) -> None:
    for part, pad in _joinable(board):
        if pad.net in drawn and not _on_board(_landing(pad), board, outline):
            raise RedrawError(RedrawReason.OFF_BOARD, f"pad {part}.{pad.number} of net {pad.net} lies off the board")


def _check_kept(board: BoardGeometry, outline: Polygon, kept: KeptCopper, drawn: Collection[str]) -> None:
    for view in (one.view for one in kept.kept if one.view.net in drawn):
        for at in (view.position,) if isinstance(view, ViaView) else (view.start, view.end):
            if not _on_board(at, board, outline):
                raise RedrawError(
                    RedrawReason.OFF_BOARD, f"copper that stays of net {view.net} at {_told(at)} lies off the board"
                )


def _on_board(at: Point, board: BoardGeometry, outline: Polygon) -> bool:
    return outline.contains(at) and not any(cut.contains(at) for cut in board.cutouts)


def _landing(pad: PadView) -> Point:
    """Where a track ends on the pad: its position, or a place on its copper where that lies beside it."""
    at = pad.centre
    places = (place for place in (at, pad.outline.box.centre) if pad.outline.contains(place))
    corner = min(pad.outline.points, key=lambda p: (math.dist((p.x, p.y), (at.x, at.y)), p.x, p.y))
    return next(places, corner)


def _sides(layers: Iterable[str]) -> tuple[int, ...]:
    """The layers, 0 and 1, among ``layers`` as written."""
    named = tuple(layers)
    return tuple(at for at in _LAYERS if on_layer(named, COPPER_LAYERS[at]))


@dataclass(frozen=True)
class _Sizes:
    """The track width and the via of a net: as it is drawn today, else by its net classes, else the usual ones.

    A ground's tracks and vias of today say nothing about a way between its pads, so its classes come first. No track is
    drawn below ``least``, the board's least track width, whoever asked for less: KiCad's DRC would refuse it.
    """

    board: BoardGeometry
    project: str | None
    request: RedrawRequest
    least: float

    def net(self, name: str, raw: str, pads: tuple[PadView, ...], terminals: tuple[Terminal, ...]) -> DrawnNet:
        named, usual = net_class_sizes(self.project, raw), ViaSize()
        is_ground = name in self.request.links
        today = None if is_ground else self._today(name)
        width = max(self.least, self.request.widths.get(name) or today or named.track or USUAL_WIDTH)
        standing = [(via.size, via.drill) for via in self.board.vias if via.net == name and not is_ground]
        size, drill = max(standing, default=(named.via or usual.diameter, named.drill or usual.drill))
        try:
            via = ViaSize(size, drill)
        except ValueError as error:
            raise RedrawError(RedrawReason.BAD_SIZE, f"net {name}: {error}") from error
        return DrawnNet(name, width, via, pads, terminals)

    def _today(self, name: str) -> float | None:
        """The width most of its length has, the wider of two alike; ``None`` without tracks."""
        length: dict[float, float] = {}
        for track in (t for t in self.board.tracks if t.net == name):
            run = sum(math.dist((a.x, a.y), (b.x, b.y)) for a, b in pairwise(track.points))
            length[track.width] = length.get(track.width, 0.0) + run
        return max(length, key=lambda width: (round(length[width], _DIGITS), width), default=None)


@dataclass(frozen=True)
class _Collector:
    """What on a board is an obstacle, by what it is.

    ``drawn`` are the nets whose own copper may touch it, ``room`` is what some pads ask beyond the clearance.
    """

    gaps: NetGaps
    hole_to_hole: float
    drawn: frozenset[str]
    room: Mapping[BoardPad, float] = field(default_factory=dict[BoardPad, float])

    def pads(self, board: BoardGeometry) -> Iterator[Obstacle]:
        for part, pad in ((one, pad) for one in board.footprints for pad in one.pads):
            net = pad.net if pad.net in self.drawn else ""
            name = f"pad {part.reference}.{pad.number}" + (f" ({pad.net})" if pad.net else "")
            more = self.room.get(_as_asked(self.room, BoardPad(part.reference, pad.number, pad.centre)), 0.0)
            asks = self.gaps.of(pad.net)
            copper = filled_shape(pad.outline, asks.clearance + more, slack=pad.outline_slack)
            yield from self._copper(copper, _sides(pad.layers), net, name, asks, beyond=more)
            if pad.drill is not None:
                yield from self._hole(_slot(pad, pad.drill), net, f"the hole of {name}")

    def standing(self, left: BoardGeometry) -> Iterator[Obstacle]:
        """The tracks and vias of the board with the kept copper alone."""
        for track in left.tracks:
            yield from self.tracks((track,), track.net if track.net in self.drawn else "")
        for via in left.vias:
            yield from self.vias((via,), via.net if via.net in self.drawn else "")

    def tracks(self, tracks: Iterable[TrackView], net: str = "") -> Iterator[Obstacle]:
        for track in tracks:
            asks, name = self.gaps.of(track.net), f"a track of {track.net or 'no net'}"
            yield from self._copper(track_shape(track, asks.clearance), _sides((track.layer,)), net, name, asks)

    def vias(self, vias: Iterable[ViaView], net: str = "") -> Iterator[Obstacle]:
        for via in vias:
            asks, name = self.gaps.of(via.net), f"a via of {via.net or 'no net'}"
            yield from self._copper(disc_shape(via.position, via.size, asks.clearance), _LAYERS, net, name, asks)
            yield from self._hole(_line(via.position, via.position, via.drill), net, f"the hole of {name}")

    def edges(self, edges: Iterable[Polygon]) -> Iterator[Obstacle]:
        for edge in edges:
            shape = edge_shape(edge, self.gaps.edge)
            yield from (Obstacle(shape, layer, Bars.BOTH, name="the board's edge") for layer in _LAYERS)

    def keepouts(self, board: BoardGeometry, room: float) -> Iterator[Obstacle]:
        for zone in (zone for zone in board_zones(board) if zone.polygons):
            shape = filled_shape(zone.polygons[0], room)
            for bars in (bars for bars in (Bars.TRACKS, Bars.VIAS) if bars.value in zone.keepout):
                yield from (Obstacle(shape, layer, bars, name="a keep-out") for layer in _sides(zone.layers))

    def screws(self, board: BoardGeometry, rules: RingRules) -> Iterator[Obstacle]:
        for hole in screw_holes(board, rules).taken:
            # a screw's head lies there, and it is of no net
            opening = disc_shape(hole.centre, hole.diameter + 2 * rules.open_out, self.gaps.bare.clearance)
            name = f"the bare copper round the screw hole {hole.reference}"
            yield from self._copper(opening, _LAYERS, "", name, self.gaps.bare)

    @staticmethod
    def _copper(  # noqa: PLR0913 - one obstacle for each layer, from what the four kinds of copper differ in
        shape: Shape, layers: Iterable[int], net: str, name: str, asks: NetGap, *, beyond: float = 0.0
    ) -> Iterator[Obstacle]:
        for layer in layers:
            yield Obstacle(shape, layer, Bars.BOTH, net, name=name, asks=asks, beyond=beyond)

    def _hole(self, line: TrackView, net: str, name: str) -> Iterator[Obstacle]:
        """A hole: tracks of its own net may cross its rim, a new hole of any net may not come near."""
        shape = track_shape(line, self.gaps.hole)
        yield from (Obstacle(shape, layer, Bars.TRACKS, net, name=name) for layer in _LAYERS)
        yield Obstacle(shape, _FRONT, Bars.VIAS, hole_gap=self.hole_to_hole, name=name)


def _line(start: Point, end: Point, width: float) -> TrackView:
    return TrackView("", "", start, end, width, None, (start, end))


def _slot(pad: PadView, drill: tuple[float, float]) -> TrackView:
    """A pad's hole as the line a cutter runs; that of a round hole is a point."""
    across, down = drill
    reach = ((across - down) / 2, 0.0) if across > down else (0.0, (down - across) / 2)
    (x, y), centre = turn(reach, pad.angle), pad.centre
    return _line(Point(centre.x - x, centre.y - y), Point(centre.x + x, centre.y + y), min(drill))


@dataclass(frozen=True)
class CopperRun:
    """Straight pieces of track end to end on one layer: ``points`` has one more entry than ``widths``, mm."""

    layer: str
    points: tuple[Point, ...]
    widths: tuple[float, ...]


@dataclass(frozen=True)
class NetCopper:
    """The new copper of one net on the board."""

    net: DrawnNet
    runs: tuple[CopperRun, ...]
    vias: tuple[ViaView, ...]

    @property
    def tracks(self) -> tuple[TrackView, ...]:
        """Its pieces, run after run."""
        return tuple(
            TrackView(self.net.name, run.layer, start, end, width, None, (start, end))
            for run in self.runs
            for (start, end), width in zip(pairwise(run.points), run.widths, strict=True)
        )


def drawn_copper(problem: RedrawProblem, ways: Sequence[Way]) -> tuple[NetCopper, ...]:
    """The answer to ``problem``, one of ``ways`` for each of its nets in its order, as copper on the board.

    Raises:
        RedrawError: a way leaves the board.
    """
    return tuple(_placed(problem.grid, net, way) for net, way in zip(problem.nets, ways, strict=True))


def copper_obstacles(problem: RedrawProblem, copper: NetCopper) -> tuple[Obstacle, ...]:
    """New ``copper`` as what the other nets of ``problem`` stay clear of."""
    collector = _Collector(problem.gaps, problem.hole_to_hole, frozenset())
    name = copper.net.name
    return (*collector.tracks(copper.tracks, name), *collector.vias(copper.vias, name))


def with_ways(text: str, problem: RedrawProblem, ways: Sequence[Way]) -> str:
    """:func:`with_copper` for the copper of ``ways``, one for each net of ``problem`` in its order.

    A net without a way gets nothing.
    """
    return with_copper(text, problem, drawn_copper(problem, ways))


def with_copper(text: str, problem: RedrawProblem, copper: Iterable[NetCopper]) -> str:
    """The board ``text`` with the new ``copper``, each track and via with a UUID that follows from what it is.

    Nothing is taken off, so the board must hold the copper that stays and no other. The zones are not filled anew.

    Args:
        text: the ``text`` of ``problem.kept``; its tracks and vias may stand in another order.
        problem: what the copper answers.
        copper: that of each net.

    Raises:
        RedrawError: the board holds other copper than what stays; or a line or a via is nearer to an obstacle, or to
            another net's, than the clearance.
    """
    if not problem.kept.is_on(text):
        raise RedrawError(RedrawReason.OTHER_COPPER, "the board does not hold just the tracks and vias that stay")
    new, items = list[Obstacle](), list[str]()
    for one in copper:
        clearance = _Clearance(problem.gaps, one.net, problem.facing(one.net.name, new))
        for track in one.tracks:
            clearance.check_track(track)
        for via in one.vias:
            clearance.check_via(via)
        clearance.check_holes(one.vias, problem.hole_to_hole)
        new += copper_obstacles(problem, one)
        items += (*map(_track_item, one.tracks), *map(_via_item, one.vias))
    return insert_items(text, numbered(with_raw_nets(items, text), used_ids(text), space=_SPACE).values())


def _placed(grid: Grid, net: DrawnNet, way: Way) -> NetCopper:
    """The way of ``net`` on the board, to the nanometre, as KiCad will read it."""

    def at(place: XY) -> Point:
        point = Point(round(grid.origin.x + place[0], _DIGITS), round(grid.origin.y + place[1], _DIGITS))
        if not (0 <= place[0] <= (grid.columns - 1) * grid.step and 0 <= place[1] <= (grid.rows - 1) * grid.step):
            raise RedrawError(RedrawReason.OFF_BOARD, f"the way of net {net.name} leaves the board at {_told(point)}")
        return point

    lines = ((COPPER_LAYERS[layer], tuple(at for at, _ in groupby(map(at, points)))) for layer, points in way.lines)
    runs = tuple(CopperRun(on, points, (net.width,) * (len(points) - 1)) for on, points in lines)
    vias = tuple(ViaView(at(via), net.via.diameter, net.via.drill, COPPER_LAYERS, net.name) for via in way.vias)
    return NetCopper(net, runs, vias)


@dataclass(frozen=True)
class _Clearance:
    """New copper of one net against everything it faces, as :meth:`RedrawProblem.facing` tells it."""

    gaps: NetGaps
    net: DrawnNet
    standing: Sequence[Obstacle]

    def check_track(self, track: TrackView) -> None:
        for obstacle in self._that_bar(Bars.TRACKS):
            if COPPER_LAYERS[obstacle.layer] == track.layer:
                self._check("a track", (track.start, track.end), obstacle, track.width / 2 + obstacle.shape.gap)

    def check_via(self, via: ViaView) -> None:
        # its copper, or its hole where that asks for more
        hole = via.drill / 2 + self.gaps.hole
        half = max(via.size / 2, hole - self.gaps.of(self.net.name).clearance)
        for obstacle in self._that_bar(Bars.VIAS):
            gap = obstacle.shape.gap
            if obstacle.asks is not None:
                room = max(via.size / 2 + gap, hole + obstacle.beyond)
            else:
                room = max(half + gap, via.drill / 2 + obstacle.hole_gap if obstacle.hole_gap else 0.0)
            self._check("a via", (via.position, via.position), obstacle, room)

    def check_holes(self, vias: Sequence[ViaView], gap: float) -> None:
        """The holes of the net's new vias against each other; the copper round them may touch."""
        for first, second in combinations(vias, 2):
            hole = Obstacle(disc_shape(first.position, first.drill, gap), _FRONT, Bars.VIAS, self.net.name)
            self._check("a via", (second.position, second.position), hole, second.drill / 2 + gap)

    def _that_bar(self, bars: Bars) -> Iterator[Obstacle]:
        return (one for one in self.standing if one.bars in (bars, Bars.BOTH))

    def _check(self, what: str, ends: tuple[Point, Point], obstacle: Obstacle, room: float) -> None:
        box = Box.around(ends)
        if not Box(box.x0 - room, box.y0 - room, box.x1 + room, box.y1 + room).overlaps(obstacle.shape.box):
            return
        apart = obstacle.shape.apart(*ends)
        if apart < room - _ROUNDING:
            whose = f"net {obstacle.net}" if obstacle.net else "what stands there"
            raise RedrawError(
                RedrawReason.TOO_NEAR,
                f"{what} of net {self.net.name} {_where(*ends)} has its middle {apart:.3f} mm from {whose}, "
                f"{room:.3f} mm are needed",
            )


def _where(start: Point, end: Point) -> str:
    return f"at {_told(start)}" if start == end else f"from {_told(start)} to {_told(end)}"


def _told(point: Point) -> str:
    return f"{mm(point.x)}, {mm(point.y)}"


def _track_item(track: TrackView) -> str:
    start, end = (f"{mm(point.x)} {mm(point.y)}" for point in (track.start, track.end))
    return (
        f'\t(segment (start {start}) (end {end}) (width {mm(track.width)}) (layer "{track.layer}")'
        f' (net {quoted(track.net)}) (uuid "{NO_ID}"))\n'
    )


def _via_item(via: ViaView) -> str:
    return (
        f"\t(via (at {mm(via.position.x)} {mm(via.position.y)}) (size {mm(via.size)}) (drill {mm(via.drill)})"
        f' (layers "F.Cu" "B.Cu") (net {quoted(via.net)}) (uuid "{NO_ID}"))\n'
    )
