"""Stitch vias: a filled piece of a ground net that nothing joins to the rest gets a via into the copper of its net on
the other layer, where that copper lies under it (rule 6: each ground's pour is one piece in itself)."""

from __future__ import annotations

import pytest
from role_fixtures import board, pad, part, via

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.polygon import Box, Point, point_segment_distance
from kicad_skill.domain.pcb.stitch import StitchRules, stitch_items, stitch_points

Rect = tuple[float, float, float, float]


def _pts(box: Rect) -> str:
    x0, y0, x1, y1 = box
    return f"(pts (xy {x0} {y0}) (xy {x1} {y0}) (xy {x1} {y1}) (xy {x0} {y1}))"


def filled(layer: str, *pieces: Rect, net: str = "GND", name: str = "pour GND") -> str:
    """A zone of ``net`` on ``layer`` over the whole board, as KiCad saves it filled: one piece per box."""
    fills = " ".join(f'(filled_polygon (layer "{layer}") {_pts(piece)})' for piece in pieces)
    return (
        f'\t(zone (net "{net}") (net_name "{net}") (layer "{layer}") (name "kicad_skill:{name}")'
        f" (polygon {_pts((0, 0, 50, 40))}) {fills})"
    )


def _edge_gap(point: Point, box: Rect) -> float:
    corners = Box(*box).polygon()
    return min(point_segment_distance(point, a, b) for a, b in corners.edges())


#: The front pour in one piece; the back pour in two, the left one joined to the front by a via at (5, 10).
FRONT = filled("F.Cu", (0, 0, 40, 20))
BACK = filled("B.Cu", (0, 0, 15, 20), (25, 0, 40, 20))
JOINED = via(5, 10, "GND")


def test_a_piece_nothing_joins_gets_one_via_into_the_copper_over_it() -> None:
    (point,) = stitch_points(board(FRONT, BACK, JOINED), "GND")
    island = (25, 0, 40, 20)
    assert Box(*island).contains(point)
    reach = StitchRules().via_size / 2
    assert _edge_gap(point, island) >= reach - 1e-9


def test_pieces_already_joined_by_a_via_get_none() -> None:
    assert stitch_points(board(FRONT, BACK, JOINED, via(30, 10, "GND")), "GND") == ()


def test_a_through_hole_pad_of_the_net_joins_like_a_via() -> None:
    hole = '(pad "1" thru_hole circle (at 0 0) (size 1.6 1.6) (drill 0.8) (layers "*.Cu") (net "GND"))'
    tht = (
        f'\t(footprint "Lib:TH" (layer "F.Cu") (at 30 10) (property "Reference" "J1" (at 0 -2) (layer "F.Fab")) {hole})'
    )
    assert stitch_points(board(FRONT, BACK, JOINED, tht), "GND") == ()


def test_a_via_of_another_net_joins_nothing() -> None:
    assert len(stitch_points(board(FRONT, BACK, JOINED, via(30, 10, "SIG")), "GND")) == 1


def test_a_piece_with_no_copper_of_its_net_on_the_other_layer_gets_none() -> None:
    front = filled("F.Cu", (0, 0, 20, 20))
    assert stitch_points(board(front, BACK, JOINED), "GND") == ()


def test_two_zones_of_one_net_that_abut_on_a_layer_are_one_piece() -> None:
    # the front is two zones meeting at x = 20; only the back joins them by the via, so if abutting fills were
    # taken for separate pieces the right front zone would get a via of its own
    front = filled("F.Cu", (0, 0, 20, 20)) + "\n" + filled("F.Cu", (20, 0, 40, 20), name="cooling U1")
    back = filled("B.Cu", (0, 0, 40, 20))
    assert stitch_points(board(front, back, JOINED), "GND") == ()


def test_the_via_keeps_clear_of_a_via_keep_out_and_of_pads() -> None:
    keepout = (
        '\t(zone (layers "F.Cu" "B.Cu") (name "no vias") (keepout (tracks allowed) (vias not_allowed) (pads allowed)'
        f" (copperpour allowed) (footprints allowed)) (polygon {_pts((25, 0, 40, 14))}))"
    )
    blocker = part("R9", 32.5, 17, pad("1", 0, 0, "GND", w=15, h=1.6))
    (point,) = stitch_points(board(FRONT, BACK, JOINED, keepout, blocker), "GND")
    rules = StitchRules()
    assert point.y >= 14 + rules.via_size / 2 - 1e-9
    assert not Box(25, 16.2 - rules.via_size / 2 - rules.clearance, 40, 17.8).contains(point)


def test_an_island_joins_through_another_island_that_reaches_the_main_piece() -> None:
    # the back island at x 30..40 lies under no main copper; it reaches the main piece through the front island at
    # x 25..40, which lies over the main back piece at x 25..28
    front = filled("F.Cu", (0, 0, 20, 20), (25, 12, 40, 20))
    back = filled("B.Cu", (0, 0, 28, 20), (30, 0, 40, 20))
    first, second = stitch_points(board(front, back, via(5, 10, "GND")), "GND")
    assert Box(25, 12, 28, 20).contains(first)
    assert Box(30, 12, 40, 20).contains(second)


def test_islands_that_reach_only_each_other_get_no_via() -> None:
    # a via between two islands joins nothing to the rest of the net: the ground pass has to reach them anyway
    front = filled("F.Cu", (0, 0, 20, 20), (25, 0, 40, 20))
    back = filled("B.Cu", (0, 0, 20, 20), (25, 0, 40, 20))
    assert stitch_points(board(front, back, via(5, 10, "GND")), "GND") == ()


def test_nets_without_fill_get_none() -> None:
    assert stitch_points(board(FRONT, BACK, JOINED), "GNDA") == ()


def test_the_items_read_back_as_through_vias_of_the_net() -> None:
    points = (Point(30, 10), Point(32, 12))
    rules = StitchRules(via_size=0.8, via_drill=0.4)
    vias = read_board(board(*stitch_items(points, "GND", rules))).vias
    assert [(v.position, v.size, v.drill, v.net, v.layers) for v in vias] == [
        (p, 0.8, 0.4, "GND", ("F.Cu", "B.Cu")) for p in points
    ]


@pytest.mark.parametrize("size", [0.0, -0.6])
def test_rules_refuse_a_via_with_no_copper(size: float) -> None:
    with pytest.raises(ValueError, match="via_size"):
        StitchRules(via_size=size)


def test_an_overlap_too_thin_for_the_via_gets_none() -> None:
    # the island overlaps the front pour along a strip 0.4 mm wide, narrower than the 0.6 mm via
    front = filled("F.Cu", (0, 0, 25.4, 20))
    assert stitch_points(board(front, BACK, JOINED), "GND") == ()


def test_the_via_keeps_clear_of_a_pad_the_fill_covers() -> None:
    # a solidly joined pad of the net lies under the fill; the via may not land on it
    covered = part("R9", 32.5, 8, pad("1", 0, 0, "GND", w=15, h=16))
    (point,) = stitch_points(board(FRONT, BACK, JOINED, covered), "GND")
    rules = StitchRules()
    assert point.y >= 16 + rules.via_size / 2 + rules.clearance - 1e-9
