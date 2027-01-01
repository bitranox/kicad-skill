"""Holes in a pour's outline that nothing fills: what ``unfilled_holes`` finds and ``board pour-check`` tells.

The boards are small texts written in the test. A board without a ground pour is answered without KiCad, so what the
command prints is tested on one; ``test_pour_check_kicad.py`` has a ground with a hole.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from board_fixtures import FROZEN_BOARD_DIR
from click.testing import CliRunner

from kicad_skill.adapters.cli.root import cli
from kicad_skill.composition import build_testing
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.polygon import Box, Point, Polygon, regular_polygon
from kicad_skill.domain.pcb.zones import (
    PourRules,
    ZoneHole,
    pour_shapes,
    unfilled_holes,
    zone_item,
)

if TYPE_CHECKING:
    from pathlib import Path

BOARD = Box(0, 0, 60, 50).polygon()
HOLE = Box(20, 10, 40, 30)


def _zone(net: str, *shapes: Polygon | Box, layers: str = "F.Cu", extra: str = "") -> str:
    polygons = (shape.polygon() if isinstance(shape, Box) else shape for shape in shapes)
    drawn = " ".join(f"(polygon (pts {' '.join(f'(xy {p.x} {p.y})' for p in one.points)}))" for one in polygons)
    named = " ".join(f'"{layer}"' for layer in layers.split())
    return f'(zone (net "{net}") (layers {named}) {extra} {drawn})\n'


def _keepout(shape: Polygon | Box, *, pour: str = "not_allowed", layers: str = "F.Cu") -> str:
    rules = f"(keepout (tracks not_allowed) (vias not_allowed) (pads allowed) (copperpour {pour}))"
    return _zone("", shape, layers=layers, extra=rules)


def _text(*items: str) -> str:
    return f"(kicad_pcb\n{''.join(items)})\n"


def _holes(*items: str) -> list[tuple[str, str, tuple[float, ...], float]]:
    """Each hole told: net, layer, box and area, the numbers rounded to 0.001."""
    found = unfilled_holes(read_board(_text(*items)))
    return [
        (h.net, h.layer, tuple(round(v, 3) for v in (h.box.x0, h.box.y0, h.box.x1, h.box.y1)), round(h.area, 3))
        for h in found
    ]


GROUND = _zone("GND", BOARD, HOLE)
OPEN = ("GND", "F.Cu", (20, 10, 40, 30), 400)


def test_a_hole_left_by_a_zone_that_was_deleted_is_told_with_net_layer_box_and_area() -> None:
    assert unfilled_holes(read_board(_text(GROUND))) == (ZoneHole("GND", "F.Cu", HOLE, 400.0),)


def test_a_pour_without_a_hole_has_none() -> None:
    assert _holes(_zone("GND", BOARD)) == []


@pytest.mark.parametrize("net", ["VCC", "GND"])
def test_a_hole_another_pour_fills_is_not_told_whatever_its_net(net: str) -> None:
    assert _holes(GROUND, _zone(net, HOLE)) == []


def test_the_gap_beside_a_split_ground_is_no_hole() -> None:
    # pour_shapes cuts the hole 0.5 mm wider all round: a strip of 37 mm2 beside the pour that fills it
    concave = Polygon(tuple(Point(x, y) for x, y in ((20, 10), (40, 10), (40, 20), (30, 20), (30, 30), (20, 30))))
    shapes = pour_shapes({"GNDA": concave, "GNDD": None}, BOARD, split_gap=PourRules().split_gap)
    pours = [zone_item(net, "F.Cu", shape, name=f"pour {net}") for net, shape in shapes.items()]
    assert _holes(*pours) == []
    ((net, layer, box, area),) = _holes(pours[1])
    assert (net, layer, box) == ("GNDD", "F.Cu", (19.5, 9.5, 40.5, 30.5))
    assert area == pytest.approx(341, abs=0.01)


def test_of_a_hole_filled_in_part_the_rest_is_told() -> None:
    # the pour covers 20 to 30 and its gap 0.5 mm more
    assert _holes(GROUND, _zone("VCC", Box(20, 10, 30, 30))) == [("GND", "F.Cu", (30.5, 10, 40, 30), 190)]


def test_two_pieces_left_of_one_hole_are_one_entry() -> None:
    assert _holes(GROUND, _zone("VCC", Box(25, 5, 35, 35))) == [("GND", "F.Cu", (20, 10, 40, 30), 180)]


def test_a_rounding_step_between_hole_and_pour_does_not_widen_the_box() -> None:
    half = _zone("VCC", Box(20.500001, 10.500001, 29.5, 29.499999))
    assert _holes(GROUND, half) == [("GND", "F.Cu", (30, 10, 40, 30), 200)]


def test_a_level_edge_between_two_rows_is_measured_exactly() -> None:
    # the pour ends at 19.53 and its gap at 20.03, off every tenth of a millimetre
    assert _holes(GROUND, _zone("VCC", Box(20, 10, 40, 19.53))) == [("GND", "F.Cu", (20, 20.03, 40, 30), 199.4)]


def test_a_corner_just_above_the_lower_edge_does_not_cut_the_box_short() -> None:
    assert _holes(GROUND, _zone("VCC", Box(20, 10, 29.5, 29.492))) == [("GND", "F.Cu", (30, 10, 40, 30), 200)]


def test_an_absurdly_high_hole_is_measured_all_the_same() -> None:
    assert _holes(_zone("GND", Box(-1, -1, 11, 1e9), Box(0, 0, 10, 1e8))) == [("GND", "F.Cu", (0, 0, 10, 1e8), 1e9)]


def test_a_slanted_edge_is_measured() -> None:
    corner = Polygon((Point(20, 10), Point(40, 10), Point(20, 30)))
    ((_, _, box, area),) = _holes(_zone("GND", BOARD, corner))
    assert area == pytest.approx(200, abs=0.05)
    assert box == pytest.approx((20, 10, 40, 30), abs=0.1)


def test_a_round_hole_of_many_corners_keeps_its_area() -> None:
    disc = regular_polygon(Point(30, 25), 5, 4000)
    ((_, _, _, area),) = _holes(_zone("GND", BOARD, disc))
    assert area == pytest.approx(disc.area, abs=0.05)


def test_a_hole_under_a_keep_out_for_pours_is_not_told() -> None:
    assert _holes(GROUND, _keepout(HOLE)) == []


def test_a_rule_area_that_lets_pours_in_explains_no_hole() -> None:
    assert _holes(GROUND, _keepout(HOLE, pour="allowed")) == [OPEN]


def test_the_keep_out_of_a_footprint_counts() -> None:
    footprint = f'(footprint "X" (layer "F.Cu") (at 0 0) (property "Reference" "U1") {_keepout(HOLE)})\n'
    assert _holes(GROUND, footprint) == []


def test_a_teardrop_fills_nothing_and_a_pour_of_another_layer_neither() -> None:
    teardrop = _zone("GND", HOLE, extra="(attr (teardrop (type padvia)))")
    assert _holes(GROUND, teardrop, _zone("GND", HOLE, layers="B.Cu"), _keepout(HOLE, layers="B.Cu")) == [OPEN]


def test_each_layer_of_a_pour_is_told_for_itself() -> None:
    both = _zone("GND", BOARD, HOLE, layers="F.Cu B.Cu")
    back = ("GND", "B.Cu", *OPEN[2:])
    assert _holes(both) == [back, OPEN]
    assert _holes(both, _zone("VCC", HOLE)) == [back]


def test_the_layer_names_that_stand_for_several_are_read() -> None:
    outer, every = (_zone("GND", BOARD, HOLE, layers=name) for name in ("F&B.Cu", "*.Cu"))
    inner = _zone("VCC", Box(0, 0, 5, 5), layers="In1.Cu")
    assert [h[1] for h in _holes(outer, inner)] == ["B.Cu", "F.Cu"]
    assert [h[1] for h in _holes(every, inner)] == ["B.Cu", "F.Cu", "In1.Cu"]
    assert _holes(GROUND, _keepout(HOLE, layers="*.Cu")) == []
    assert _holes(_zone("GND", BOARD, HOLE, layers="In1.Cu"), _keepout(HOLE, layers="F&B.Cu")) != []


def test_a_zone_on_the_silkscreen_is_no_pour() -> None:
    assert _holes(_zone("", BOARD, HOLE, layers="F.SilkS")) == []


def test_every_inner_polygon_is_told_and_one_drawn_twice_once() -> None:
    small = Box(5, 5, 8, 8)
    found = _holes(_zone("GND", BOARD, HOLE, HOLE, small))
    assert found == [("GND", "F.Cu", (5, 5, 8, 8), 9), OPEN]


def test_an_inner_polygon_counts_only_inside_the_outline() -> None:
    assert _holes(_zone("GND", BOARD, Box(50, 10, 70, 20), Box(80, 0, 90, 10))) == [
        ("GND", "F.Cu", (50, 10, 60, 20), 100)
    ]


def test_a_pours_own_hole_does_not_fill_the_hole_of_another() -> None:
    assert _holes(GROUND, _zone("VCC", Box(15, 5, 45, 35), HOLE)) == [OPEN, ("VCC", "F.Cu", *OPEN[2:])]


def test_a_hole_under_one_square_millimetre_is_not_told() -> None:
    assert _holes(_zone("GND", BOARD, Box(5, 5, 6, 5.99))) == []
    assert _holes(_zone("GND", BOARD, Box(5, 5, 6, 6))) == [("GND", "F.Cu", (5, 5, 6, 6), 1)]
    assert _holes(_zone("GND", BOARD, Box(5, 5, 6, 6.01))) == [("GND", "F.Cu", (5, 5, 6, 6.01), 1.01)]


def test_the_order_of_the_zones_does_not_matter() -> None:
    zones = [GROUND, _zone("AGND", BOARD, HOLE, layers="In1.Cu"), _zone("GND", BOARD, HOLE, layers="B.Cu")]
    assert _holes(*zones) == _holes(*reversed(zones))
    assert [(h[0], h[1]) for h in _holes(*zones)] == [("AGND", "In1.Cu"), ("GND", "B.Cu"), ("GND", "F.Cu")]


def test_the_tht_board_has_no_hole() -> None:
    assert unfilled_holes(read_board((FROZEN_BOARD_DIR / "pwm_attiny_tht.kicad_pcb").read_text(encoding="utf-8"))) == ()


def test_the_command_prints_the_holes_and_an_empty_list_without_one(tmp_path: Path) -> None:
    told = [{"net": "VCC", "layer": "F.Cu", "box": [20.0, 10.0, 40.0, 30.0], "area": 400.0}]
    for zone, holes in ((_zone("VCC", BOARD, HOLE), told), (_zone("VCC", BOARD), [])):
        board = tmp_path / "p.kicad_pcb"
        board.write_text(_text(zone), encoding="utf-8")
        args = ["board", "pour-check", str(board)]
        bare = CliRunner().invoke(cli, [*args, "--json-bare"], obj=build_testing)
        text = CliRunner().invoke(cli, args, obj=build_testing)
        assert (bare.exit_code, json.loads(bare.stdout)["unfilled_holes"]) == (0, holes)
        assert text.stdout.startswith("board pour-check: yes\n")
        assert ('"unfilled_holes": []' in text.stdout) is (not holes)
