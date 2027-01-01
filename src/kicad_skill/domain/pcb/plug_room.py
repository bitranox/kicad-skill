"""How much room is kept free beside each part something is plugged into, and which pairs of parts lack it.

The room comes from the table (:mod:`~kicad_skill.domain.pcb.plug_families`), or is one number for every plug where the
caller names one. It turns with the part: what the table asks for at the short ends stays at the short ends. The
courtyard tells which sides are the long ones; where it does not, the larger room holds on all four.

A neighbour is measured by its outline, round and slanted ones and those of parts at an odd angle included. Where the
room at the ends and that at the sides are unlike, it is that of the direction in which the neighbour takes up the
largest share of it.

The search that puts parts into rows is written in another language and prices the same rooms: it is handed the numbers
of :func:`room_of` and :func:`~kicad_skill.domain.pcb.plug_families.is_low` and the shapes of :func:`shape_of`, and has
twins of :func:`wanted_room` and :func:`~kicad_skill.domain.pcb.polygon.nearest_vector`.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from itertools import combinations, product
from typing import TYPE_CHECKING, Final, NamedTuple

from kicad_skill.domain.pcb.lint_support import is_hole
from kicad_skill.domain.pcb.plug_families import is_low, plug_family
from kicad_skill.domain.pcb.polygon import (
    covering_boxes,
    flatten_circle,
    is_level,
    nearest_vector,
    point_polygon_distance,
    polygon_distance,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator, Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry, FootprintView
    from kicad_skill.domain.pcb.plug_families import PlugFamily
    from kicad_skill.domain.pcb.polygon import Box, Polygon

__all__ = [
    "MOST_BESIDE_LOW",
    "AxisRoom",
    "PlugLack",
    "PlugRoom",
    "PlugShape",
    "PlugShortfall",
    "PlugShortfalls",
    "plug_shortfalls",
    "room_of",
    "shape_of",
    "wanted_room",
]

#: The most room a plug wants beside a low part, mm; less where the family needs less.
MOST_BESIDE_LOW: Final = 1.5
_LONG: Final = 1.3  # a courtyard less long than this times its width does not tell its long sides
_TOUCHING: Final = 1e-6  # mm
_ROUNDING: Final = 0.005  # mm of missing room that is rounding
_RIM: Final = 0.01  # mm the straight pieces of a hole's rim may lie inside it
_QUARTER: Final = 90.0  # degrees
_ANGLE_SLACK: Final = 0.01  # degrees: a turn written rounded is still a quarter
_PLACES: Final = 4  # of a length, mm: finer than KiCad's files need, coarser than the noise of a turn
_TWO_ROWS: Final = re.compile(r"_0?2x(\d+)")
#: Of two rows, a part with no more columns than this can be longer across its rows than along them.
_FEW_COLUMNS: Final = 2
_FEW_SMD_COLUMNS: Final = 4  # with pads that stand out at both long sides


class AxisRoom(NamedTuple):
    """Room to keep free on both sides of a part, mm: along x and along y as it lies on the board."""

    x: float
    y: float


class PlugRoom(NamedTuple):
    """The room one part's plug needs, by what stands beside it."""

    beside_tall: AxisRoom
    beside_low: AxisRoom


class PlugShape(NamedTuple):
    """A part as a plug beside it meets it.

    Attributes:
        boxes: what is level and upright of its courtyard, cut both ways (:func:`covering_boxes`).
        outlines: every piece with a slanted or a round side, and the rim of a mounting hole.
    """

    boxes: tuple[Box, ...]
    outlines: tuple[Polygon, ...]


@dataclass(frozen=True, order=True)
class PlugShortfall:
    """Two parts nearer to each other than a plug of one of them needs.

    Attributes:
        first: the reference that sorts first.
        second: the other one.
        missing: how much of the room is missing, mm.
        wanted: the room asked for between the two, mm. Where both have a plug it is that of the one that lacks more.
        plug: the reference of the part whose plug asks for it.
        family: the name of that part's row in the table.
    """

    first: str
    second: str
    missing: float
    wanted: float
    plug: str
    family: str


@dataclass(frozen=True, order=True)
class PlugLack:
    """What one plug lacks in all.

    Attributes:
        plug: the part it goes into; parts of one reference are one.
        family: the name of that part's row in the table.
        missing: its own room missing beside each neighbour, where at least one of the two can move, added up, mm.
    """

    plug: str
    family: str
    missing: float


@dataclass(frozen=True)
class PlugShortfalls:
    """What a board lacks of plug room.

    Attributes:
        movable: the pairs with at least one part that can move, sorted.
        standing: those where both parts stand, which no move can mend, sorted.
        lacks: each plug that lacks room beside a part of ``movable``, by its reference. A pair tells of the plug that
            lacks more; here each of two plugs has its own.
    """

    movable: tuple[PlugShortfall, ...]
    standing: tuple[PlugShortfall, ...]
    lacks: tuple[PlugLack, ...]

    @property
    def missing(self) -> float:
        """The room missing in all at the pairs that can be mended, mm."""
        return sum((pair.missing for pair in self.movable), 0.0)


# --- the room of one part ------------------------------------------------------------------------


def room_of(footprint: FootprintView, asked: float | None) -> PlugRoom | None:
    """The room the plug of one part needs as it lies on the board; ``None`` when it needs none.

    Args:
        footprint: the part.
        asked: one room for every plug, on every side and beside every neighbour, mm; ``None`` for the table's.
    """
    family = plug_family(footprint)
    if family is None:
        return None
    if asked is not None:
        return PlugRoom(AxisRoom(asked, asked), AxisRoom(asked, asked))
    tall = _along_the_axes(footprint, family)
    low = AxisRoom(*(min(room, MOST_BESIDE_LOW) for room in tall)) if family.over_low else tall
    return PlugRoom(tall, low)


def _along_the_axes(footprint: FootprintView, family: PlugFamily) -> AxisRoom:
    sides, ends = family.sides.room, family.ends.room
    box = footprint.courtyard_box
    width, height = round(box.width, _PLACES), round(box.height, _PLACES)
    if min(width, height) * _LONG > max(width, height) or not _tells_its_long_sides(footprint):
        return AxisRoom(max(sides, ends), max(sides, ends))
    return AxisRoom(ends, sides) if width > height else AxisRoom(sides, ends)


def _tells_its_long_sides(footprint: FootprintView) -> bool:
    """Not askew on the board, and not so short a part of two rows that it is longer across them."""
    if abs(footprint.angle - round(footprint.angle / _QUARTER) * _QUARTER) > _ANGLE_SLACK:
        return False
    rows = _TWO_ROWS.search(footprint.fp_id)
    return rows is None or int(rows[1]) > (_FEW_SMD_COLUMNS if footprint.smd else _FEW_COLUMNS)


# --- the room between two parts ------------------------------------------------------------------


def wanted_room(room: AxisRoom, beside: float, above: float) -> float:
    """The room that holds between two boxes ``beside`` apart along x and ``above`` along y, mm.

    Less than 0 is an overlap along that axis. Past a corner the room goes over from the one to the other as an ellipse
    does. For boxes that touch or overlap the axis on which they are further apart decides.

    Example:
        >>> room = AxisRoom(1.0, 3.0)
        >>> wanted_room(room, 0.5, -2), wanted_room(room, -2, 0.5), wanted_room(room, -1, -1)
        (1.0, 3.0, 3.0)
        >>> round(wanted_room(room, 0.6, 0.8), 3)
        1.523
    """
    if room.x == room.y:
        return room.x
    if min(beside, above) > 0 and max(beside, above) > _TOUCHING:
        return math.hypot(beside, above) / math.hypot(beside / room.x, above / room.y)
    if abs(beside - above) <= _TOUCHING:
        return max(room)
    return room.x if beside > above else room.y


def plug_shortfalls(board: BoardGeometry, standing: Collection[str], plug_room: float | None) -> PlugShortfalls:
    """Every pair of parts nearer to each other than a plug of one of them needs.

    The distance is that of the courtyards; less than 0.005 mm too little is rounding. Parts on the other side of the
    board and mounting holes count as neighbours like all others.

    Args:
        board: the board.
        standing: the references of the parts that stay (:func:`~kicad_skill.domain.pcb.part_kinds.standing`).
        plug_room: one room for every plug, mm, or ``None`` for the table's.
    """
    parts = sorted((_Part.of(footprint, plug_room) for footprint in board.footprints), key=lambda part: part.reference)
    movable: list[PlugShortfall] = []
    still: list[PlugShortfall] = []
    own: dict[str, list[tuple[float, str]]] = {}
    for one, other in combinations(parts, 2):
        lacks = [*_lack(one, other), *_lack(other, one)]
        if lacks:
            missing, wanted, plug, family = max(lacks, key=lambda lack: lack[:2])
            both_stand = one.reference in standing and other.reference in standing
            pair = PlugShortfall(one.reference, other.reference, missing, wanted, plug, family)
            (still if both_stand else movable).append(pair)
            for less, _, its_plug, its_family in () if both_stand else lacks:
                own.setdefault(its_plug, []).append((less, its_family))
    return PlugShortfalls(
        movable=tuple(sorted(movable)),
        standing=tuple(sorted(still)),
        lacks=tuple(_in_all(its_plug, sorted(own[its_plug])) for its_plug in sorted(own)),
    )


def _in_all(plug: str, lacks: Sequence[tuple[float, str]]) -> PlugLack:
    """``lacks`` rising: added in one order, so that the same pairs make the same figure whatever the file's order."""
    return PlugLack(plug, lacks[-1][1], sum(missing for missing, _ in lacks))


@dataclass(frozen=True)
class _Part:
    """A part with what every pair asks of it."""

    footprint: FootprintView
    box: Box
    room: PlugRoom | None
    low: bool

    @classmethod
    def of(cls, footprint: FootprintView, plug_room: float | None) -> _Part:
        return cls(footprint, footprint.courtyard_box, room_of(footprint, plug_room), is_low(footprint))

    @property
    def reference(self) -> str:
        return self.footprint.reference


def _lack(one: _Part, other: _Part) -> Iterator[tuple[float, float, str, str]]:
    """What the plug of ``one`` lacks beside ``other``: how much, of which room, whose plug, of which family."""
    if one.room is None:
        return
    room = one.room.beside_low if other.low else one.room.beside_tall
    beside, above = _gaps(one.box, other.box)
    if beside >= room.x or above >= room.y:
        return
    missing, wanted = _missing(room, one.footprint, other.footprint)
    family = plug_family(one.footprint)
    if missing > _ROUNDING and family is not None:
        yield missing, wanted, one.reference, family.name


def _missing(room: AxisRoom, one: FootprintView, other: FootprintView) -> tuple[float, float]:
    """How much is missing of ``room``, and the room itself in the direction in which most is."""
    if room.x == room.y:
        return room.x - max(0.0, _apart(one, other)), room.x
    mine, theirs = shape_of(one), shape_of(other)
    lacks = [_between_boxes(room, a, b) for a, b in product(mine.boxes, theirs.boxes)]
    lacks += [_between_outlines(room, a, b) for a, b in product(mine.outlines, _all_outlines(theirs))]
    lacks += [_between_outlines(room, a.polygon(), b) for a, b in product(mine.boxes, theirs.outlines)]
    return max(lacks)


def _apart(one: FootprintView, other: FootprintView) -> float:
    if is_hole(other):  # its middle keeps the room and its radius
        middle = other.courtyard_box.centre
        return min(point_polygon_distance(middle, shape) for shape in one.courtyards) - _radius(other)
    return min(polygon_distance(a, b) for a, b in product(one.courtyards, other.courtyards))


def shape_of(footprint: FootprintView) -> PlugShape:
    """A part as a plug beside it meets it: a mounting hole is round, whatever its courtyard is drawn as."""
    if is_hole(footprint):
        return PlugShape((), (flatten_circle(footprint.courtyard_box.centre, _radius(footprint), sagitta=_RIM),))
    level = [shape for shape in footprint.courtyards if is_level(shape)]
    slanted = tuple(shape for shape in footprint.courtyards if not is_level(shape))
    return PlugShape(tuple(box for shape in level for box in covering_boxes(shape)), slanted)


def _radius(hole: FootprintView) -> float:
    return max(hole.courtyard_box.width, hole.courtyard_box.height) / 2


def _all_outlines(shape: PlugShape) -> tuple[Polygon, ...]:
    return (*shape.outlines, *(box.polygon() for box in shape.boxes))


def _between_boxes(room: AxisRoom, one: Box, other: Box) -> tuple[float, float]:
    beside, above = _gaps(one, other)
    wanted = wanted_room(room, beside, above)
    return wanted - math.hypot(max(0.0, beside), max(0.0, above)), wanted


def _between_outlines(room: AxisRoom, one: Polygon, other: Polygon) -> tuple[float, float]:
    """The same between two outlines: the way that takes up the largest share of the room decides."""
    beside, above = _gaps(one.box, other.box)
    if math.hypot(max(0.0, beside) / room.x, max(0.0, above) / room.y) >= 1:
        return 0.0, 0.0
    way = nearest_vector(one, other, along=room)
    if way is None or math.hypot(way.x, way.y) <= _TOUCHING:
        wanted = wanted_room(room, beside, above)
        return wanted, wanted
    apart = math.hypot(way.x, way.y)
    wanted = apart / math.hypot(way.x / room.x, way.y / room.y)
    return wanted - apart, wanted


def _gaps(one: Box, other: Box) -> tuple[float, float]:
    """How far apart two boxes lie along x and along y; less than 0 where they overlap."""
    return max(other.x0 - one.x1, one.x0 - other.x1), max(other.y0 - one.y1, one.y0 - other.y1)
