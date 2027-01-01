"""How far a signal track runs from the next ground via, and where one more via would serve the far places.

The current of a signal comes back in the ground under it; where it changes the side it needs a ground via near. The
lattice (:mod:`~kicad_skill.domain.pcb.ground_lattice`) leaves gaps where parts stand close, so the points of the signal
tracks further than :data:`FAR` from any ground via are looked at once more, one by one, by the lattice's own rules.

A track is read as pieces of half a millimetre, each by its middle on the track's centre line. A plated ground pad
joins both sides as a via does and counts as one.
"""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from dataclasses import dataclass
from heapq import heapify, heappop, heappush
from itertools import pairwise
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.ground_lattice import rounded_place
from kicad_skill.domain.pcb.keep_clear import on_layer
from kicad_skill.domain.pcb.polygon import Point
from kicad_skill.domain.pcb.roles import is_ground_net
from kicad_skill.domain.pcb.zones import COPPER_LAYERS

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterator, Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.ground_lattice import ViaRoom

__all__ = ["FAR", "TrackPiece", "TrackWay", "far_track_places", "signal_pieces", "track_way"]

#: A point of a signal track further than this from every ground via is far, mm.
FAR = 3.0
_PIECE = 0.5  # the length a track is cut into, mm
_RASTER = 0.05  # the places lie on this, finer than the lattice slides: where room is short every place counts
_EPSILON = 1e-6


@dataclass(frozen=True)
class TrackPiece:
    """A piece of a signal track: its net, its middle and its length, mm."""

    net: str
    at: Point
    length: float


@dataclass(frozen=True)
class TrackWay:
    """The ways from the signal tracks of a board to the next ground via, mm.

    Attributes:
        median: the middle one.
        worst: the longest.
        net: the net of the track with the longest way.
        at: where on it.
        far: the length of all signal tracks that is further than :data:`FAR` from a ground via.
    """

    median: float
    worst: float
    net: str
    at: Point
    far: float


def signal_pieces(board: BoardGeometry, grounds: Collection[str]) -> tuple[TrackPiece, ...]:
    """The tracks of ``board`` on no ground, cut into pieces; ``grounds`` are grounds whatever their name."""
    return tuple(
        piece
        for track in board.tracks
        if track.net and track.net not in grounds and not is_ground_net(track.net)
        for start, end in pairwise(track.points)
        for piece in _cut(track.net, start, end)
    )


def _cut(net: str, start: Point, end: Point) -> Iterator[TrackPiece]:
    length = math.dist((start.x, start.y), (end.x, end.y))
    count = max(1, round(length / _PIECE))
    for k in range(count):
        share = (k + 0.5) / count
        yield TrackPiece(
            net, Point(start.x + (end.x - start.x) * share, start.y + (end.y - start.y) * share), length / count
        )


def _joints(board: BoardGeometry, grounds: Collection[str]) -> list[Point]:
    """Where a ground via or a plated ground pad joins the outer layers."""

    def counts(net: str, layers: tuple[str, ...]) -> bool:
        return (net in grounds or is_ground_net(net)) and all(on_layer(layers, layer) for layer in COPPER_LAYERS)

    vias = [via.position for via in board.vias if counts(via.net, via.layers)]
    pads = (pad for fp in board.footprints for pad in fp.pads if pad.drill is not None and pad.is_copper)
    return vias + [pad.centre for pad in pads if counts(pad.net, pad.layers)]


def _way(at: Point, joints: Sequence[Point]) -> float:
    return min((math.dist((at.x, at.y), (joint.x, joint.y)) for joint in joints), default=math.inf)


def track_way(board: BoardGeometry, grounds: Collection[str]) -> TrackWay | None:
    """The ways from the signal tracks of ``board`` to its ground vias; ``None`` without a signal track or ground via.

    Example:
        >>> from kicad_skill.domain.pcb.geometry import read_board
        >>> track = '(segment (start 0 0) (end 4 0) (width 0.2) (layer "F.Cu") (net "SIG"))'
        >>> via = '(via (at 0 0) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "GND"))'
        >>> way = track_way(read_board(f"(kicad_pcb {track} {via})"), ("GND",))
        >>> (way.median, way.worst, way.net, way.far)
        (2.0, 3.75, 'SIG', 1.0)
    """
    pieces, joints = signal_pieces(board, grounds), _joints(board, grounds)
    if not pieces or not joints:
        return None
    ways = [_way(piece.at, joints) for piece in pieces]
    worst = max(range(len(pieces)), key=lambda i: (ways[i], pieces[i].net, -pieces[i].at.y, -pieces[i].at.x))
    far = sum(piece.length for piece, way in zip(pieces, ways, strict=True) if way > FAR + _EPSILON)
    return TrackWay(statistics.median(ways), ways[worst], pieces[worst].net, pieces[worst].at, far)


def far_track_places(
    board: BoardGeometry, grounds: Collection[str], room: ViaRoom, held: Callable[[Point, str], bool]
) -> tuple[tuple[Point, str], ...]:
    """Places for one more ground via each, and its net, for the far points of the signal tracks of ``board``.

    The place that serves the most far points comes first, then the one nearest to those it serves, then the one
    furthest up and to the left; then the points still far are looked at again. Each place serves one at least, so
    there are no more places than far points. A far point no free place is near enough to gets none.

    Args:
        board: the board, with every via that counts.
        grounds: the ground nets of the run.
        room: where a via may stand; the places given are filled in.
        held: whether the filled pour of a net holds a via at a place.
    """
    joints = _joints(board, grounds)
    far = sorted({(p.at.x, p.at.y) for p in signal_pieces(board, grounds) if _way(p.at, joints) > FAR + _EPSILON})
    serves = _candidates(far)
    order = [(_rank(place, points), place) for place, points in serves.items()]
    heapify(order)
    given: list[tuple[Point, str]] = []
    left = set(far)
    while left and order:
        rank, at = heappop(order)
        points = [point for point in serves[at] if point in left]
        if not points:
            continue
        # a place only falls back as others serve its points, so it is ranked anew when its turn comes
        if (now := _rank(at, points)) != rank:
            heappush(order, (now, at))
            continue
        net = room.free_for(at)
        if net is not None and held(at, net):
            room.stand(at, net)
            given.append((at, net))
            left.difference_update(points)
    return tuple(given)


def _candidates(far: Sequence[tuple[float, float]]) -> dict[Point, list[tuple[float, float]]]:
    """Every place of the raster that is near enough to a far point, with the far points it serves."""
    serves: defaultdict[Point, list[tuple[float, float]]] = defaultdict(list)
    for x, y in far:
        for i in range(math.ceil((x - FAR) / _RASTER), math.floor((x + FAR) / _RASTER) + 1):
            for j in range(math.ceil((y - FAR) / _RASTER), math.floor((y + FAR) / _RASTER) + 1):
                place = rounded_place(i * _RASTER, j * _RASTER)
                if math.dist((place.x, place.y), (x, y)) <= FAR:
                    serves[place].append((x, y))
    return dict(serves)


def _rank(place: Point, points: Sequence[tuple[float, float]]) -> tuple[int, float, float, float]:
    """The order of the places: the first is the smallest."""
    ways = sum(math.dist((place.x, place.y), point) for point in points)
    return -len(points), round(ways, 6), place.y, place.x
