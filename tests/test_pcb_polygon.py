"""Plane geometry for the board reader: points, boxes, polygons, distances, crossings, hulls and flattened arcs."""

from __future__ import annotations

import math
from itertools import pairwise

import pytest
from hypothesis import given
from hypothesis import strategies as st

from kicad_skill.domain.pcb.polygon import (
    MAX_SAGITTA,
    Box,
    Crossing,
    Point,
    Polygon,
    convex_hull,
    flatten_arc,
    flatten_circle,
    point_segment_distance,
    polygon_distance,
    polygons_intersect,
    regular_polygon,
    segment_crossing,
)

SQUARE = Polygon((Point(0, 0), Point(4, 0), Point(4, 4), Point(0, 4)))
# An L: the notch (2..4, 2..4) is outside.
ELL = Polygon((Point(0, 0), Point(4, 0), Point(4, 2), Point(2, 2), Point(2, 4), Point(0, 4)))


def test_a_polygon_needs_three_points() -> None:
    with pytest.raises(ValueError, match="at least 3 points"):
        Polygon((Point(0, 0), Point(1, 1)))


def test_area_and_box_of_a_concave_polygon() -> None:
    assert ELL.area == 12.0
    assert ELL.box == Box(0, 0, 4, 4)


@pytest.mark.parametrize(
    ("point", "inside"),
    [
        (Point(1, 1), True),
        (Point(3, 1), True),
        (Point(3, 3), False),  # in the notch
        (Point(5, 1), False),
        (Point(4, 1), True),  # on an edge counts as inside
        (Point(2, 3), True),  # on the notch's edge
        (Point(0, 0), True),  # a corner
    ],
)
def test_point_in_polygon(point: Point, inside: bool) -> None:
    assert ELL.contains(point) is inside


def test_a_point_in_the_gap_of_a_u_is_outside_although_its_ray_crosses_twice() -> None:
    u_shape = Polygon(
        (Point(0, 0), Point(6, 0), Point(6, 4), Point(4, 4), Point(4, 1), Point(2, 1), Point(2, 4), Point(0, 4))
    )
    assert not u_shape.contains(Point(3, 3))
    assert u_shape.contains(Point(1, 3)) and u_shape.contains(Point(5, 3))


@pytest.mark.parametrize(
    ("segment", "expected"),
    [
        ((Point(0, 0), Point(4, 4), Point(0, 4), Point(4, 0)), Crossing.PROPER),
        ((Point(0, 0), Point(4, 0), Point(2, 0), Point(2, 3)), Crossing.TOUCH),  # T: an end on the other
        ((Point(0, 0), Point(2, 0), Point(2, 0), Point(3, 1)), Crossing.TOUCH),  # shared end
        ((Point(0, 0), Point(4, 0), Point(2, 0), Point(6, 0)), Crossing.TOUCH),  # collinear overlap
        ((Point(0, 0), Point(1, 0), Point(2, 0), Point(3, 0)), Crossing.NONE),  # collinear apart
        ((Point(0, 0), Point(4, 0), Point(0, 1), Point(4, 1)), Crossing.NONE),  # parallel
        ((Point(0, 0), Point(1, 1), Point(3, 0), Point(2, 1)), Crossing.NONE),
    ],
)
def test_segment_crossing_tells_proper_from_touching(
    segment: tuple[Point, Point, Point, Point], expected: Crossing
) -> None:
    assert segment_crossing(*segment) is expected
    a, b, c, d = segment
    assert segment_crossing(c, d, a, b) is expected
    assert segment_crossing(b, a, d, c) is expected


@pytest.mark.parametrize(
    ("point", "distance"),
    [(Point(2, 3), 3.0), (Point(-3, 4), 5.0), (Point(7, -4), 5.0), (Point(1, 0), 0.0)],
)
def test_point_segment_distance(point: Point, distance: float) -> None:
    assert point_segment_distance(point, Point(0, 0), Point(4, 0)) == pytest.approx(distance)


def test_point_segment_distance_to_a_zero_length_segment() -> None:
    assert point_segment_distance(Point(3, 4), Point(0, 0), Point(0, 0)) == pytest.approx(5.0)


def _square(x: float, y: float, size: float = 1.0) -> Polygon:
    return Polygon((Point(x, y), Point(x + size, y), Point(x + size, y + size), Point(x, y + size)))


@pytest.mark.parametrize(
    ("other", "intersects", "distance"),
    [
        (_square(5, 0), False, 1.0),  # beside, 1 mm gap
        (_square(4, 0), True, 0.0),  # touching edges
        (_square(3, 3), True, 0.0),  # overlapping corner
        (_square(1, 1), True, 0.0),  # wholly inside
        (_square(-10, -10, 30), True, 0.0),  # wholly around
        (_square(7, 8), False, 5.0),  # diagonal: corner (4,4) to corner (7,8)
    ],
)
def test_polygon_intersection_and_distance(other: Polygon, intersects: bool, distance: float) -> None:
    assert polygons_intersect(SQUARE, other) is intersects
    assert polygons_intersect(other, SQUARE) is intersects
    assert polygon_distance(SQUARE, other) == pytest.approx(distance)
    assert polygon_distance(other, SQUARE) == pytest.approx(distance)


def test_a_part_in_the_notch_of_a_concave_polygon_does_not_intersect_it() -> None:
    notch = _square(2.5, 2.5, 1.0)
    assert not polygons_intersect(ELL, notch)
    assert polygon_distance(ELL, notch) == pytest.approx(0.5)


def test_convex_hull_drops_inner_and_collinear_points() -> None:
    points = [Point(0, 0), Point(2, 0), Point(4, 0), Point(4, 4), Point(0, 4), Point(1, 1), Point(2, 2)]
    hull = convex_hull(points)
    assert set(hull.points) == {Point(0, 0), Point(4, 0), Point(4, 4), Point(0, 4)}
    assert hull.area == 16.0


def test_the_hull_of_too_few_points_is_their_box() -> None:
    assert convex_hull([Point(1, 1), Point(3, 1)]).box == Box(1, 1, 3, 1)


def test_box_helpers() -> None:
    box = Box.around([Point(3, 1), Point(-1, 2), Point(0, 5)])
    assert box == Box(-1, 1, 3, 5)
    assert (box.width, box.height, box.centre) == (4, 4, Point(1, 3))
    assert box.contains(Point(3, 5)) and not box.contains(Point(3.1, 5))
    assert box.overlaps(Box(3, 5, 9, 9)) and not box.overlaps(Box(3.1, 0, 9, 9))
    assert box.polygon().area == 16


def test_regular_polygon_has_its_corners_on_the_circle() -> None:
    shape = regular_polygon(Point(1, 2), 3.0, 16)
    assert len(shape.points) == 16
    assert all(math.dist((p.x, p.y), (1, 2)) == pytest.approx(3.0) for p in shape.points)


def _sagitta(points: tuple[Point, ...], centre: Point, radius: float) -> float:
    """The largest gap between a chord's midpoint and the circle."""
    middles = [((a.x + b.x) / 2, (a.y + b.y) / 2) for a, b in pairwise(points)]
    return max(radius - math.dist(middle, (centre.x, centre.y)) for middle in middles)


@pytest.mark.parametrize("radius", [0.2, 1.0, 5.0, 40.0])
def test_a_flattened_arc_keeps_its_ends_and_stays_within_the_sagitta(radius: float) -> None:
    start, mid, end = Point(radius, 0), Point(0, -radius), Point(-radius, 0)  # the upper half, through y < 0
    points = flatten_arc(start, mid, end)
    assert points[0] == start and points[-1] == end
    assert all(p.y <= 1e-9 for p in points), "the arc runs through its middle point, not the other way round"
    assert _sagitta(points, Point(0, 0), radius) <= MAX_SAGITTA + 1e-12


def test_an_arc_through_the_other_side_goes_the_long_way() -> None:
    # start and end as before, the middle below: the lower half.
    points = flatten_arc(Point(1, 0), Point(0, 1), Point(-1, 0))
    assert all(p.y >= -1e-9 for p in points)


def test_a_three_quarter_arc_is_flattened_whole() -> None:
    # From +x through -x to +y (y down: 0, then 270, 180, 90 degrees), never through the quarter between.
    points = flatten_arc(Point(1, 0), Point(-1, 0), Point(0, 1))
    angles = [math.degrees(math.atan2(p.y, p.x)) % 360 for p in points]
    assert not [a for a in angles if 1e-6 < a < 90 - 1e-6]
    assert [a for a in angles if 240 < a < 300]
    assert len(points) > 8


def test_a_straight_arc_is_its_chord() -> None:
    assert flatten_arc(Point(0, 0), Point(1, 0), Point(2, 0)) == (Point(0, 0), Point(2, 0))


def test_a_flattened_circle_stays_within_the_sagitta() -> None:
    circle = flatten_circle(Point(0, 0), 10.0)
    closed = (*circle.points, circle.points[0])
    assert _sagitta(closed, Point(0, 0), 10.0) <= MAX_SAGITTA + 1e-12


_COORD = st.floats(min_value=-50, max_value=50, allow_nan=False, allow_infinity=False)


@given(st.lists(st.tuples(_COORD, _COORD), min_size=3, max_size=30))
def test_every_point_lies_in_its_convex_hull(raw: list[tuple[float, float]]) -> None:
    points = [Point(x, y) for x, y in raw]
    hull = convex_hull(points)
    assert all(hull.contains(p) for p in points)


@given(_COORD, _COORD, _COORD, _COORD)
def test_the_distance_between_two_squares_matches_their_boxes(x1: float, y1: float, x2: float, y2: float) -> None:
    a, b = _square(x1, y1, 2), _square(x2, y2, 3)
    dx = max(0.0, max(x1, x2) - min(x1 + 2, x2 + 3))
    dy = max(0.0, max(y1, y2) - min(y1 + 2, y2 + 3))
    assert polygon_distance(a, b) == pytest.approx(math.hypot(dx, dy), abs=1e-9)
