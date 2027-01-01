"""A board as the numbers the engine takes that puts parts into rows.

:func:`row_problem` asks :mod:`~kicad_skill.domain.pcb.part_kinds` what each part is and who stands, and writes that
down with every size and limit the search may not break. The records carry the engine's own field names, so they cross
to it as they are; :attr:`RowProblem.references` stays behind and says which part a number of the answer means,
and :attr:`RowProblem.turning_offsets` what a turn of it needs besides to become a move of the board's text.

Lengths are mm. What belongs to a part is measured from the middle of its courtyard's box, at the part's present turn.
Parts are numbered by reference, nets by where they are first met in that order, and what has no reference (a via, a
hole, a keep-out area) by its place, so the order of the footprints in the file changes nothing.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from enum import Enum
from math import pi, sqrt
from typing import TYPE_CHECKING, NamedTuple

from kicad_skill.domain.pcb.lint_support import (
    PAD_EDGE_DISTANCE,
    THERMAL_DISTANCE,
    hole_centres,
    is_hole,
    names,
    pad_sides,
    polarised_kind,
)
from kicad_skill.domain.pcb.net_clearances import NetClearances
from kicad_skill.domain.pcb.part_kinds import (
    PIN_HEADERS,
    Quarter,
    has_two_ends,
    last_pad,
    like_no_other,
    net_faces,
    part_kind,
    part_order,
    polarity,
    standing,
)
from kicad_skill.domain.pcb.plug_families import is_low
from kicad_skill.domain.pcb.plug_room import PlugRoom, room_of, shape_of
from kicad_skill.domain.pcb.polygon import Box, polygon_distance, upright_boxes
from kicad_skill.domain.pcb.role_lint import bordered_blocks, grouped_parts
from kicad_skill.domain.pcb.roles import is_ground_net

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence

    from kicad_skill.domain.pcb.copper_fit import StandingVia
    from kicad_skill.domain.pcb.geometry import BoardGeometry, FootprintView, PadView, ZoneView
    from kicad_skill.domain.pcb.part_kinds import PartKind, StandReason
    from kicad_skill.domain.pcb.polygon import Point, Polygon
    from kicad_skill.domain.pcb.roles import Decoupling, Roles

__all__ = [
    "MOST_MOVING",
    "MOST_PARTS",
    "PartLength",
    "PartRole",
    "Rect",
    "RowCap",
    "RowPart",
    "RowProblem",
    "RowProblemError",
    "RowProblemReason",
    "RowRequest",
    "row_problem",
]

#: The most parts the engine takes, those that stand and the keep-out areas among them.
MOST_PARTS = 400
#: The most parts one list of moves may name.
MOST_MOVING = 256

_SPARE = 0.01  # mm over the lint's limit: a pad put at 1.4999999999999998 mm fails a rule that asks for 1.5
_BULK_NEAR = 10.0  # mm a bulk capacitor may always stand away from its pin
_MISSING = 0.02  # share of the outline's box that may be missing or cut out
_SQUARE = 1.3  # a part less long than this times its width looks the same both ways
_PLACES = 6  # decimals of a place on the board
_SIZES = 4  # decimals of what is measured from a part's middle, as fine as a move is written
_OFFSETS = 5  # decimals of a turning offset: finer than a move is written, coarser than the dust of the two middles
_HEAT_PLACES = 3  # decimals of a distance the engine forgives 0.001 mm of
_SAME_PLACE = 2  # decimals within which two pads lie on each other
_KEEP_OUT = ""  # what stands in `references` for an area that is no part


class RowProblemReason(str, Enum):
    """Why a board is not put into rows."""

    NO_OUTLINE = "no-outline"
    """It has no closed outline."""
    NOT_A_RECTANGLE = "not-a-rectangle"
    """Too much of its outline's box is missing or cut out; the engine knows only a rectangle."""
    TOO_MANY_PARTS = "too-many-parts"
    """More parts and keep-out areas than the engine takes."""
    TOO_MANY_MOVING = "too-many-moving"
    """More parts would move than one list of moves may name."""
    SHARED_REFERENCE = "shared-reference"
    """Two parts that may move share a reference; a move could not say which of them it means."""
    BAD_ROW = "bad-row"
    """A named row is empty, or names a part that is not on the board, joins no row, or is named twice."""


class RowProblemError(ValueError):
    """The board, or a row asked for, cannot be put to the engine.

    Attributes:
        reason: why.
    """

    def __init__(self, reason: RowProblemReason, message: str) -> None:
        self.reason = reason
        super().__init__(message)


class PartRole(str, Enum):
    """What the engine may do with a part."""

    STANDS = "stands"
    ALONE = "alone"
    """It moves but joins no row: a small decoupling capacitor goes where its pin is."""
    FREE = "free"


class PartLength(str, Enum):
    """Which way a part is long."""

    SQUARE = "square"
    """Neither way, or a pin header, whose length is its pin count and no reason to turn it."""
    UPRIGHT = "upright"
    LEVEL = "level"


class Rect(NamedTuple):
    """A box."""

    x0: float
    y0: float
    x1: float
    y1: float


class LinkPad(NamedTuple):
    """A pad a link ends on: its net and where it is."""

    net: int
    x: float
    y: float


class PadFace(NamedTuple):
    """A pad of a two-pad part: its net and the way it lies from the part's middle."""

    net: int
    quarter: Quarter


class PolarMark(NamedTuple):
    """The way a polar part looks; only parts of one ``family`` are to look one way."""

    family: int
    quarter: Quarter


class EdgeRoom(NamedTuple):
    """The box round a part's pads and the room it keeps to the board's edge."""

    room: float
    x0: float
    y0: float
    x1: float
    y1: float


class HeatLimit(NamedTuple):
    """How near ``part`` may come to ``hot``, courtyard to courtyard."""

    part: int
    hot: int
    limit: float


class ViaRoom(NamedTuple):
    """A via that stays and what every pad keeps from its middle."""

    x: float
    y: float
    room: float


class BlockBorder(NamedTuple):
    """A part that may lie in the area of a block that is not its own."""

    part: int
    block: int


@dataclass(frozen=True)
class RowPart:
    """One part, or an area that keeps parts out.

    Attributes:
        role: whether it moves, and whether it joins rows.
        kind: the number of its kind; ``None`` for what counts with no other part.
        polar: a half turn makes a difference to it.
        long: which way it is long.
        turn: its quarter turns now.
        at: the middle of its courtyard's box on the board.
        size: that box's width and height.
        header: a pin header or a jumper; its kind takes the turn most of them have now.
        plug: the room it needs because something is plugged into it; ``None`` when it needs none.
        low: a plug beside it passes over it.
        mark: which way it looks, when it is polar and has a pad 1 to tell by.
        hole: a mounting hole.
        keep_out: no part but an area that bars footprints or pads.
        overhang: it may reach over the board's edge.
        courtyard: its courtyard as rectangles.
        covers: what of it is level and upright, cut both ways, so that a turned part has the same rectangles turned:
            with ``outlines`` what a plug beside it meets (:func:`~kicad_skill.domain.pcb.plug_room.shape_of`).
        outlines: its pieces with a slanted or a round side, corner after corner; of a mounting hole its rim.
        pads: its pads that links end on, grounds left out.
        copper: the box round each of its pads, grounds included.
        faces: the pads of a two-pad part, grounds included; empty for every other part.
        pad_box: the room its pads keep to the board's edge; ``None`` when it stands or has no pad.
    """

    role: PartRole
    kind: int | None
    polar: bool
    long: PartLength
    turn: int
    at: tuple[float, float]
    size: tuple[float, float]
    header: bool
    plug: PlugRoom | None
    low: bool
    mark: PolarMark | None
    hole: bool
    keep_out: bool
    overhang: bool
    courtyard: tuple[Rect, ...]
    covers: tuple[Rect, ...]
    outlines: tuple[tuple[tuple[float, float], ...], ...]
    pads: tuple[LinkPad, ...]
    copper: tuple[Rect, ...]
    faces: tuple[PadFace, ...]
    pad_box: EdgeRoom | None


@dataclass(frozen=True)
class RowCap:
    """A decoupling capacitor and the pin it serves.

    Attributes:
        part: the capacitor's number.
        serves: the number of the part whose pin it serves.
        limit: how far its supply pad may be from that pin, edge to edge.
        bulk: it is a bulk capacitor.
        pad: its supply pad, less the round of its corners, from the capacitor's middle.
        pin: the pin likewise, from the middle of its own part.
        round: the two corner radii together: what the boxes are apart less this is the gap.
    """

    part: int
    serves: int
    limit: float
    bulk: bool
    pad: Rect
    pin: Rect
    round: float


@dataclass(frozen=True)
class RowProblem:
    """A board as the engine takes it; the last three fields are none of the engine's.

    Attributes:
        board: the box of the outline.
        parts: the parts by reference, then the areas that keep parts out.
        caps: the decoupling capacitors.
        heats: how near what heat harms may come to what is hot.
        entry: the power entry chain, from the connector on.
        holes: the middles of the mounting holes.
        vias: the vias that stay.
        blocks: the block of each part; ``None`` for one no block places.
        borders: which parts may lie in the area of another block.
        rows: the parts to hold in one row each.
        references: the reference of each number; ``""`` for an area that keeps parts out.
        turning_offsets: how far the middle of each part lies from the point a move turns it about, mm, at its present
            turn. The engine turns a part about its middle, so a turn it asks for is written with a shift that makes
            up for this.
        plug_room: one room for every plug, mm, or ``None`` for the table's: what the ``plug`` of every part was made
            from.
    """

    board: Rect
    parts: tuple[RowPart, ...]
    caps: tuple[RowCap, ...]
    heats: tuple[HeatLimit, ...]
    entry: tuple[int, ...]
    holes: tuple[tuple[float, float], ...]
    vias: tuple[ViaRoom, ...]
    blocks: tuple[int | None, ...]
    borders: tuple[BlockBorder, ...]
    rows: tuple[tuple[int, ...], ...]
    references: tuple[str, ...]
    turning_offsets: tuple[tuple[float, float], ...]
    plug_room: float | None = None


@dataclass(frozen=True)
class RowRequest:
    """What the caller knows beside the board and its roles.

    Attributes:
        hot: the hot parts, as :func:`~kicad_skill.domain.pcb.laid_cooling.heat_parts` tells them, not the roles.
        vias: the vias on the board that do not give way.
        clearances: how far copper of two nets keeps apart; KiCad's own when the project says nothing.
        rows: parts to hold in one row each, by reference. All others stay free to form rows of their own.
        fixed: parts to leave where they are, by reference.
        plug_room: one room for every plug, mm, or ``None`` for the table's.
    """

    hot: frozenset[str]
    vias: tuple[StandingVia, ...] = ()
    clearances: NetClearances = field(default_factory=NetClearances)
    rows: tuple[tuple[str, ...], ...] = ()
    fixed: frozenset[str] = frozenset()
    plug_room: float | None = None


def row_problem(board: BoardGeometry, roles: Roles, request: RowRequest) -> RowProblem:
    """The board as a problem for the engine.

    Args:
        board: the placed board.
        roles: its roles; the heat sources among them are not asked, ``request.hot`` is.
        request: what else the caller knows.

    Raises:
        RowProblemError: the board or a named row cannot be put to the engine.
        ValueError: ``request.fixed`` names a part the board does not have.
    """
    outline = _outline(board)
    parts = _Parts(board, roles, request)
    areas = _keep_outs(board, parts.stands)
    _check_counts(parts, areas)
    tables = _Tables()
    drawn = tuple(tables.part(parts, footprint, outline) for footprint in parts.listed)
    blocks, borders = _blocks(board, roles, parts)
    return RowProblem(
        board=outline,
        parts=(*drawn, *(_area(polygon) for polygon in areas)),
        caps=tuple(_cap(parts, dec) for dec in sorted(roles.decoupling, key=lambda dec: dec.capacitor)),
        heats=tuple(_heats(parts)),
        entry=tuple(parts.number[ref] for ref in roles.power_entry if ref in parts.number),
        holes=tuple(sorted(_holes(board))),
        vias=tuple(sorted(_via_rooms(board, request))),
        blocks=(*blocks, *(None for _ in areas)),
        borders=borders,
        rows=tuple(_rows(parts, request.rows)),
        references=(*(footprint.reference for footprint in parts.listed), *(_KEEP_OUT for _ in areas)),
        turning_offsets=(*map(_turning_offset, parts.listed), *((0.0, 0.0) for _ in areas)),
        plug_room=request.plug_room,
    )


# --- the board -----------------------------------------------------------------------------------


def _outline(board: BoardGeometry) -> Rect:
    if board.outline is None or board.open_outline:
        raise RowProblemError(
            RowProblemReason.NO_OUTLINE, "the board has no closed outline, or an edge line that closes none"
        )
    box = board.outline.box
    whole = box.width * box.height
    missing = whole - board.outline.area + sum(cutout.area for cutout in board.cutouts)
    if missing > _MISSING * whole:
        raise RowProblemError(
            RowProblemReason.NOT_A_RECTANGLE,
            f"{100 * missing / whole:.1f} % of the box round the board's outline is missing or cut out; parts are put "
            f"into rows on a rectangular board, where at most {100 * _MISSING:g} % may be",
        )
    return _rect(box)


def _holes(board: BoardGeometry) -> Iterator[tuple[float, float]]:
    for hole in filter(is_hole, board.footprints):
        yield from ((_size(centre.x), _size(centre.y)) for centre in hole_centres(hole))


def _keep_outs(board: BoardGeometry, stands: Mapping[str, StandReason]) -> list[Polygon]:
    """The areas that bar parts: the board's own and those of parts that stand, each once.

    One of a part that moves goes with it and lies in its courtyard, else the part would stand.
    """
    zones = [
        *board.zones,
        *(zone for footprint in board.footprints if footprint.reference in stands for zone in footprint.zones),
    ]
    areas = [zone.polygons[0] for zone in zones if _bars_parts(zone)]
    # told apart by the room they take: one drawn twice, from another corner on, is one
    found = {(_rect(area.box), tuple(map(_rect, upright_boxes(area)))): area for area in areas}
    return [found[room] for room in sorted(found)]


def _bars_parts(zone: ZoneView) -> bool:
    bars = {"footprints", "pads"} & set(zone.keepout)
    return bool(bars and zone.polygons) and _takes_room(zone.polygons[0].box)


def _area(polygon: Polygon) -> RowPart:
    middle, size = _middle_and_size(polygon.box)
    return RowPart(
        role=PartRole.STANDS,
        kind=None,
        polar=False,
        long=PartLength.SQUARE,
        turn=0,
        at=middle,
        size=size,
        header=False,
        plug=None,
        low=False,
        mark=None,
        hole=False,
        keep_out=True,
        overhang=False,
        courtyard=_rectangles((polygon,), polygon.box.centre, upright_boxes),
        covers=_rectangles((polygon,), polygon.box.centre, upright_boxes),  # no plug asks for them
        outlines=(),
        pads=(),
        copper=(),
        faces=(),
        pad_box=None,
    )


def _via_rooms(board: BoardGeometry, request: RowRequest) -> Iterator[ViaRoom]:
    """What every pad keeps from each via: the engine knows no nets of vias, so the widest clearance holds for all."""
    nets = {pad.net for footprint in board.footprints for pad in footprint.pads}
    # a pad on no net has the net "", and the via keeps clear of that one too
    wide = {
        net: max(request.clearances.between(net, other) for other in (nets - {net}) | {""})
        for net in {via.view.net for via in request.vias}
    }
    for via in request.vias:
        x, y = _place(via.view.position)
        yield ViaRoom(x, y, _size(via.view.size / 2 + wide[via.view.net]))


# --- who is who ----------------------------------------------------------------------------------


class _Parts:
    """The board's parts in the order they are numbered, and what is asked of them more than once."""

    def __init__(self, board: BoardGeometry, roles: Roles, request: RowRequest) -> None:
        self.roles = roles
        self.hot = request.hot
        self.plug_room = request.plug_room
        self.listed: list[FootprintView] = sorted(
            (footprint for footprint in board.footprints if _has_extent(footprint)), key=part_order
        )
        self.number: dict[str, int] = {footprint.reference: n for n, footprint in enumerate(self.listed)}
        self.stands = standing(board, roles, request.hot, request.fixed)
        self.small = frozenset(dec.capacitor for dec in roles.decoupling if not dec.bulk)
        self.bulk = frozenset(dec.capacitor for dec in roles.decoupling if dec.bulk)
        self.odd = like_no_other(board, roles, request.hot)

    def role(self, reference: str) -> PartRole:
        if reference in self.stands:
            return PartRole.STANDS
        return PartRole.ALONE if reference in self.small else PartRole.FREE

    def kind(self, footprint: FootprintView) -> PartKind | None:
        return None if footprint.reference in self.odd else part_kind(footprint, self.bulk)

    def footprint(self, reference: str) -> FootprintView:
        return self.listed[self.number[reference]]


def _has_extent(footprint: FootprintView) -> bool:
    """It takes room; one with no drawing and no pad is a point, which the engine refuses."""
    return _takes_room(footprint.courtyard_box)


def _takes_room(box: Box) -> bool:
    return min(_middle_and_size(box)[1]) > 0


def _check_counts(parts: _Parts, areas: Sequence[Polygon]) -> None:
    count = len(parts.listed) + len(areas)
    if count > MOST_PARTS:
        raise RowProblemError(
            RowProblemReason.TOO_MANY_PARTS,
            f"the board has {count} parts and keep-out areas; at most {MOST_PARTS} can be put into rows",
        )
    moving = [footprint.reference for footprint in parts.listed if footprint.reference not in parts.stands]
    if len(moving) > MOST_MOVING:
        raise RowProblemError(
            RowProblemReason.TOO_MANY_MOVING,
            f"{len(moving)} parts would move; one list of moves holds at most {MOST_MOVING}. Lock or fix some",
        )
    shared = {reference for reference, count in Counter(moving).items() if count > 1}
    if shared:
        raise RowProblemError(
            RowProblemReason.SHARED_REFERENCE,
            f"more than one part is called {names(shared)}, so a move could not say which it means; give each its own "
            "reference, or fix them",
        )


# --- one part ------------------------------------------------------------------------------------


class _Tables:
    """The numbers given to nets, kinds and polar letters, each at its first use."""

    def __init__(self) -> None:
        self.nets: dict[str, int] = {}
        self.kinds: dict[PartKind, int] = {}
        self.families: dict[str, int] = {}

    def part(self, parts: _Parts, footprint: FootprintView, outline: Rect) -> RowPart:
        kind = parts.kind(footprint)
        middle, size = _middle_and_size(footprint.courtyard_box)
        header = part_kind(footprint, parts.bulk) == PIN_HEADERS
        role = parts.role(footprint.reference)
        met = shape_of(footprint)
        for pad in footprint.pads:
            if pad.net:
                self.nets.setdefault(pad.net, len(self.nets))
        return RowPart(
            role=role,
            kind=None if kind is None else self.kinds.setdefault(kind, len(self.kinds)),
            polar=has_two_ends(footprint),
            long=PartLength.SQUARE if header else _length(size),
            turn=round(footprint.angle / 90) % 4,
            at=middle,
            size=size,
            header=header,
            plug=room_of(footprint, parts.plug_room),
            low=is_low(footprint),
            mark=self._mark(footprint),
            hole=is_hole(footprint),
            keep_out=False,
            overhang=footprint.reference in parts.roles.overhang,
            courtyard=_rectangles(footprint.courtyards, footprint.courtyard_box.centre, upright_boxes),
            covers=tuple(dict.fromkeys(_from(box, footprint.courtyard_box.centre) for box in met.boxes)),
            outlines=tuple(_corners(outline, footprint.courtyard_box.centre) for outline in met.outlines),
            pads=self._links(footprint),
            copper=tuple(_from(pad.outline.box, footprint.courtyard_box.centre) for pad in _copper(footprint)),
            faces=self._faces(footprint),
            pad_box=None if role is PartRole.STANDS else _edge_room(footprint, outline),
        )

    def _mark(self, footprint: FootprintView) -> PolarMark | None:
        found = polarity(footprint)
        if found is None:
            return None
        return PolarMark(self.families.setdefault(found.letters, len(self.families)), found.quarter)

    def _links(self, footprint: FootprintView) -> tuple[LinkPad, ...]:
        """One pad for each place: the pads of a tab, one on the other, are one end of a link."""
        middle = footprint.courtyard_box.centre
        found: dict[tuple[float, float], LinkPad] = {}
        for pad in footprint.pads:
            if pad.net and not is_ground_net(pad.net):
                end = LinkPad(self.nets[pad.net], _size(pad.centre.x - middle.x), _size(pad.centre.y - middle.y))
                found.setdefault((round(pad.centre.x, _SAME_PLACE), round(pad.centre.y, _SAME_PLACE)), end)
        return tuple(found.values())

    def _faces(self, footprint: FootprintView) -> tuple[PadFace, ...]:
        return tuple(PadFace(self.nets[face.net], face.quarter) for face in net_faces(footprint))


def _length(size: tuple[float, float]) -> PartLength:
    width, height = size
    if max(size) < _SQUARE * min(size):
        return PartLength.SQUARE
    return PartLength.UPRIGHT if height > width else PartLength.LEVEL


def _copper(footprint: FootprintView) -> list[PadView]:
    return [pad for pad in footprint.pads if pad_sides(pad)]


def _edge_room(footprint: FootprintView, outline: Rect) -> EdgeRoom | None:
    copper = _copper(footprint)
    if not copper:
        return None
    box = Box.around(point for pad in copper for point in pad.outline.points)
    room = min(
        PAD_EDGE_DISTANCE + _SPARE,
        box.x0 - outline.x0,
        box.y0 - outline.y0,
        outline.x1 - box.x1,
        outline.y1 - box.y1,
    )
    return EdgeRoom(_size(room), *_from(box, footprint.courtyard_box.centre))


# --- what parts keep to each other ---------------------------------------------------------------


def _cap(parts: _Parts, dec: Decoupling) -> RowCap:
    capacitor, served = parts.footprint(dec.capacitor), parts.footprint(dec.serves.reference)
    pad, pin = last_pad(capacitor, dec.supply_pad), last_pad(served, dec.serves.pad)
    gap = polygon_distance(pad.outline, pin.outline)
    pad_round, pin_round = _corner(pad.outline), _corner(pin.outline)
    return RowCap(
        part=parts.number[dec.capacitor],
        serves=parts.number[dec.serves.reference],
        limit=_size(max(gap, _BULK_NEAR) if dec.bulk else gap),
        bulk=dec.bulk,
        pad=_from(_less(pad.outline.box, pad_round), capacitor.courtyard_box.centre),
        pin=_from(_less(pin.outline.box, pin_round), served.courtyard_box.centre),
        round=_size(pad_round + pin_round),
    )


def _corner(outline: Polygon) -> float:
    """The radius of a pad's corners, told by the area they lack: four corners lack ``(4 - pi) r^2``."""
    box = outline.box
    lacks = max(0.0, box.width * box.height - outline.area)
    return min(sqrt(lacks / (4 - pi)), box.width / 2, box.height / 2)


def _less(box: Box, margin: float) -> Box:
    return Box(box.x0 + margin, box.y0 + margin, box.x1 - margin, box.y1 - margin)


def _heats(parts: _Parts) -> Iterator[HeatLimit]:
    """What the lint keeps from heat: precision parts and electrolytic capacitors that are not hot themselves."""
    harmed = [
        footprint
        for footprint in parts.listed
        if footprint.reference not in parts.hot
        and (footprint.reference in parts.roles.precision_analog or polarised_kind(footprint) == "polarised capacitor")
    ]
    for hot in sorted(ref for ref in parts.hot if ref in parts.number):
        for footprint in harmed:
            gap = min(
                polygon_distance(one, other)
                for one in footprint.courtyards
                for other in parts.footprint(hot).courtyards
            )
            limit = min(THERMAL_DISTANCE + _SPARE, gap)
            yield HeatLimit(parts.number[footprint.reference], parts.number[hot], round(limit, _HEAT_PLACES))


def _blocks(
    board: BoardGeometry, roles: Roles, parts: _Parts
) -> tuple[tuple[int | None, ...], tuple[BlockBorder, ...]]:
    members = grouped_parts(roles, board)
    number = {block: n for n, block in enumerate(sorted(members))}
    block_of = {footprint.reference: number[block] for block, listed in members.items() for footprint in listed}
    borders = (
        BlockBorder(parts.number[ref], number[block])
        for ref, block in bordered_blocks(roles, members)
        if ref in parts.number
    )
    return tuple(block_of.get(footprint.reference) for footprint in parts.listed), tuple(sorted(borders))


def _rows(parts: _Parts, rows: Iterable[Sequence[str]]) -> Iterator[tuple[int, ...]]:
    named: set[str] = set()
    for row in rows:
        if not row:
            raise RowProblemError(RowProblemReason.BAD_ROW, "a row names no part")
        for reference in row:
            _check_named(parts, reference, named)
            named.add(reference)
        yield tuple(parts.number[reference] for reference in row)


def _check_named(parts: _Parts, reference: str, named: set[str]) -> None:
    if reference not in parts.number:
        fault = "is not on the board"
    elif reference in named:
        fault = "is named twice"
    elif reference in parts.stands:
        fault = f"stays where it is ({parts.stands[reference].value})"
    elif reference in parts.small:
        fault = "stands at the pin it decouples and joins no row"
    else:
        return
    raise RowProblemError(RowProblemReason.BAD_ROW, f"no row can hold {reference}: it {fault}")


# --- numbers -------------------------------------------------------------------------------------


def _rectangles(pieces: Iterable[Polygon], middle: Point, cut: Callable[[Polygon], list[Box]]) -> tuple[Rect, ...]:
    return tuple(dict.fromkeys(_from(box, middle) for piece in pieces for box in cut(piece)))


def _middle_and_size(box: Box) -> tuple[tuple[float, float], tuple[float, float]]:
    return _place(box.centre), (_size(box.width), _size(box.height))


def _place(point: Point) -> tuple[float, float]:
    return round(point.x, _PLACES), round(point.y, _PLACES)


def _turning_offset(footprint: FootprintView) -> tuple[float, float]:
    middle, pivot = footprint.courtyard_box.centre, footprint.turns_about
    return round(middle.x - pivot.x, _OFFSETS) + 0.0, round(middle.y - pivot.y, _OFFSETS) + 0.0


def _size(length: float) -> float:
    return round(length, _SIZES)


def _rect(box: Box) -> Rect:
    return Rect(box.x0, box.y0, box.x1, box.y1)


def _corners(outline: Polygon, middle: Point) -> tuple[tuple[float, float], ...]:
    """The outline as it lies from a part's middle; the way to a near part turns fast, so it is told finely."""
    return tuple((round(p.x - middle.x, _PLACES), round(p.y - middle.y, _PLACES)) for p in outline.points)


def _from(box: Box, middle: Point) -> Rect:
    """The box as it lies from a part's middle."""
    return Rect(_size(box.x0 - middle.x), _size(box.y0 - middle.y), _size(box.x1 - middle.x), _size(box.y1 - middle.y))
