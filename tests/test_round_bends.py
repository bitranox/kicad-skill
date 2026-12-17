"""Bends of routed tracks made round: tangent arcs, chamfers as one arc, jogs, what is kept clear of, what is left."""

from __future__ import annotations

import math
from itertools import pairwise

import pytest
from role_fixtures import board, pad, via

from kicad_skill.domain.pcb.geometry import TrackView, read_board
from kicad_skill.domain.pcb.keep_clear import TrackGaps
from kicad_skill.domain.pcb.polygon import Point, point_polygon_distance, point_segment_distance
from kicad_skill.domain.pcb.round_bends import RoundedBends, round_bends

GAPS = TrackGaps(copper=0.2, hole=0.25, edge=0.5)


def track(*points: tuple[float, float], net: str = "A", width: float = 0.4, layer: str = "F.Cu") -> str:
    return "\n".join(
        f'\t(segment (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (width {width}) (layer "{layer}") (net "{net}"))'
        for a, b in pairwise(points)
    )


def part(ref: str, x: float, y: float, net: str, size: float = 1.0) -> str:
    one = pad("1", 0, 0, net).replace("(size 1 1)", f"(size {size} {size})")
    shown = f'(property "Reference" "{ref}" (at 0 0) (layer "F.Fab"))'
    return f'\t(footprint "Lib:P" (layer "F.Cu") (at {x} {y}) {shown} {one})'


def rounded(*items: str, gaps: TrackGaps = GAPS) -> RoundedBends:
    return round_bends(board(*items), gaps=gaps)


def tracks_of(done: RoundedBends) -> tuple[TrackView, ...]:
    return read_board(done.text).tracks


def radius_of(arc: TrackView) -> float:
    """The radius from the chord and the arc's height over it."""
    assert arc.mid is not None
    half = math.dist((arc.start.x, arc.start.y), (arc.end.x, arc.end.y)) / 2
    height = point_segment_distance(arc.mid, arc.start, arc.end)
    return (half**2 + height**2) / (2 * height)


def joined(tracks: tuple[TrackView, ...], *ends: tuple[float, float]) -> bool:
    """The tracks are one unbroken line between the two ``ends``."""
    count: dict[tuple[float, float], int] = {}
    for one in tracks:
        for p in (one.start, one.end):
            count[p.x, p.y] = count.get((p.x, p.y), 0) + 1
    return {p for p, n in count.items() if n == 1} == set(ends) and max(count.values()) <= 2


def test_a_square_corner_becomes_a_tangent_arc_of_three_widths() -> None:
    done = rounded(track((10, 10), (20, 10), (20, 20)))
    (arc,) = [t for t in tracks_of(done) if t.is_arc]
    assert (done.rounded, done.merged, done.left) == (1, 0, ())
    assert radius_of(arc) == pytest.approx(1.2, abs=0.001)
    assert {(arc.start.x, arc.start.y), (arc.end.x, arc.end.y)} == {(18.8, 10.0), (20.0, 11.2)}
    assert joined(tracks_of(done), (10, 10), (20, 20))
    assert {t.width for t in tracks_of(done)} == {0.4}


def test_a_chamfered_corner_becomes_one_arc_close_to_the_chamfer() -> None:
    done = rounded(track((10, 10), (19, 10), (20, 11), (20, 20)))
    (arc,) = [t for t in tracks_of(done) if t.is_arc]
    assert (done.rounded, done.merged, done.left) == (1, 1, ())
    assert arc.mid is not None
    assert point_segment_distance(arc.mid, Point(19, 10), Point(20, 11)) < 0.01
    assert joined(tracks_of(done), (10, 10), (20, 20))


def test_a_long_diagonal_keeps_its_straight_and_gets_an_arc_at_either_end() -> None:
    done = rounded(track((5, 10), (10, 10), (20, 20), (25, 20)))
    assert (done.rounded, done.merged, done.left) == (2, 0, ())
    assert joined(tracks_of(done), (5, 10), (25, 20))


def test_a_grid_jog_is_straightened_so_that_the_bend_beside_it_gets_an_arc() -> None:
    done = rounded(track((10, 20), (14.9, 15.1), (15, 15.1), (15, 10)))
    assert (done.rounded, done.left) == (1, ())
    assert joined(tracks_of(done), (10, 20), (15, 10))


def test_an_arc_shrinks_where_another_net_stands_in_the_corner_and_keeps_the_clearance() -> None:
    other = part("R1", 18.9, 11.1, "B")
    free = rounded(track((10, 10), (20, 10), (20, 20)))
    tight = rounded(track((10, 10), (20, 10), (20, 20)), other)
    (wide,) = [t for t in tracks_of(free) if t.is_arc]
    (arc,) = [t for t in tracks_of(tight) if t.is_arc]
    assert radius_of(arc) < radius_of(wide)
    copper = read_board(tight.text).footprint("R1").pads[0].outline
    assert min(point_polygon_distance(p, copper) for p in arc.points) - 0.2 >= 0.2 - 1e-3


def test_a_corner_no_arc_fits_stays_and_is_named_with_the_reason() -> None:
    line = track((10, 10), (20, 10), (20, 20))
    done = rounded(line, part("R1", 19.29, 10.71, "B"))
    (left,) = done.left
    assert (left.net, left.layer, left.at, left.turn) == ("A", "F.Cu", Point(20, 10), 90.0)
    assert left.reason == "no arc keeps clear of what lies beside it"
    assert done.rounded == 0
    assert line in done.text


def test_a_chamfer_whose_one_arc_has_no_room_outside_gets_an_arc_at_either_end() -> None:
    # the wall stands where the outer straights would run on to meet
    done = rounded(track((10, 10), (19, 10), (20, 11), (20, 20)), part("R1", 20.28, 9.72, "B", 0.4))
    assert done.left == ()
    walls = read_board(done.text).footprint("R1").pads[0].outline
    assert min(point_polygon_distance(p, walls) for t in tracks_of(done) for p in t.points) - 0.2 >= 0.2 - 1e-3


def test_a_branch_stays_where_it_is() -> None:
    items = (track((10, 10), (20, 10), (20, 20)), track((20, 10), (30, 10)))
    done = rounded(*items)
    assert (done.rounded, done.left) == (0, ())
    assert done.text == board(*items)


def test_a_track_ending_on_a_straight_keeps_the_straight_under_it() -> None:
    done = rounded(track((10, 10), (20, 10), (20, 20)), track((19.5, 10), (19.5, 5)))
    (arc,) = [t for t in tracks_of(done) if t.is_arc]
    assert max(20 - arc.start.x, 20 - arc.end.x) <= 0.5 + 1e-6
    on_line = [t for t in tracks_of(done) if point_segment_distance(Point(19.5, 10), t.start, t.end) < 1e-6]
    assert len(on_line) >= 2


def test_a_bend_inside_its_own_pad_or_via_is_covered_and_left_alone() -> None:
    line = track((10, 10), (20, 10), (20, 20))
    assert rounded(line, part("R1", 20, 10, "A")).text == board(line, part("R1", 20, 10, "A"))
    with_via = (line, via(20, 10, "A"))
    assert (rounded(*with_via).rounded, rounded(*with_via).left) == (0, ())


def test_two_widths_meeting_at_a_corner_are_named() -> None:
    done = rounded(track((10, 10), (20, 10)), track((20, 10), (20, 20), width=0.8))
    (left,) = done.left
    assert (left.at, left.reason) == (Point(20, 10), "the two tracks differ in width")


def test_another_layers_copper_does_not_stand_in_the_way_but_a_hole_does() -> None:
    line = track((10, 10), (20, 10), (20, 20))
    under = track((18, 12), (22, 8), net="B", layer="B.Cu")
    (arc,) = [t for t in tracks_of(rounded(line, under)) if t.is_arc]
    assert radius_of(arc) == pytest.approx(1.2, abs=0.001)
    drilled = '(pad "" np_thru_hole circle (at 0 0) (size 0.8 0.8) (drill 0.8) (layers "*.Mask"))'
    hole = f'\t(footprint "Lib:H" (layer "F.Cu") (at 19.1 10.9) {drilled})'
    (arc,) = [t for t in tracks_of(rounded(line, hole)) if t.is_arc]
    assert min(math.dist((p.x, p.y), (19.1, 10.9)) for p in arc.points) >= 0.4 + 0.2 + 0.25 - 1e-3


def test_rounding_twice_changes_nothing_more() -> None:
    once = rounded(track((10, 10), (19, 10), (20, 11), (20, 20)))
    again = round_bends(once.text, gaps=GAPS)
    assert (again.rounded, again.left, again.text) == (0, (), once.text)
