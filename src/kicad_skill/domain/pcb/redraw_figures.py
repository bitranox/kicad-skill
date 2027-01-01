"""How the tracks of a board look, in figures: vias, lengths, 45s, narrow gaps, slanted pads and bent branches.

Taken from the board before and after a drawing, the same way, so the two can be compared. Only the signal and supply
tracks count: a net a zone pours is a ground here, and its vias and tracks are the pour's.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from itertools import combinations, pairwise
from typing import TYPE_CHECKING, NamedTuple

from kicad_skill.domain.pcb.keep_clear import Shape, disc_shape, filled_shape, on_layer, own_copper, track_shape
from kicad_skill.domain.pcb.polygon import (
    Box,
    Point,
    arc_direction,
    flatten_arc,
    point_segment_distance,
    segment_distance,
)
from kicad_skill.domain.pcb.zones import COPPER_LAYERS

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from kicad_skill.domain.pcb.geometry import BoardGeometry, TrackView
    from kicad_skill.domain.pcb.pads import PadView

__all__ = ["LEAST_GAP", "Gap", "Spot", "TrackFigures", "track_figures"]

#: A gap under this is told, mm.
LEAST_GAP = 0.5
#: A direction this near another is the same, degrees; rounded coordinates turn a line a little.
_SAME_WAY = 1.0
#: An arc that has turned no further than this where it crosses the edge of a pad is not told, degrees. It has moved
#: aside by 1.5 % of its radius there, 0.05 mm on the widest arc ``round-bends`` makes: it looks like the straight it
#: starts from. A straight that slants as little runs aside for all its length and shows.
_EASED = 10.0
#: How far the pieces an arc is told by may lie off it, mm.
_FINE = 1e-4
#: Two ends nearer than this meet, mm.
_MEET = 1e-3
_ARMS = 3


@dataclass(frozen=True)
class Spot:
    """A place on a track of ``net``."""

    net: str
    layer: str
    x: float
    y: float


@dataclass(frozen=True)
class Gap:
    """Where a track or a via of ``net`` comes nearest to something of another net, or a via to a pad of its own.

    Attributes:
        net: its net.
        layer: the layer, a via's gap being told on the front.
        other: what is there: ``pad U1.3``, ``via SCL`` or ``track SCL``.
        gap: the room between the two, mm.
        x: where it is on the track or via, mm.
        y: where it is on the track or via, mm.
    """

    net: str
    layer: str
    other: str
    gap: float
    x: float
    y: float


@dataclass(frozen=True)
class TrackFigures:
    """The figures of a board.

    Attributes:
        vias: the vias of nets no zone pours.
        length: how long their tracks are, mm.
        length_back: how much of it is on the back, mm.
        longest_45: the longest straight at 45 degrees, mm.
        gaps: the gaps under :data:`LEAST_GAP`, the narrowest first; one for each track net, layer and neighbour.
        slanted_pads: where a track crosses the edge of its own pad at another angle than 0 or 90 degrees, an arc by
            more than 10.
        slanted_branches: where a track branches off at another angle than 90 degrees.
    """

    vias: int
    length: float
    length_back: float
    longest_45: float
    gaps: tuple[Gap, ...]
    slanted_pads: tuple[Spot, ...]
    slanted_branches: tuple[Spot, ...]


def track_figures(board: BoardGeometry) -> TrackFigures:
    """The figures of ``board``."""
    grounds = {zone.net for zone in board.zones if zone.is_pour and zone.net}
    tracks = [track for track in board.tracks if track.net not in grounds]
    lengths = [(track, _length(track)) for track in tracks]
    return TrackFigures(
        vias=sum(via.net not in grounds for via in board.vias),
        length=round(sum(length for _, length in lengths), 2),
        length_back=round(sum(length for track, length in lengths if track.layer == COPPER_LAYERS[1]), 2),
        longest_45=round(max((n for track, n in lengths if not track.is_arc and _is_slanted(track)), default=0.0), 2),
        gaps=_gaps(board, tracks, grounds),
        slanted_pads=tuple(_slanted_pads(board, tracks)),
        slanted_branches=tuple(_slanted_branches(board, tracks)),
    )


def _length(track: TrackView) -> float:
    return sum(math.dist((a.x, a.y), (b.x, b.y)) for a, b in pairwise(track.points))


def _way(start: Point, end: Point) -> float:
    return math.degrees(math.atan2(end.y - start.y, end.x - start.x))


def _off_square(angle: float) -> float:
    """How far ``angle`` is off the next multiple of 90 degrees.

    Example:
        >>> _off_square(91.0), _off_square(-45.0), _off_square(179.5)
        (1.0, 45.0, 0.5)
    """
    return abs((angle + 45.0) % 90.0 - 45.0)


def _is_slanted(track: TrackView) -> bool:
    return _off_square(_way(track.start, track.end)) > 45.0 - _SAME_WAY


# --- gaps


class _Copper(NamedTuple):
    """A track, a via or a pad on one layer; ``rank`` orders the first two before each other: tracks, then vias."""

    rank: int
    net: str
    name: str
    shape: Shape


def _gaps(board: BoardGeometry, tracks: Iterable[TrackView], grounds: set[str]) -> tuple[Gap, ...]:
    drawn = list(tracks)
    vias = [via for via in board.vias if via.net not in grounds]
    pads = [(f"{part.reference}.{pad.number}", pad) for part in board.footprints for pad in part.pads if pad.is_copper]
    found: dict[tuple[str, str, str], Gap] = {}
    for layer in COPPER_LAYERS:
        copper = [
            *(_Copper(0, one.net, f"track {one.net}", track_shape(one, 0.0)) for one in drawn if one.layer == layer),
            *(_Copper(1, one.net, f"via {one.net}", disc_shape(one.position, one.size, 0.0)) for one in vias),
        ]
        near = [
            _Copper(2, pad.net, name, filled_shape(pad.outline, 0.0))
            for name, pad in pads
            if on_layer(pad.layers, layer)
        ]
        for one in copper:
            for other in (*copper, *near):
                gap = _gap(one, other, layer)
                if gap is not None:
                    key = (gap.net, layer, gap.other)
                    found[key] = min(gap, found.get(key, gap), key=lambda told: told.gap)
    return tuple(sorted(_once(found.values()), key=lambda gap: (gap.gap, gap.net, gap.layer, gap.other)))


def _once(gaps: Iterable[Gap]) -> Iterator[Gap]:
    """``gaps`` without those told for the back that are the same on the front: between vias and plated pads."""
    front: set[tuple[object, ...]] = set()
    for gap in gaps:
        here = (gap.net, gap.other, gap.gap, gap.x, gap.y)
        if gap.layer == COPPER_LAYERS[0]:
            front.add(here)
        elif here in front:
            continue
        yield gap


def _gap(one: _Copper, other: _Copper, layer: str) -> Gap | None:
    """The gap from ``one`` to ``other`` when it is narrow and theirs to tell in this order."""
    is_pad, is_own = other.rank > 1, one.net == other.net
    if is_own and not (is_pad and one.rank == 1):
        return None
    if not is_pad and (one.rank, one.net) > (other.rank, other.net):
        return None
    box = one.shape.box
    grown = Box(box.x0 - LEAST_GAP, box.y0 - LEAST_GAP, box.x1 + LEAST_GAP, box.y1 + LEAST_GAP)
    if not grown.overlaps(other.shape.box):
        return None
    room, at = _nearest(one.shape, other.shape)
    if room >= LEAST_GAP or (is_own and room <= 0):
        return None
    name = f"{'own ' if is_own else ''}{'pad ' if is_pad else ''}{other.name}"
    return Gap(one.net, layer, name, round(room, 3), round(at.x, 3), round(at.y, 3))


def _nearest(one: Shape, other: Shape) -> tuple[float, Point]:
    """The room between two shapes, never below 0, and where ``one`` is nearest to the other."""
    inside = next((at for at, _ in one.lines if other.solid is not None and other.solid.contains(at)), None)
    if inside is not None:
        return 0.0, inside
    away, place = min(
        (segment_distance(a, b, c, d), index)
        for index, ((a, b), (c, d)) in enumerate((mine, its) for mine in one.lines for its in other.lines)
    )
    (a, b), (c, d) = one.lines[place // len(other.lines)], other.lines[place % len(other.lines)]
    at = min((a, b, _foot(c, a, b), _foot(d, a, b)), key=lambda point: point_segment_distance(point, c, d))
    return max(0.0, away - one.half - other.half), at


def _foot(point: Point, a: Point, b: Point) -> Point:
    """The place on the straight from ``a`` to ``b`` nearest to ``point``."""
    dx, dy = b.x - a.x, b.y - a.y
    square = dx * dx + dy * dy
    share = min(1.0, max(0.0, ((point.x - a.x) * dx + (point.y - a.y) * dy) / square)) if square else 0.0
    return Point(a.x + share * dx, a.y + share * dy)


# --- angles


def _slanted_pads(board: BoardGeometry, tracks: Iterable[TrackView]) -> Iterator[Spot]:
    pads: dict[str, list[PadView]] = defaultdict(list)
    for part in board.footprints:
        for pad in part.pads:
            pads[pad.net].append(pad)
    for track in tracks:
        for pad in pads[track.net]:
            if not on_layer(pad.layers, track.layer):
                continue
            for a, b in pairwise(_line(track)):
                if pad.outline.contains(a) != pad.outline.contains(b):
                    at = _crossing(pad, a, b)
                    way = _direction(track, at)
                    if min(_off_square(way), _off_square(way + pad.angle)) > (_EASED if track.is_arc else _SAME_WAY):
                        yield Spot(track.net, track.layer, round(at.x, 3), round(at.y, 3))


def _line(track: TrackView) -> tuple[Point, ...]:
    """The middle line of ``track``, an arc in short pieces."""
    return track.points if track.mid is None else flatten_arc(track.start, track.mid, track.end, sagitta=_FINE)


def _direction(track: TrackView, at: Point) -> float:
    """Which way ``track`` runs at ``at``, a point on it, degrees."""
    if track.mid is None:
        return _way(track.start, track.end)
    return arc_direction(track.start, track.mid, track.end, at)


def _crossing(pad: PadView, a: Point, b: Point) -> Point:
    """Where the straight from ``a`` to ``b`` crosses the edge of ``pad``, to a thousandth of a millimetre."""
    inside = pad.outline.contains(a)
    while math.dist((a.x, a.y), (b.x, b.y)) > _MEET / 2:
        middle = Point((a.x + b.x) / 2, (a.y + b.y) / 2)
        a, b = (middle, b) if pad.outline.contains(middle) == inside else (a, middle)
    return a


def _slanted_branches(board: BoardGeometry, tracks: Iterable[TrackView]) -> Iterator[Spot]:
    together: dict[tuple[str, str], list[TrackView]] = defaultdict(list)
    for track in tracks:
        together[track.net, track.layer].append(track)
    for (net, layer), own in sorted(together.items()):
        held = own_copper(board, net, layer)
        ends = dict.fromkeys(Point(round(end.x, 3), round(end.y, 3)) for one in own for end in (one.start, one.end))
        for at in ends:
            ways = [way for track in own for way in _ways_from(at, track)]
            if len(ways) < _ARMS or any(copper.covers(at) for copper in held):
                continue
            if any(_off_square(one - other) > _SAME_WAY for one, other in combinations(ways, 2)):
                yield Spot(net, layer, at.x, at.y)


def _ways_from(at: Point, track: TrackView) -> Iterator[float]:
    """The directions ``track`` leaves ``at`` in: none when it does not touch it, two when it runs through."""
    if min(point_segment_distance(at, a, b) for a, b in pairwise(_line(track))) > _MEET:
        return
    way = _direction(track, at)
    for end, ahead in ((track.end, way), (track.start, way + 180)):
        if math.dist((at.x, at.y), (end.x, end.y)) > _MEET:
            yield ahead
