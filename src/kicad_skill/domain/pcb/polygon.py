"""Plane geometry for board checks: points, boxes, polygons, crossings, distances, hulls and flattened arcs.

Plain Python, no third-party dependency: a board holds a few hundred shapes of a few dozen corners,
so the pairwise loops here stay fast. Coordinates are mm with y pointing down (KiCad's board frame);
nothing here depends on the direction of y except the sense in which an arc runs, which it takes
from the arc's own middle point.

A point on a polygon's edge counts as inside it, and two shapes that only touch intersect: a part
whose courtyard touches another's is as close as it may get, not apart.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from itertools import pairwise
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

__all__ = [
    "EPSILON",
    "MAX_SAGITTA",
    "Box",
    "Crossing",
    "Point",
    "Polygon",
    "arc_direction",
    "boundary_distance",
    "convex_hull",
    "covering_boxes",
    "first_crossing",
    "flatten_arc",
    "flatten_circle",
    "is_level",
    "nearest_vector",
    "point_polygon_distance",
    "point_segment_distance",
    "polygon_distance",
    "polygon_inside",
    "polygons_intersect",
    "polygons_overlap",
    "regular_polygon",
    "rounded_box",
    "segment_crossing",
    "segment_distance",
    "upright_boxes",
]

#: Lengths below this (mm, a thousandth of a nanometre) count as zero, so float rounding never decides.
EPSILON = 1e-9
#: The largest gap (mm) a flattened arc may leave between a chord and the true arc.
MAX_SAGITTA = 0.05

_MIN_POLYGON = 3
_STRAIGHT = 1e-6  # mm a side may lean and still be level or upright
_CORNER_PLACES = 4  # decimals within which two corners of one shape lie on one upright line
_SIDE = 2  # points that make one side of a hull


@dataclass(frozen=True, slots=True)
class Point:
    """A point on the board, mm."""

    x: float
    y: float


@dataclass(frozen=True, slots=True)
class Box:
    """An axis-aligned box, mm: ``x0 <= x1`` and ``y0 <= y1``."""

    x0: float
    y0: float
    x1: float
    y1: float

    @classmethod
    def around(cls, points: Iterable[Point]) -> Box:
        """The smallest box holding every point.

        Raises:
            ValueError: no points were given.
        """
        listed = list(points)
        if not listed:
            raise ValueError("a box needs at least one point")
        xs, ys = [p.x for p in listed], [p.y for p in listed]
        return cls(min(xs), min(ys), max(xs), max(ys))

    @property
    def width(self) -> float:
        """Its extent along x."""
        return self.x1 - self.x0

    @property
    def height(self) -> float:
        """Its extent along y."""
        return self.y1 - self.y0

    @property
    def centre(self) -> Point:
        """Its middle."""
        return Point((self.x0 + self.x1) / 2, (self.y0 + self.y1) / 2)

    def contains(self, point: Point, *, margin: float = 0.0) -> bool:
        """The point lies in the box or on its edge, the box grown by ``margin`` on every side."""
        return self.x0 - margin <= point.x <= self.x1 + margin and self.y0 - margin <= point.y <= self.y1 + margin

    def overlaps(self, other: Box) -> bool:
        """The two boxes share at least one point (touching counts)."""
        return self.x0 <= other.x1 and other.x0 <= self.x1 and self.y0 <= other.y1 and other.y0 <= self.y1

    def polygon(self) -> Polygon:
        """The box as a polygon, corners in order."""
        return Polygon(
            (Point(self.x0, self.y0), Point(self.x1, self.y0), Point(self.x1, self.y1), Point(self.x0, self.y1))
        )


@dataclass(frozen=True, slots=True)
class Polygon:
    """A closed polygon, its corners in order (either direction); the last joins back to the first.

    Raises:
        ValueError: fewer than three corners.
    """

    points: tuple[Point, ...]

    def __post_init__(self) -> None:
        if len(self.points) < _MIN_POLYGON:
            raise ValueError(f"a polygon needs at least 3 points, got {len(self.points)}")

    @property
    def area(self) -> float:
        """The enclosed area, mm squared (shoelace formula, sign dropped).

        Example:
            >>> Polygon((Point(0, 0), Point(2, 0), Point(2, 3))).area
            3.0
        """
        twice = sum(a.x * b.y - b.x * a.y for a, b in self.edges())
        return abs(twice) / 2

    @property
    def box(self) -> Box:
        """The smallest axis-aligned box holding it."""
        return Box.around(self.points)

    def edges(self) -> Iterator[tuple[Point, Point]]:
        """Every edge as (start, end), the closing edge included."""
        count = len(self.points)
        for index in range(count):
            yield self.points[index], self.points[(index + 1) % count]

    def contains(self, point: Point) -> bool:
        """The point lies inside the polygon or on its edge (even-odd rule, so it works when concave)."""
        if not self.box.contains(point, margin=EPSILON):
            return False
        if any(point_segment_distance(point, a, b) <= EPSILON for a, b in self.edges()):
            return True
        inside = False
        for a, b in self.edges():
            if (a.y > point.y) != (b.y > point.y):
                x_at = a.x + (point.y - a.y) * (b.x - a.x) / (b.y - a.y)
                if point.x < x_at:
                    inside = not inside
        return inside


class Crossing(str, Enum):
    """How two segments meet: not at all, at an end or along a stretch (touch), or through each other."""

    NONE = "none"
    TOUCH = "touch"
    PROPER = "proper"


def _cross(origin: Point, a: Point, b: Point) -> float:
    """Twice the signed area of the triangle origin-a-b: which side of origin->a the point b lies on."""
    return (a.x - origin.x) * (b.y - origin.y) - (a.y - origin.y) * (b.x - origin.x)


def _sign(value: float) -> int:
    if value > EPSILON:
        return 1
    return -1 if value < -EPSILON else 0


def _on_segment(point: Point, a: Point, b: Point) -> bool:
    return point_segment_distance(point, a, b) <= EPSILON


def segment_crossing(a: Point, b: Point, c: Point, d: Point) -> Crossing:
    """How segment a-b meets segment c-d.

    ``PROPER`` when each passes through the other's inside; ``TOUCH`` when they only share an end, an
    end lies on the other, or they overlap along a line; ``NONE`` when they do not meet.

    Example:
        >>> segment_crossing(Point(0, 0), Point(2, 2), Point(0, 2), Point(2, 0)).value
        'proper'
    """
    sides = (_sign(_cross(a, b, c)), _sign(_cross(a, b, d)), _sign(_cross(c, d, a)), _sign(_cross(c, d, b)))
    if sides[0] * sides[1] < 0 and sides[2] * sides[3] < 0:
        return Crossing.PROPER
    ends = ((c, a, b), (d, a, b), (a, c, d), (b, c, d))
    return Crossing.TOUCH if any(_on_segment(p, s, e) for p, s, e in ends) else Crossing.NONE


def point_segment_distance(point: Point, a: Point, b: Point) -> float:
    """The shortest distance from ``point`` to segment a-b.

    Example:
        >>> point_segment_distance(Point(1, 2), Point(0, 0), Point(3, 0))
        2.0
    """
    dx, dy = b.x - a.x, b.y - a.y
    length2 = dx * dx + dy * dy
    if length2 <= EPSILON * EPSILON:
        return math.hypot(point.x - a.x, point.y - a.y)
    t = max(0.0, min(1.0, ((point.x - a.x) * dx + (point.y - a.y) * dy) / length2))
    return math.hypot(point.x - (a.x + t * dx), point.y - (a.y + t * dy))


def first_crossing(a: Point, b: Point, polygon: Polygon) -> float | None:
    """How far from ``a`` the segment a-b first meets the edge of ``polygon``; ``None`` where it does not.

    A side it runs along is not one it crosses.

    Example:
        >>> first_crossing(Point(0, 1), Point(9, 1), Polygon((Point(3, 0), Point(5, 0), Point(5, 2), Point(3, 2))))
        3.0
    """
    dx, dy = b.x - a.x, b.y - a.y
    met: list[float] = []
    for c, d in polygon.edges():
        ex, ey = d.x - c.x, d.y - c.y
        cross = dx * ey - dy * ex
        if abs(cross) < EPSILON:
            continue
        along = ((c.x - a.x) * ey - (c.y - a.y) * ex) / cross
        beside = ((c.x - a.x) * dy - (c.y - a.y) * dx) / cross
        if -EPSILON <= along <= 1 + EPSILON and -EPSILON <= beside <= 1 + EPSILON:
            met.append(max(0.0, min(along, 1.0)))
    return min(met) * math.hypot(dx, dy) if met else None


def segment_distance(a: Point, b: Point, c: Point, d: Point) -> float:
    """The shortest distance between segment a-b and segment c-d; 0 where they meet.

    Example:
        >>> segment_distance(Point(0, 0), Point(2, 0), Point(1, 3), Point(4, 3))
        3.0
    """
    if segment_crossing(a, b, c, d) is not Crossing.NONE:
        return 0.0
    return min(
        point_segment_distance(a, c, d),
        point_segment_distance(b, c, d),
        point_segment_distance(c, a, b),
        point_segment_distance(d, a, b),
    )


def polygons_intersect(first: Polygon, second: Polygon) -> bool:
    """The two polygons share at least one point: their edges meet, or one lies inside the other.

    Example:
        >>> a = Box(0, 0, 2, 2).polygon()
        >>> polygons_intersect(a, Box(2, 0, 4, 2).polygon()), polygons_intersect(a, Box(3, 0, 4, 2).polygon())
        (True, False)
    """
    if not first.box.overlaps(second.box):
        return False
    if any(segment_crossing(a, b, c, d) is not Crossing.NONE for a, b in first.edges() for c, d in second.edges()):
        return True
    return first.contains(second.points[0]) or second.contains(first.points[0])


def polygon_distance(first: Polygon, second: Polygon) -> float:
    """The gap between two polygons, mm; 0 when they intersect or touch.

    Example:
        >>> polygon_distance(Box(0, 0, 1, 1).polygon(), Box(4, 5, 6, 6).polygon())
        5.0
    """
    if polygons_intersect(first, second):
        return 0.0
    return min(segment_distance(a, b, c, d) for a, b in first.edges() for c, d in second.edges())


def nearest_vector(first: Polygon, second: Polygon, *, along: tuple[float, float]) -> Point | None:
    """The shortest way from ``first`` to ``second`` where a mm along x and one along y count unlike.

    A way counts by its length in units of ``along``: how often that much fits into it along x and along y. Of two ways
    that count the same the longer one is told.

    Returns:
        The way in mm, from either of the two to the other; ``None`` when they intersect or touch.

    Example:
        >>> left, right = Box(0, 0, 1, 1).polygon(), Polygon((Point(2, 5), Point(6, 1), Point(6, 5)))
        >>> nearest_vector(left, right, along=(1, 1)), nearest_vector(left, right, along=(1, 10))
        (Point(x=2.5, y=2.5), Point(x=1.0, y=4.0))
        >>> nearest_vector(left, left, along=(1, 1)) is None
        True
    """
    if polygons_intersect(first, second):
        return None
    one, other = _in_units(first, along), _in_units(second, along)
    ways = [_way(p, a, b) for shape, to in ((one, other), (other, one)) for p in shape.points for a, b in to.edges()]
    least = min(math.hypot(way.x, way.y) for way in ways)
    alike = (Point(way.x * along[0], way.y * along[1]) for way in ways if math.hypot(way.x, way.y) <= least + EPSILON)
    return max(alike, key=lambda way: math.hypot(way.x, way.y))


def _in_units(outline: Polygon, along: tuple[float, float]) -> Polygon:
    return Polygon(tuple(Point(point.x / along[0], point.y / along[1]) for point in outline.points))


def _way(point: Point, a: Point, b: Point) -> Point:
    """From ``point`` to the nearest place of segment a-b."""
    dx, dy = b.x - a.x, b.y - a.y
    length2 = dx * dx + dy * dy
    t = 0.0 if length2 <= EPSILON * EPSILON else ((point.x - a.x) * dx + (point.y - a.y) * dy) / length2
    t = max(0.0, min(1.0, t))
    return Point(a.x + t * dx - point.x, a.y + t * dy - point.y)


def point_polygon_distance(point: Point, polygon: Polygon) -> float:
    """How far ``point`` lies from ``polygon``, mm; 0 when it is inside or on the edge.

    Example:
        >>> point_polygon_distance(Point(7, 1), Box(0, 0, 4, 4).polygon())
        3.0
    """
    if polygon.contains(point):
        return 0.0
    return min(point_segment_distance(point, a, b) for a, b in polygon.edges())


def boundary_distance(first: Polygon, second: Polygon) -> float:
    """The gap between the two outlines, mm, whether one lies inside the other or not; 0 when they meet.

    What a part inside a board is from the board's edge, where :func:`polygon_distance` says 0.

    Example:
        >>> boundary_distance(Box(1, 1, 2, 2).polygon(), Box(0, 0, 4, 4).polygon())
        1.0
    """
    return min(segment_distance(a, b, c, d) for a, b in first.edges() for c, d in second.edges())


def _probes(polygon: Polygon) -> Iterator[Point]:
    """Points that stand for the polygon's area: its corners, the middle of each edge and its corners' mean.

    A shape that only touches another keeps every probe out of the other's interior; one that shares
    area with it puts a probe inside, for the convex and near-convex outlines of pads, courtyards and
    texts (the mean is what catches two equal squares, whose corners and edges all lie on each other).
    """
    yield from polygon.points
    for a, b in polygon.edges():
        yield Point((a.x + b.x) / 2, (a.y + b.y) / 2)
    count = len(polygon.points)
    yield Point(sum(p.x for p in polygon.points) / count, sum(p.y for p in polygon.points) / count)


def _strictly_inside(point: Point, polygon: Polygon) -> bool:
    return polygon.contains(point) and min(point_segment_distance(point, a, b) for a, b in polygon.edges()) > EPSILON


def polygons_overlap(first: Polygon, second: Polygon) -> bool:
    """The two polygons share area; meeting along an edge or at a corner is not overlapping.

    What KiCad's courtyard check calls an overlap: two courtyards that touch are as close as they may be.

    Example:
        >>> a = Box(0, 0, 2, 2).polygon()
        >>> polygons_overlap(a, Box(2, 0, 4, 2).polygon()), polygons_overlap(a, Box(1, 0, 4, 2).polygon())
        (False, True)
    """
    if not first.box.overlaps(second.box):
        return False
    edges = list(second.edges())
    if any(segment_crossing(a, b, c, d) is Crossing.PROPER for a, b in first.edges() for c, d in edges):
        return True
    return any(_strictly_inside(p, second) for p in _probes(first)) or any(
        _strictly_inside(p, first) for p in _probes(second)
    )


def polygon_inside(inner: Polygon, outer: Polygon) -> bool:
    """``inner`` lies wholly within ``outer``; on its edge counts as within.

    Example:
        >>> outer = Box(0, 0, 4, 4).polygon()
        >>> polygon_inside(Box(0, 1, 2, 2).polygon(), outer), polygon_inside(Box(3, 1, 5, 2).polygon(), outer)
        (True, False)
    """
    if not all(outer.contains(p) for p in _probes(inner)):
        return False
    edges = list(outer.edges())
    return not any(segment_crossing(a, b, c, d) is Crossing.PROPER for a, b in inner.edges() for c, d in edges)


def is_level(outline: Polygon) -> bool:
    """Every side runs level or upright, so boxes alone make the shape.

    Example:
        >>> is_level(Box(0, 0, 2, 1).polygon()), is_level(Polygon((Point(0, 0), Point(2, 0), Point(2, 1))))
        (True, False)
    """
    return not any(abs(a.x - b.x) > _STRAIGHT and abs(a.y - b.y) > _STRAIGHT for a, b in outline.edges())


def upright_boxes(outline: Polygon) -> list[Box]:
    """A shape of level and upright sides, cut upright at each of its corners; any other by its box.

    Round corners make a shape one of the others: cut at every point of an arc it would be many slivers.

    Example:
        >>> corner = [(0, 0), (4, 0), (4, 1), (1, 1), (1, 3), (0, 3)]
        >>> upright_boxes(Polygon(tuple(Point(x, y) for x, y in corner)))
        [Box(x0=0, y0=0, x1=1, y1=3), Box(x0=1, y0=0, x1=4, y1=1)]
    """
    sides = list(outline.edges())
    if not is_level(outline):
        return [outline.box]
    found: list[Box] = []
    for left, right in pairwise(sorted({round(point.x, _CORNER_PLACES) for point in outline.points})):
        middle = (left + right) / 2
        crossed = sorted(a.y for a, b in sides if min(a.x, b.x) < middle < max(a.x, b.x))
        found += [Box(left, top, right, bottom) for top, bottom in zip(crossed[::2], crossed[1::2], strict=True)]
    return found


def covering_boxes(outline: Polygon) -> list[Box]:
    """The boxes of :func:`upright_boxes`, and those of a cut level at each corner: they overlap.

    A shape turned by a quarter gives the same boxes turned, which the one cut alone does not.

    Example:
        >>> corner = [(0, 0), (4, 0), (4, 1), (1, 1), (1, 3), (0, 3)]
        >>> covering_boxes(Polygon(tuple(Point(x, y) for x, y in corner)))[2:]
        [Box(x0=0, y0=0, x1=4, y1=1), Box(x0=0, y0=1, x1=1, y1=3)]
    """
    mirrored = Polygon(tuple(Point(point.y, point.x) for point in outline.points))
    level = [Box(box.y0, box.x0, box.y1, box.x1) for box in upright_boxes(mirrored)]
    return list(dict.fromkeys((*upright_boxes(outline), *level)))


def convex_hull(points: Iterable[Point]) -> Polygon:
    """The convex hull of the points, counter-clockwise in a y-up view (Andrew's monotone chain).

    Fewer than three points off one line give their (flat) box instead, so the result is always a polygon.

    Raises:
        ValueError: no points were given.
    """
    unique = sorted({(p.x, p.y) for p in points})
    if not unique:
        raise ValueError("a hull needs at least one point")
    ordered = [Point(x, y) for x, y in unique]
    hull = _half_hull(ordered)[:-1] + _half_hull(list(reversed(ordered)))[:-1]
    return Polygon(tuple(hull)) if len(hull) >= _MIN_POLYGON else Box.around(ordered).polygon()


def _half_hull(points: list[Point]) -> list[Point]:
    chain: list[Point] = []
    for point in points:
        # Exactly 0, not EPSILON: with a tolerance, nearly collinear points whose order along x differs
        # from their order along the line drop a real corner, and a point ends up outside the hull.
        while len(chain) >= _SIDE and _cross(chain[-2], chain[-1], point) <= 0:
            chain.pop()
        chain.append(point)
    return chain


def regular_polygon(centre: Point, radius: float, sides: int) -> Polygon:
    """A regular polygon with ``sides`` corners on the circle of ``radius`` about ``centre``, the first on +x."""
    step = 2 * math.pi / sides
    return Polygon(
        tuple(
            Point(centre.x + radius * math.cos(step * i), centre.y + radius * math.sin(step * i)) for i in range(sides)
        )
    )


def _steps(radius: float, sweep: float, sagitta: float) -> int:
    """How many chords keep the gap to an arc of ``radius`` and ``sweep`` (radians) at or below ``sagitta``."""
    if radius <= sagitta:
        return max(1, math.ceil(sweep / (math.pi / 2)))
    largest = 2 * math.acos(1 - sagitta / radius)
    return max(1, math.ceil(sweep / largest - EPSILON))


def rounded_box(box: Box, radius: float, *, sagitta: float = MAX_SAGITTA) -> Polygon:
    """``box`` with each corner rounded to ``radius`` (capped at half the shorter side: a stadium), flattened.

    Example:
        >>> rounded_box(Box(0, 0, 2, 1), 0.0).points == Box(0, 0, 2, 1).polygon().points
        True
        >>> round(rounded_box(Box(0, 0, 2, 1), 0.5, sagitta=1e-5).area, 3)  # 1 + pi / 4: a stadium
        1.785
    """
    r = min(radius, box.width / 2, box.height / 2)
    if r <= EPSILON:
        return box.polygon()
    k = r * math.sqrt(0.5)
    (x0, y0), (x1, y1) = (box.x0 + r, box.y0 + r), (box.x1 - r, box.y1 - r)  # the corner circles' centres
    corners = (
        (Point(box.x0, y0), Point(x0 - k, y0 - k), Point(x0, box.y0)),
        (Point(x1, box.y0), Point(x1 + k, y0 - k), Point(box.x1, y0)),
        (Point(box.x1, y1), Point(x1 + k, y1 + k), Point(x1, box.y1)),
        (Point(x0, box.y1), Point(x0 - k, y1 + k), Point(box.x0, y1)),
    )
    points: list[Point] = []
    for start, mid, end in corners:
        for point in flatten_arc(start, mid, end, sagitta=sagitta):
            if not points or math.hypot(point.x - points[-1].x, point.y - points[-1].y) > EPSILON:
                points.append(point)
    if math.hypot(points[0].x - points[-1].x, points[0].y - points[-1].y) <= EPSILON:
        points.pop()
    return Polygon(tuple(points))


def flatten_circle(centre: Point, radius: float, *, sagitta: float = MAX_SAGITTA) -> Polygon:
    """A circle as a polygon whose chords stay within ``sagitta`` of it (at least 8 corners)."""
    return regular_polygon(centre, radius, max(8, _steps(radius, 2 * math.pi, sagitta)))


def _circumcentre(a: Point, b: Point, c: Point) -> Point | None:
    d = 2 * (a.x * (b.y - c.y) + b.x * (c.y - a.y) + c.x * (a.y - b.y))
    if abs(d) <= EPSILON:
        return None
    a2, b2, c2 = a.x**2 + a.y**2, b.x**2 + b.y**2, c.x**2 + c.y**2
    return Point(
        (a2 * (b.y - c.y) + b2 * (c.y - a.y) + c2 * (a.y - b.y)) / d,
        (a2 * (c.x - b.x) + b2 * (a.x - c.x) + c2 * (b.x - a.x)) / d,
    )


def arc_direction(start: Point, mid: Point, end: Point, at: Point) -> float:
    """Which way the arc from ``start`` through ``mid`` to ``end`` runs at ``at``, degrees, 0 to 180.

    ``at`` lies on the arc. Three points on one line have the direction of their chord.

    Example:
        >>> round(arc_direction(Point(1.0, 0.0), Point(0.0, -1.0), Point(-1.0, 0.0), Point(0.0, -1.0)), 3)
        0.0
    """
    centre = _circumcentre(start, mid, end)
    if centre is None:
        return math.degrees(math.atan2(end.y - start.y, end.x - start.x)) % 180
    return math.degrees(math.atan2(at.x - centre.x, centre.y - at.y)) % 180


def flatten_arc(start: Point, mid: Point, end: Point, *, sagitta: float = MAX_SAGITTA) -> tuple[Point, ...]:
    """The arc from ``start`` through ``mid`` to ``end`` as a polyline within ``sagitta`` of it.

    The first and last points are ``start`` and ``end`` exactly, so arcs chain with lines that share
    their ends. Three points on one line give the straight chord.

    Example:
        >>> arc = flatten_arc(Point(1.0, 0.0), Point(0.0, -1.0), Point(-1.0, 0.0), sagitta=1)
        >>> [(round(p.x, 3), round(p.y, 3)) for p in arc]
        [(1.0, 0.0), (0.0, -1.0), (-1.0, 0.0)]
    """
    centre = _circumcentre(start, mid, end)
    if centre is None:
        return (start, end)
    radius = math.hypot(start.x - centre.x, start.y - centre.y)
    a_start = math.atan2(start.y - centre.y, start.x - centre.x)
    to_end = (math.atan2(end.y - centre.y, end.x - centre.x) - a_start) % (2 * math.pi)
    to_mid = (math.atan2(mid.y - centre.y, mid.x - centre.x) - a_start) % (2 * math.pi)
    sweep, sense = (to_end, 1.0) if to_mid <= to_end else (2 * math.pi - to_end, -1.0)
    count = _steps(radius, sweep, sagitta)
    inner = [
        Point(
            centre.x + radius * math.cos(a_start + sense * sweep * i / count),
            centre.y + radius * math.sin(a_start + sense * sweep * i / count),
        )
        for i in range(1, count)
    ]
    return (start, *inner, end)
