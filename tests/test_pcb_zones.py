"""The zone writer: pours, holes, fences and their names, read back through the board reader."""

from __future__ import annotations

import pytest
from role_fixtures import board

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.polygon import Box, Point, Polygon
from kicad_skill.domain.pcb.zones import (
    COPPER_LAYERS,
    Connection,
    ZoneError,
    ZoneShape,
    filled_areas,
    grow,
    insert_items,
    keepout_item,
    pour_shapes,
    remove_named,
    zone_item,
)

BOARD = Box(0, 0, 50, 40).polygon()


def test_a_given_outline_is_poured_as_it_is() -> None:
    inner = Box(10, 10, 20, 20).polygon()
    assert pour_shapes({"GNDA": inner, "GNDD": None}, BOARD, split_gap=0.5)["GNDA"] == ZoneShape(inner)


def test_the_rest_pour_is_the_board_with_the_other_outline_cut_out_a_split_gap_wider() -> None:
    shapes = pour_shapes({"GNDA": Box(10, 10, 20, 20).polygon(), "GNDD": None}, BOARD, split_gap=0.5)
    rest = shapes["GNDD"]
    assert rest.outline == BOARD
    assert [hole.box for hole in rest.holes] == [Box(9.5, 9.5, 20.5, 20.5)]


def test_a_hole_reaching_past_the_board_is_clipped_to_it() -> None:
    shapes = pour_shapes({"GNDA": Box(30, 20, 60, 50).polygon(), "GNDD": None}, BOARD, split_gap=0.5)
    assert [hole.box for hole in shapes["GNDD"].holes] == [Box(29.5, 19.5, 50, 40)]


def test_two_pours_without_an_outline_are_refused() -> None:
    with pytest.raises(ZoneError, match="only one pour"):
        pour_shapes({"GNDA": None, "GNDD": None}, BOARD, split_gap=0.5)


def test_grow_moves_every_edge_out_of_an_l_shape() -> None:
    l_shape = Polygon(tuple(Point(x, y) for x, y in ((0, 0), (4, 0), (4, 2), (2, 2), (2, 4), (0, 4))))
    grown = grow(l_shape, 1.0)
    assert grown.box == Box(-1, -1, 5, 5)
    assert Point(3, 3) in grown.points


def test_a_pour_and_a_fence_read_back_as_a_pour_with_a_hole_and_a_keep_out() -> None:
    shape = ZoneShape(BOARD, (Box(10, 10, 20, 20).polygon(),))
    text = insert_items(
        board(),
        [
            zone_item("GND", "B.Cu", shape, name="pour GND", connection=Connection.SOLID, priority=1),
            keepout_item(Box(1, 1, 3, 3).polygon(), COPPER_LAYERS, name="fence GNDA"),
        ],
    )
    pour, fence = read_board(text).zones
    assert (pour.net, pour.layers, pour.is_keepout) == ("GND", ("B.Cu",), False)
    assert [p.box for p in pour.polygons] == [BOARD.box, Box(10, 10, 20, 20)]
    assert "(connect_pads yes (clearance 0.3))" in text
    assert (fence.net, fence.layers, fence.keepout) == ("", COPPER_LAYERS, ("tracks", "vias"))


def test_a_fence_may_allow_vias() -> None:
    text = insert_items(board(), [keepout_item(Box(1, 1, 3, 3).polygon(), ("F.Cu",), name="x", vias=True)])
    assert read_board(text).zones[0].keepout == ("tracks",)


def test_the_same_request_writes_the_same_text() -> None:
    shape = ZoneShape(BOARD)
    assert zone_item("GND", "F.Cu", shape, name="pour GND") == zone_item("GND", "F.Cu", shape, name="pour GND")


def test_remove_named_takes_only_the_items_of_that_name() -> None:
    fence = keepout_item(Box(1, 1, 3, 3).polygon(), COPPER_LAYERS, name="fence GNDA 0")
    pour = zone_item("GND", "F.Cu", ZoneShape(BOARD), name="pour GND")
    text = insert_items(board(), [fence, pour])
    left = remove_named(text, ["fence"])
    assert [z.net for z in read_board(left).zones] == ["GND"]
    assert remove_named(left, ["fence"]) == left


def test_filled_areas_sums_the_fill_per_layer_of_the_named_zones() -> None:
    pour = zone_item("GND", "F.Cu", ZoneShape(BOARD), name="cooling U1").replace(
        "(polygon", '(filled_polygon (layer "F.Cu") (pts (xy 0 0) (xy 4 0) (xy 4 2) (xy 0 2))) (polygon', 1
    )
    text = insert_items(board(), [pour])
    assert filled_areas(text, "cooling U1") == {"F.Cu": 8.0}
    assert filled_areas(text, "cooling U2") == {}


def test_insert_items_refuses_a_text_that_is_not_a_board() -> None:
    with pytest.raises(ZoneError):
        insert_items("not a board", [])
