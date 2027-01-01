"""Where the vias go that tie the ground pours of both sides together: a calm, regular lattice (rule 6).

:func:`lattice_points` proposes the places from the board's geometry alone; nothing is filled or written here.

* **Edge row**: along the outline moved inwards, stepped by the length walked. A real corner (more than 30 degrees at
  one point) gets a via and starts a new stretch; the short chords of a rounded corner do not.
* **Lattice**: full rows and, half a step on, half rows. On a rectangle its columns and rows meet the edge row: where
  they reach a straight side, the row has a via, and the way round a rounded corner between them is stepped evenly. On
  any other outline the lattice starts at the box of the edge row, and only the row follows the outline.
* **A taken place** slides along one axis to the nearest free spot, so it stays in its row or its column, and is left
  out when there is none. All places that need no slide are given first, so none is lost to a neighbour that slid. A
  ground via of the same net that stands nearer than the least distance serves the place, which then does not slide.
* **Signal vias**: one without a ground via near gets one beside it, for the return current that changes layers there.

A via passes every copper layer, so copper of another net, holes and via keep-outs count on whatever layer they lie. The
copper of an inner pour does not: KiCad fills it round a via. A place takes the ground whose zone fills on both outer
layers there. Where zones overlap, the highest priority has the copper; two nets of equal priority leave no place, since
KiCad decides those by the zones' ids.

Not seen, because :class:`~kicad_skill.domain.pcb.geometry.BoardGeometry` does not hold them: copper drawings and copper
texts, rules of a ``.kicad_dru`` file and clearances set on a single pad or zone. KiCad's DRC has the last word.
"""

from __future__ import annotations

import math
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, field
from enum import Enum
from functools import cache, partial
from itertools import accumulate, pairwise
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.board_ink import grown
from kicad_skill.domain.pcb.keep_clear import (
    HoleGaps,
    Shape,
    TrackGaps,
    disc_shape,
    filled_shape,
    hole_to_hole_gap,
    on_layer,
    track_gaps,
    track_shape,
)
from kicad_skill.domain.pcb.polygon import MAX_SAGITTA, Box, Point, Polygon, point_segment_distance
from kicad_skill.domain.pcb.roles import is_ground_net
from kicad_skill.domain.pcb.silk_room import Grid
from kicad_skill.domain.pcb.zones import COPPER_LAYERS

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry, ViaView, ZoneView
    from kicad_skill.domain.pcb.keep_clear import CopperGaps

__all__ = [
    "Area",
    "Circle",
    "LatticePlace",
    "LatticeRules",
    "PlaceReason",
    "Pours",
    "Region",
    "ViaRoom",
    "ViaSize",
    "lattice_points",
    "lattice_rules",
    "rounded_place",
]

_EPSILON = 1e-6
_DECIMALS = 4  # a tenth of a micrometre: a place is rounded before it is judged
_ROUNDING = 1e-3  # added where a distance is chosen exactly at a limit, so rounding the place does not break it
_REAL_CORNER = math.radians(30.01)  # a corner of about 1 mm radius is flattened into chords that turn by 30 degrees
_FLAT = 1e-6  # the sine of a turn that is none
_STRAIGHT_SHARE = 0.3  # of each side; the sides of a flattened circle's box have 0.27 at most
_STRIPS = 256
_MIN_CORNERS = 3


class PlaceReason(str, Enum):
    """Why a via stands where it does."""

    EDGE = "edge"
    GRID = "grid"
    SIGNAL = "signal"


@dataclass(frozen=True)
class ViaSize:
    """A via's copper diameter and its drill, mm.

    Raises:
        ValueError: the drill is not positive, or leaves no copper round it.
    """

    diameter: float = 0.6
    drill: float = 0.3

    def __post_init__(self) -> None:
        if not 0 < self.drill < self.diameter < math.inf:
            raise ValueError(f"a via needs copper round its hole, got {self.diameter} mm with a drill of {self.drill}")


@dataclass(frozen=True)
class LatticeRules:
    """How the lattice is laid out, mm. A board rule that asks for more wins over the looks.

    Attributes:
        via: the via.
        edge: the edge row's distance from the outline, to the via's centre.
        step: the nominal step of the edge row and of the lattice, fitted to the board.
        slide: the farthest a taken place moves along one axis.
        slide_step: the steps it is tried in.
        apart: the least distance between two ground vias, centre to centre.
        pad_room: from the via's copper to a pad of its own net.
        served: a signal via with a ground via within this distance needs none of its own.
        gaps: what copper keeps to foreign copper, by the two nets, to holes and to the board's edge.
        hole_to_hole: what a hole keeps to another hole.

    Raises:
        ValueError: a length that is none, or a step below the least distance.
    """

    via: ViaSize = field(default_factory=ViaSize)
    edge: float = 0.9
    step: float = 2.5
    slide: float = 0.7
    slide_step: float = 0.1
    apart: float = 1.1
    pad_room: float = 0.15
    served: float = 1.7
    gaps: CopperGaps = field(default_factory=TrackGaps)
    hole_to_hole: float = 0.25

    def __post_init__(self) -> None:
        for name in ("edge", "step", "slide_step", "apart"):
            if not 0 < getattr(self, name) < math.inf:
                raise ValueError(f"{name} must be a positive length, got {getattr(self, name)}")
        for name in ("slide", "pad_room", "served", "hole_to_hole"):
            if not 0 <= getattr(self, name) < math.inf:
                raise ValueError(f"{name} must be a length, got {getattr(self, name)}")
        if self.step < self.apart:
            raise ValueError(f"step {self.step} is below the least distance between two vias, {self.apart}")

    def to_foreign(self, grounds: Collection[str], net: str) -> float:
        """From the centre of a via of any of ``grounds`` to copper of ``net``, another one."""
        copper = max(self.gaps.between(ground, net) for ground in grounds or ("",))
        return max(self.via.diameter / 2 + copper, self.via.drill / 2 + self.gaps.hole)

    @property
    def to_own_pad(self) -> float:
        """From the via's centre to the copper of a pad of its own net."""
        return self.via.diameter / 2 + self.pad_room

    @property
    def to_edge(self) -> float:
        """From the via's centre to the outline as it was read, which cuts its curves short by a little."""
        return self.via.diameter / 2 + self.gaps.edge + MAX_SAGITTA

    def between(self, grounds: Collection[str]) -> float:
        """From one new via's centre to another's, of whichever of ``grounds``."""
        foreign = max(self.to_foreign(grounds, ground) for ground in grounds or ("",))
        return max(self.apart, self.via.diameter / 2 + foreign, self.via.drill + self.hole_to_hole)

    def to_hole(self, *, own: bool) -> float:
        """From the via's centre to the rim of a hole, of its own net or of none or another."""
        return self.hole_gaps.of_via(self.via.diameter, self.via.drill, own=own)

    @property
    def hole_gaps(self) -> HoleGaps:
        """What a via of any size keeps to a hole."""
        return HoleGaps(self.hole_to_hole, self.gaps.hole)


@dataclass(frozen=True)
class Circle:
    """A circle no via's copper may enter, mm."""

    centre: Point
    radius: float


@dataclass(frozen=True)
class LatticePlace:
    """A via to place: where, on which ground, and why there."""

    at: Point
    net: str
    reason: PlaceReason


def lattice_rules(project: str | None) -> LatticeRules:
    """The usual rules with the clearances a ``.kicad_pro`` text asks for; without a readable text the usual ones.

    Example:
        >>> lattice_rules('{"board": {"design_settings": {"rules": {"min_hole_to_hole": 0.5}}}}').hole_to_hole
        0.5
    """
    return LatticeRules(gaps=track_gaps(project), hole_to_hole=hole_to_hole_gap(project))


# --- the outline moved inwards


def _direction(a: Point, b: Point) -> Point:
    length = math.hypot(b.x - a.x, b.y - a.y)
    return Point((b.x - a.x) / length, (b.y - a.y) / length)


def _needed(before: Point, point: Point, after: Point) -> bool:
    """``point`` is a corner: not on its neighbour, nor on the straight between them, nor the tip of a needle."""
    if min(math.dist((point.x, point.y), (p.x, p.y)) for p in (before, after)) <= _EPSILON:
        return False
    a, b = _direction(before, point), _direction(point, after)
    return abs(a.x * b.y - a.y * b.x) > _FLAT


def _corners(points: Sequence[Point]) -> list[Point]:
    """The points that are corners. Taking one away can make its neighbours needless, so they are looked at again."""
    kept: list[Point] = []
    for point in points:
        kept.append(point)
        while len(kept) >= _MIN_CORNERS and not _needed(*kept[-3:]):
            # of two equal points either may go; of a needle's tip and its foot the tip
            del kept[-2]
    while len(kept) >= _MIN_CORNERS:
        if not _needed(kept[-2], kept[-1], kept[0]):
            del kept[-1]
        elif not _needed(kept[-1], kept[0], kept[1]):
            del kept[0]
        else:
            return kept
    return []


def _drift(before: Point, point: Point, after: Point, side: float) -> Point:
    """Where a corner goes, per mm its two edges move inwards; ``side`` is the sign of the outline's turn."""
    a, b = _direction(before, point), _direction(point, after)
    share = side / (1 + a.x * b.x + a.y * b.y)
    return Point(-(a.y + b.y) * share, (a.x + b.x) * share)


def _shrinking(points: Sequence[Point], drifts: Sequence[Point]) -> float:
    """How far the edges move in until the first of them has no length left."""
    soonest = math.inf
    for k, a in enumerate(points):
        n = (k + 1) % len(points)
        along = _direction(a, points[n])
        rate = (drifts[n].x - drifts[k].x) * along.x + (drifts[n].y - drifts[k].y) * along.y
        if rate < 0:
            soonest = min(soonest, math.dist((a.x, a.y), (points[n].x, points[n].y)) / -rate)
    return soonest


def _moved_in(outline: Polygon, by: float) -> Polygon | None:
    """``outline`` with every edge moved inwards by ``by``; ``None`` where nothing is left.

    An edge that has shrunk to nothing on the way is dropped, so a corner rounded by less than ``by`` ends sharp and a
    narrow tab disappears. A waist narrower than twice ``by`` is not cut in two: the lines cross there, and the
    distance to the edge, asked of every place, keeps vias out of it.
    """
    twice = sum(a.x * b.y - b.x * a.y for a, b in outline.edges())
    side = math.copysign(1.0, twice)
    points, left = _corners(outline.points), by
    for _ in range(len(points) + 1):  # each round but the last drops an edge
        if not points or left <= 0:
            break
        around = list(zip([points[-1], *points[:-1]], points, [*points[1:], points[0]], strict=True))
        drifts = [_drift(before, point, after, side) for before, point, after in around]
        go = min(left, _shrinking(points, drifts))
        points = _corners([Point(p.x + d.x * go, p.y + d.y * go) for p, d in zip(points, drifts, strict=True)])
        left -= go
    return Polygon(tuple(points)) if points and left <= 0 else None


# --- the places as they would be on an empty board


@dataclass(frozen=True)
class _Wanted:
    """A place of the pattern, and whether it slides along y first (the edge row down a side)."""

    at: Point
    reason: PlaceReason
    upright: bool = False


@dataclass(frozen=True)
class _Fitted:
    """The lattice's steps, fitted to the box of the edge row."""

    box: Box
    columns: int
    rows: int

    @classmethod
    def to(cls, box: Box, step: float) -> _Fitted:
        return cls(box, max(1, round(box.width / step)), max(1, round(box.height / step)))

    def x(self, column: float) -> float:
        return self.box.x0 + column * self.box.width / self.columns

    def y(self, row: float) -> float:
        return self.box.y0 + row * self.box.height / self.rows

    def nodes(self) -> Iterator[Point]:
        """The full rows, then the half rows, those on the box itself left to the edge row."""
        for row in range(1, self.rows):
            yield from (Point(self.x(column), self.y(row)) for column in range(1, self.columns))
        for row in range(self.rows):
            yield from (Point(self.x(column + 0.5), self.y(row + 0.5)) for column in range(self.columns))


def _turn(before: Point, point: Point, after: Point) -> float:
    a, b = _direction(before, point), _direction(point, after)
    return abs(math.atan2(a.x * b.y - a.y * b.x, a.x * b.x + a.y * b.y))


class _EdgeRow:
    """The edge row on the outline moved inwards."""

    def __init__(self, ring: Polygon, fitted: _Fitted, step: float) -> None:
        points = list(ring.points)
        first = min(range(len(points)), key=lambda k: (points[k].y, points[k].x))
        self._points = [*points[first:], *points[:first], points[first]]
        self._at = [0.0, *accumulate(math.dist((a.x, a.y), (b.x, b.y)) for a, b in pairwise(self._points))]
        self._fitted, self._step = fitted, step

    def _real_corners(self) -> list[int]:
        points = self._points[:-1]
        count = len(points)
        return [k for k in range(count) if _turn(points[k - 1], points[k], points[(k + 1) % count]) > _REAL_CORNER]

    def _on_sides(self) -> dict[tuple[bool, float], list[int]]:
        """The edges that lie on each side of the box: by whether the side runs along y, and where it lies."""
        box = self._fitted.box
        sides: dict[tuple[bool, float], list[int]] = {
            (False, box.y0): [],
            (False, box.y1): [],
            (True, box.x0): [],
            (True, box.x1): [],
        }
        for k, (a, b) in enumerate(pairwise(self._points)):
            for (upright, at), found in sides.items():
                if all(abs((p.x if upright else p.y) - at) <= _EPSILON for p in (a, b)):
                    found.append(k)
        return sides

    def _is_rectangle(self, corners: Sequence[int], sides: dict[tuple[bool, float], list[int]]) -> bool:
        """Its sides are straight and nothing but the box's own corners is sharp."""
        box = self._fitted.box
        at_corner = box.polygon().points
        if any(
            min(math.dist((self._points[k].x, self._points[k].y), (c.x, c.y)) for c in at_corner) > _EPSILON
            for k in corners
        ):
            return False
        return all(
            sum(self._at[k + 1] - self._at[k] for k in found) >= _STRAIGHT_SHARE * (box.height if up else box.width)
            for (up, _), found in sides.items()
        )

    def _crossings(self, sides: dict[tuple[bool, float], list[int]]) -> Iterator[float]:
        """Where the lattice's columns and rows meet the straight sides, by the length walked."""
        fitted = self._fitted
        columns = [fitted.x(k) for k in range(fitted.columns + 1)]
        rows = [fitted.y(k) for k in range(fitted.rows + 1)]
        for (upright, _), found in sides.items():
            for k in found:
                a, b = self._points[k], self._points[k + 1]
                start, end = (a.y, b.y) if upright else (a.x, b.x)
                for value in rows if upright else columns:
                    if min(start, end) - _EPSILON <= value <= max(start, end) + _EPSILON:
                        yield self._at[k] + abs(value - start)

    def _fixed(self) -> list[float]:
        """The vias that are given, by the length walked: the rest is stepped evenly between them."""
        corners, sides = self._real_corners(), self._on_sides()
        given = [self._at[k] for k in corners]
        if self._is_rectangle(corners, sides):
            given += self._crossings(sides)
        fixed: list[float] = []
        for at in sorted(given):
            if not fixed or (at - fixed[-1] > _EPSILON and at < self._at[-1] - _EPSILON):
                fixed.append(at)
        return fixed or [0.0]

    def _place(self, walked: float) -> _Wanted:
        along = walked % self._at[-1]
        k = min(bisect_right(self._at, along), len(self._at) - 1) - 1
        a, b = self._points[k], self._points[k + 1]
        way, gone = _direction(a, b), along - self._at[k]
        at = Point(a.x + way.x * gone, a.y + way.y * gone)
        return _Wanted(at, PlaceReason.EDGE, upright=abs(way.y) > abs(way.x) + _EPSILON)

    def places(self) -> Iterator[_Wanted]:
        fixed = self._fixed()
        for start, end in pairwise([*fixed, fixed[0] + self._at[-1]]):
            count = max(1, round((end - start) / self._step))
            for k in range(count):
                yield self._place(start + (end - start) * k / count)


def _pattern(outline: Polygon, rules: LatticeRules) -> list[_Wanted]:
    """The edge row and the lattice inside it, as they would be on an empty board."""
    ring = _moved_in(outline, max(rules.edge, rules.to_edge + _ROUNDING))
    if ring is None:
        return []
    fitted = _Fitted.to(ring.box, rules.step)
    within = Region(ring, 0.0)
    row = _EdgeRow(ring, fitted, rules.step).places()
    return [*row, *(_Wanted(node, PlaceReason.GRID) for node in fitted.nodes() if within.inside(node))]


# --- what is in the way


class Region:
    """The inside of a polygon, asked about discs of radius ``reach``. Its edges are filed, so each is near few of them.

    Example:
        >>> square = Region(Box(0, 0, 10, 10).polygon(), 1.0)
        >>> [(square.holds(p), square.touches(p)) for p in (Point(5, 5), Point(9.5, 5), Point(10.5, 5), Point(12, 5))]
        [(True, True), (False, True), (False, True), (False, False)]
    """

    def __init__(self, polygon: Polygon, reach: float) -> None:
        self._reach, box = reach, polygon.box
        self.box = grown(box, reach)
        self._top, self._strip = box.y0, max(1.0, box.height / _STRIPS)
        self._strips: defaultdict[int, list[tuple[Point, Point]]] = defaultdict(list)
        self._edges: Grid[tuple[Point, Point]] = Grid()
        for a, b in polygon.edges():
            for strip in range(self._strip_of(min(a.y, b.y)), self._strip_of(max(a.y, b.y)) + 1):
                self._strips[strip].append((a, b))
            self._edges.add(grown(Box.around((a, b)), reach), (a, b))

    def _strip_of(self, y: float) -> int:
        return math.floor((y - self._top) / self._strip)

    def inside(self, point: Point) -> bool:
        crossed = False
        for a, b in self._strips.get(self._strip_of(point.y), ()):
            if (a.y > point.y) != (b.y > point.y) and point.x < a.x + (point.y - a.y) * (b.x - a.x) / (b.y - a.y):
                crossed = not crossed
        return crossed

    def _on_edge(self, point: Point) -> bool:
        near = self._edges.near(Box(point.x, point.y, point.x, point.y))
        return any(point_segment_distance(point, a, b) < self._reach - _EPSILON for a, b in near)

    def holds(self, point: Point) -> bool:
        """The whole disc about ``point`` lies inside."""
        return self.inside(point) and not self._on_edge(point)

    def touches(self, point: Point) -> bool:
        """Some of the disc lies inside."""
        return self.inside(point) or self._on_edge(point)


@dataclass(frozen=True)
class Area:
    """A zone's area: its first polygon less the later ones. ``is_pour``: it pours its net, as no teardrop does."""

    outline: Region
    holes: tuple[Region, ...] = ()
    net: str = ""
    priority: int = 0
    is_pour: bool = True

    @classmethod
    def of(cls, zone: ZoneView, reach: float) -> Area:
        first, *later = (Region(polygon, reach) for polygon in zone.polygons)
        return cls(first, tuple(later), zone.net, zone.priority, zone.is_pour)

    def holds(self, point: Point) -> bool:
        return self.outline.holds(point) and not any(hole.touches(point) for hole in self.holes)

    def touches(self, point: Point) -> bool:
        return self.outline.touches(point) and not any(hole.holds(point) for hole in self.holes)


def _filed(areas: Iterable[Area]) -> Grid[Area]:
    grid: Grid[Area] = Grid()
    for area in areas:
        grid.add(area.outline.box, area)
    return grid


@dataclass(frozen=True)
class _Obstacle:
    """Something to keep clear of: its own net by ``own`` (``None``: not at all), any other by the shape's gap.

    ``by_ground`` is what a via of each ground keeps, where that is not the same for all; the shape has the largest.
    """

    shape: Shape
    net: str
    own: float | None
    by_ground: Mapping[str, float] = field(default_factory=dict[str, float])

    def in_the_way(self, point: Point, net: str) -> bool:
        need = self.own if self.net == net else self.by_ground.get(net, self.shape.gap)
        return need is not None and self.shape.distance(point) < need - _EPSILON


def _obstacles(
    board: BoardGeometry, grounds: Collection[str], rules: LatticeRules, avoid: Iterable[Circle]
) -> Iterator[_Obstacle]:
    @cache
    def by_ground(net: str) -> dict[str, float]:
        return {ground: rules.to_foreign((ground,), net) for ground in grounds}

    def copper(net: str, own: float | None, shape: Callable[[float], Shape]) -> _Obstacle:
        return _Obstacle(shape(rules.to_foreign(grounds, net)), net, own, by_ground(net))

    own_hole, foreign_hole = rules.to_hole(own=True), rules.to_hole(own=False)
    for pad in (pad for fp in board.footprints for pad in fp.pads):
        if pad.is_copper:
            yield copper(pad.net, rules.to_own_pad, partial(filled_shape, pad.outline, slack=pad.outline_slack))
        if pad.drill is not None:
            yield _Obstacle(disc_shape(pad.centre, max(pad.drill), foreign_hole), pad.net, own_hole)
    for via in board.vias:
        yield copper(via.net, None, partial(disc_shape, via.position, via.size))
        yield _Obstacle(disc_shape(via.position, via.drill, foreign_hole), via.net, own_hole)
    for track in board.tracks:
        yield copper(track.net, None, partial(track_shape, track))
    for line in board.open_outline:
        lines = tuple(pairwise(line)) or ((line[0], line[0]),)
        yield _Obstacle(Shape(lines, 0.0, rules.to_edge, Box.around(line)), "", rules.to_edge)
    for circle in avoid:
        shape = disc_shape(circle.centre, 2 * circle.radius, rules.via.diameter / 2)
        yield _Obstacle(shape, "", rules.via.diameter / 2)


def _forbidden(board: BoardGeometry, zones: Sequence[ZoneView], rules: LatticeRules) -> Iterator[Area]:
    """Where no via may be, whatever its net: cut-outs, via keep-outs on any copper layer, no pour on an outer one."""
    yield from (Area(Region(cut, rules.to_edge)) for cut in board.cutouts)
    for zone in zones:
        no_via = "vias" in zone.keepout and any(layer.endswith(".Cu") for layer in zone.layers)
        no_pour = "copperpour" in zone.keepout and any(on_layer(zone.layers, layer) for layer in COPPER_LAYERS)
        if no_via or no_pour:
            yield Area.of(zone, rules.via.diameter / 2)


class Pours:
    """Which net has the copper of the outer layers."""

    def __init__(
        self, zones: Sequence[ZoneView], grounds: Collection[str], reach: float | Callable[[str], float]
    ) -> None:
        """``reach`` is the radius of the disc, or that beside a pour of each net."""
        self._grounds = grounds
        disc = [(zone, reach(zone.net) if callable(reach) else reach) for zone in zones if not zone.is_keepout]
        areas = [(zone, Area.of(zone, radius)) for zone, radius in disc]
        self._layers = {
            layer: _filed(a for zone, a in areas if on_layer(zone.layers, layer)) for layer in COPPER_LAYERS
        }

    def ground_at(self, point: Point) -> str | None:
        """The ground whose pour holds the whole disc about ``point`` on both outer layers."""
        front, back = (self.ground_on(layer, point) for layer in COPPER_LAYERS)
        return front if front == back else None

    def ground_on(self, layer: str, point: Point) -> str | None:
        """The ground whose pour holds the whole disc about ``point`` on the outer copper ``layer``."""
        there = list(self._layers[layer].near(Box(point.x, point.y, point.x, point.y)))
        for area in there:
            if area.is_pour and area.net in self._grounds and area.holds(point):
                others = (o for o in there if o.net != area.net and o.priority >= area.priority)
                if not any(other.touches(point) for other in others):
                    return area.net
        return None


class ViaRoom:
    """Where a ground via may stand, the ones given so far included."""

    def __init__(
        self,
        board: BoardGeometry,
        outline: Polygon,
        grounds: Collection[str],
        rules: LatticeRules,
        avoid: Iterable[Circle],
    ) -> None:
        zones = [z for z in (*board.zones, *(z for fp in board.footprints for z in fp.zones)) if z.polygons]
        self._rules, self._between = rules, rules.between(grounds)
        self._board = Region(outline, rules.to_edge)
        self._pours = Pours(zones, grounds, partial(rules.to_foreign, grounds))
        self._forbidden = _filed(_forbidden(board, zones, rules))
        self._obstacles: Grid[_Obstacle] = Grid()
        for item in _obstacles(board, grounds, rules, avoid):
            self._obstacles.add(grown(item.shape.box, max(item.own or 0.0, item.shape.gap)), item)
        self._vias: Grid[tuple[Point, str]] = Grid()
        for via in (v for v in board.vias if v.net in grounds):
            self.stand(via.position, via.net)

    def stand(self, at: Point, net: str) -> None:
        """A ground via stands at ``at`` from now on."""
        self._vias.add(grown(Box(at.x, at.y, at.x, at.y), max(self._between, self._rules.served)), (at, net))

    def _vias_near(self, point: Point, within: float) -> Iterator[str]:
        """The net of every ground via nearer than ``within``."""
        for at, net in self._vias.near(Box(point.x, point.y, point.x, point.y)):
            if math.dist((at.x, at.y), (point.x, point.y)) < within - _EPSILON:
                yield net

    def served(self, point: Point) -> bool:
        """A via of the ground at ``point`` stands so near that it does a via's work there."""
        net = self._pours.ground_at(point)
        return net is not None and net in self._vias_near(point, self._between)

    def signal_served(self, point: Point) -> bool:
        """A signal via at ``point`` has a ground via near."""
        return any(True for _ in self._vias_near(point, self._rules.served + 2 * _EPSILON))

    def free_for(self, point: Point) -> str | None:
        """The ground a via at ``point`` would stand on; ``None`` when the place is taken."""
        here = Box(point.x, point.y, point.x, point.y)
        if any(True for _ in self._vias_near(point, self._between)):
            return None
        net = self._pours.ground_at(point)
        if net is None or not self._board.holds(point):
            return None
        if any(item.in_the_way(point, net) for item in self._obstacles.near(here)):
            return None
        return None if any(area.touches(point) for area in self._forbidden.near(here)) else net


# --- giving the places


def rounded_place(x: float, y: float) -> Point:
    """The place as it is judged and written, a tenth of a micrometre fine."""
    return Point(round(x, _DECIMALS), round(y, _DECIMALS))


def _slides(wanted: _Wanted, rules: LatticeRules) -> Iterator[Point]:
    """The spots a taken place may move to, the nearest first and at each distance along the edge first."""
    for k in range(1, math.floor(rules.slide / rules.slide_step + _EPSILON) + 1):
        by = k * rules.slide_step
        level, upright = ((by, 0.0), (-by, 0.0)), ((0.0, by), (0.0, -by))
        for dx, dy in (*upright, *level) if wanted.upright else (*level, *upright):
            yield rounded_place(wanted.at.x + dx, wanted.at.y + dy)


def _beside(via: ViaView, grounds: Collection[str], rules: LatticeRules) -> Iterator[Point]:
    """The spots round a signal via that still serve it, the nearest first: along the axes, then between them."""
    nearest = (
        max(via.size / 2 + rules.to_foreign(grounds, via.net), via.drill / 2 + rules.to_hole(own=False)) + _ROUNDING
    )
    k = math.sqrt(0.5)
    ways = ((1, 0), (0, 1), (-1, 0), (0, -1), (k, k), (-k, k), (-k, -k), (k, -k))
    for step in range(math.floor((rules.served - nearest) / rules.slide_step) + 1):
        away = nearest + step * rules.slide_step
        yield from (rounded_place(via.position.x + dx * away, via.position.y + dy * away) for dx, dy in ways)


def lattice_points(
    board: BoardGeometry, grounds: tuple[str, ...], rules: LatticeRules, avoid: Iterable[Circle] = ()
) -> tuple[LatticePlace, ...]:
    """The places for ground vias on ``board``, in the order they were given.

    Args:
        board: the board. Its ground vias stay and count; take away first what is to be placed anew.
        grounds: the ground nets to place vias for. A via of another ground net is no signal via.
        rules: the via, the distances and the board's clearances (:func:`lattice_rules`).
        avoid: circles no via's copper may enter, such as the ring round a screw hole.

    Returns:
        The places. None for a board without a closed outline or without a ground poured on both outer layers; no edge
        row and no lattice on one too narrow for the edge row.

    Example:
        >>> from kicad_skill.domain.pcb.geometry import read_board
        >>> area = "(polygon (pts (xy 0 0) (xy 3 0) (xy 3 3) (xy 0 3)))"
        >>> board = read_board('(kicad_pcb (gr_rect (start 0 0) (end 3 3) (layer "Edge.Cuts"))'
        ...     f' (zone (net "GND") (layers "F.Cu" "B.Cu") {area}))')
        >>> [(p.at.x, p.at.y, p.net, p.reason.value) for p in lattice_points(board, ("GND",), LatticeRules())][:2]
        [(0.9, 0.9, 'GND', 'edge'), (2.1, 0.9, 'GND', 'edge')]
    """
    if board.outline is None:
        return ()
    room = ViaRoom(board, board.outline, grounds, rules, avoid)
    given: list[LatticePlace] = []

    def give(spots: Iterable[Point], reason: PlaceReason) -> bool:
        """A via at the first free one of ``spots``; ``False`` when there is none."""
        for spot in spots:
            net = room.free_for(spot)
            if net is not None:
                room.stand(spot, net)
                given.append(LatticePlace(spot, net, reason))
                return True
        return False

    taken = [w for w in _pattern(board.outline, rules) if not give((rounded_place(w.at.x, w.at.y),), w.reason)]
    for wanted in taken:
        if not room.served(wanted.at):
            give(_slides(wanted, rules), wanted.reason)
    for via in board.vias:
        ground = not via.net or via.net in grounds or is_ground_net(via.net)
        if not ground and not room.signal_served(via.position):
            give(_beside(via, grounds, rules), PlaceReason.SIGNAL)
    return tuple(given)
