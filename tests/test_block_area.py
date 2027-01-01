"""A block's area: the union of its courtyards grown by the margin, cut back to the board, and the margin's floor."""

from __future__ import annotations

import math
import tracemalloc
from itertools import pairwise

import pytest
from board_fixtures import FROZEN_BOARD_DIR
from role_fixtures import board, pad, part

from kicad_skill.domain.pcb.block_area import (
    DEFAULT_TRACK_WIDTH,
    MAX_CELLS,
    STEP,
    BlockAreaError,
    area_margin,
    block_area,
    margin_floor,
)
from kicad_skill.domain.pcb.cell_outline import outer_loops
from kicad_skill.domain.pcb.cut_out import cut_out
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.polygon import Box, Point, Polygon
from kicad_skill.domain.pcb.roles import derive_roles
from kicad_skill.domain.schematic.netlist import parse_netlist

#: The board is 50 x 40 mm; every part has a 4 x 2 mm courtyard centred on it (role_fixtures).
_HALF_W, _HALF_H = 2.0, 1.0
_PROJECT = (
    '{"board": {"design_settings": {"rules": {"min_copper_edge_clearance": 0.3}}}, '
    '"net_settings": {"classes": [{"name": "RouteLast", "track_width": 1.0}, {"name": "Default", "track_width": 0.4}]}}'
)


def _r(ref: str, x: float, y: float) -> str:
    return part(ref, x, y, pad("1", -1, 0, f"{ref}_A"), pad("2", 1, 0, f"{ref}_B"))


def _area(*items: str, members: tuple[str, ...] = ("R1",), margin: float = 0.5) -> tuple[Polygon, ...]:
    return block_area(read_board(board(*items)), members, margin=margin)


def _inside(pieces: tuple[Polygon, ...], point: Point) -> bool:
    return any(piece.contains(point) for piece in pieces)


def _ring(box: Box, by: float) -> list[Point]:
    """24 points ``by`` from ``box``, round its corners: each corner pushed out by ``by`` in six directions."""
    points: list[Point] = []
    for k in range(24):
        turn = 2 * math.pi * k / 24
        dx, dy = math.cos(turn), math.sin(turn)
        x, y = (box.x1 if dx > 0 else box.x0), (box.y1 if dy > 0 else box.y0)
        points.append(Point(x + by * dx, y + by * dy))
    return points


def test_the_area_covers_the_courtyard_grown_by_the_margin_and_reaches_at_most_two_cells_past_it() -> None:
    (piece,) = _area(_r("R1", 20, 20), margin=0.5)
    courtyard = Box(20 - _HALF_W, 20 - _HALF_H, 20 + _HALF_W, 20 + _HALF_H)
    assert all(piece.contains(point) for point in _ring(courtyard, 0.5))
    assert not any(piece.contains(point) for point in _ring(courtyard, 0.5 + 2 * STEP + 1e-6))


@pytest.mark.parametrize("margin", [0.5, 0.53, 0.77])
def test_every_point_the_margin_away_is_covered_also_between_the_grids_cells(margin: float) -> None:
    (piece,) = _area(_r("R1", 20, 20), margin=margin)
    courtyard = Box(20 - _HALF_W, 20 - _HALF_H, 20 + _HALF_W, 20 + _HALF_H)
    assert [point for point in _ring(courtyard, margin) if not piece.contains(point)] == []


def test_the_area_holds_a_few_bytes_per_cell_of_the_grid() -> None:
    side = 20.0
    big = read_board(
        board(
            '\t(footprint "X" (layer "F.Cu") (at 25 20) (property "Reference" "R1" (at 0 0) (layer "F.Fab"))'
            f' (fp_rect (start -{side / 2} -{side / 2}) (end {side / 2} {side / 2}) (layer "F.CrtYd")))'
        )
    )
    cells = ((side + 2 * 0.5) / STEP) ** 2
    tracemalloc.start()
    try:
        block_area(big, ["R1"], margin=0.5)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    # the grid is one byte per cell and the traced outline grows with the perimeter (measured: 5 bytes a cell in
    # all); a cache of every judged corner, or a list of cells, costs some hundred bytes a cell
    assert peak < 16 * cells, f"{peak / cells:.1f} bytes per cell"


def test_a_larger_margin_grows_the_area() -> None:
    (small,) = _area(_r("R1", 20, 20), margin=0.5)
    (large,) = _area(_r("R1", 20, 20), margin=1.5)
    assert large.box.x1 - small.box.x1 == pytest.approx(1.0, abs=2 * STEP)


def _only(pieces: tuple[Polygon, ...]) -> Polygon:
    assert len(pieces) == 1
    return pieces[0]


def _courtyard_points(x: float, y: float) -> list[Point]:
    """Points a tenth apart over the whole courtyard of a part at ``(x, y)``, its edges included."""
    return [Point(x - _HALF_W + i / 10, y - _HALF_H + j / 10) for i in range(41) for j in range(21)]


def test_parts_that_stand_apart_are_joined_into_one_piece_holding_both_and_the_way_between() -> None:
    piece = _only(_area(_r("R1", 15, 20), _r("R2", 15 + 2 * _HALF_W + 10, 24), members=("R1", "R2")))
    assert all(piece.contains(point) for point in (*_courtyard_points(15, 20), *_courtyard_points(29, 24)))
    assert piece.contains(Point(22, 22))


def test_the_joined_area_keeps_the_margin_round_the_parts() -> None:
    piece = _only(_area(_r("R1", 15, 20), _r("R2", 35, 20), members=("R1", "R2"), margin=0.7))
    both = Box(15 - _HALF_W, 20 - _HALF_H, 35 + _HALF_W, 20 + _HALF_H)
    assert all(piece.contains(point) for point in _ring(both, 0.7))
    assert not any(piece.contains(point) for point in _ring(both, 0.7 + 2 * STEP + 1e-6))


def test_parts_whose_grown_areas_meet_keep_their_union_its_inner_corner_left_out() -> None:
    corner = (_r("R1", 15, 15), _r("R2", 19.5, 15), _r("R3", 15, 17.5))
    piece = _only(_area(*corner, members=("R1", "R2", "R3")))
    # inside the convex hull of the three courtyards, and more than the margin from each of them
    assert not piece.contains(Point(18.9, 17.2))


def test_parts_on_both_sides_of_a_slot_across_the_board_stay_two_pieces() -> None:
    slot = '\t(gr_rect (start 24 1) (end 26 39) (layer "Edge.Cuts"))'
    pieces = _area(_r("R1", 15, 20), _r("R2", 35, 20), slot, members=("R1", "R2"))
    assert len(pieces) == 2
    assert _inside(pieces, Point(15, 20)) and _inside(pieces, Point(35, 20)) and not _inside(pieces, Point(25, 20))


def test_every_block_of_the_real_board_is_one_piece_at_the_margins_floor() -> None:
    (path,) = FROZEN_BOARD_DIR.glob("*.kicad_pcb")
    geometry = read_board(path.read_text(encoding="utf-8"))
    roles = derive_roles(geometry, netlist=parse_netlist(path.with_suffix(".net").read_text(encoding="utf-8")))
    margin = margin_floor(path.with_suffix(".kicad_pro").read_text(encoding="utf-8"))
    names = sorted({name for name in roles.blocks.values() if name})
    pieces = {name: len(block_area(geometry, roles.members(name), margin=margin)) for name in names}
    assert pieces == dict.fromkeys(names, 1)
    assert len(names) == 5, "the fixture's premise: the real board has five blocks"


@pytest.mark.parametrize(("x", "y"), [(20.01, 18.18), (20.53, 17.51)])
def test_grown_areas_that_meet_only_at_a_corner_still_hold_both_courtyards(x: float, y: float) -> None:
    pieces = _area(_r("R1", 15, 15), _r("R2", x, y), members=("R1", "R2"), margin=0.7)
    assert all(a.x == b.x or a.y == b.y for piece in pieces for a, b in pairwise([*piece.points, piece.points[0]]))
    assert [p for p in (*_courtyard_points(15, 15), *_courtyard_points(x, y)) if not _inside(pieces, p)] == []


def test_a_part_ringed_by_its_own_block_lies_in_one_piece_with_no_hole_under_it() -> None:
    spots = [(x, y) for x in (16, 20.5, 25, 29.5, 34) for y in (12, 28)]
    spots += [(x, y) for x in (16, 34) for y in (14.5, 17, 19.5, 22, 24.5, 26)]
    # the last part stands out of the ring's side, so the union is not its own hull
    parts = {f"R{k}": spot for k, spot in enumerate([(25, 20), *spots, (38.2, 20)])}
    text = board(*(_r(ref, x, y) for ref, (x, y) in parts.items()))
    pieces = block_area(read_board(text), list(parts), margin=0.7)
    assert [piece.contains(Point(25, 20)) for piece in pieces] == [True]
    assert not _inside(pieces, Point(37.4, 25)), "the union was replaced by its hull"
    cut = read_board(cut_out(text, members=list(parts), area=pieces, grounds=()).text)
    assert cut.outline is not None
    assert cut.cutouts == ()


def test_parts_outside_the_block_add_no_area() -> None:
    pieces = _area(_r("R1", 10, 20), _r("R2", 30, 20), members=("R1",))
    assert _inside(pieces, Point(10, 20))
    assert not _inside(pieces, Point(30, 20))


@pytest.mark.parametrize(("x", "y"), [(2.2, 20), (47.8, 38.8)], ids=["left edge", "bottom right corner"])
def test_the_area_is_cut_back_to_the_board_outline(x: float, y: float) -> None:
    (piece,) = _area(_r("R1", x, y), margin=1.0)
    assert all(0.0 <= point.x <= 50.0 and 0.0 <= point.y <= 40.0 for point in piece.points)
    # the grid does not line up with the outline, so the area's edge stands up to one cell inside the board's
    near = 1.5 * STEP
    assert piece.contains(Point(near if x < 25 else 50 - near, y if y < 30 else 40 - near))


def test_a_hole_inside_a_cluster_of_cells_is_not_traced() -> None:
    ring = [bytearray([1, 1, 1]), bytearray([1, 0, 1]), bytearray([1, 1, 1])]
    assert outer_loops(ring) == [[(0, 0), (3, 0), (3, 3), (0, 3)]]


def test_the_area_leaves_out_a_cut_out_of_the_board() -> None:
    hole = '\t(gr_rect (start 23 19) (end 25 21) (layer "Edge.Cuts"))'
    pieces = _area(_r("R1", 20, 20), hole, margin=3.0)
    assert not _inside(pieces, Point(24, 20))
    assert _inside(pieces, Point(20, 20))


def test_a_member_the_board_lacks_is_refused_by_name() -> None:
    with pytest.raises(BlockAreaError, match="no part R9"):
        _area(_r("R1", 20, 20), members=("R1", "R9"))


def test_a_board_without_an_outline_is_refused() -> None:
    text = "(kicad_pcb (version 20260206)\n" + _r("R1", 20, 20) + "\n)\n"
    with pytest.raises(BlockAreaError, match="no outline"):
        block_area(read_board(text), ["R1"], margin=0.5)


def test_a_block_off_the_board_is_refused() -> None:
    with pytest.raises(BlockAreaError, match="lies on the board"):
        _area(_r("R1", 80, 80))


def test_a_block_larger_than_the_cell_cap_is_refused_before_any_cell_is_made() -> None:
    wide = (
        '\t(footprint "X" (layer "F.Cu") (at 0 0) (property "Reference" "R1" (at 0 0) (layer "F.Fab"))'
        ' (fp_rect (start 0 0) (end 400 400) (layer "F.CrtYd")))'
    )
    assert (400 / STEP) ** 2 > MAX_CELLS
    with pytest.raises(BlockAreaError, match=r"more than this check reads: 40000 mm2 .*200 x 200 mm"):
        _area(wide)


def test_the_margin_floor_is_the_edge_clearance_plus_the_default_class_width() -> None:
    assert margin_floor(_PROJECT) == pytest.approx(0.7)


def test_the_margin_floor_falls_back_to_kicads_defaults_without_a_project() -> None:
    assert margin_floor(None) == pytest.approx(0.5 + DEFAULT_TRACK_WIDTH)
    assert margin_floor("not json") == pytest.approx(0.5 + DEFAULT_TRACK_WIDTH)


def test_no_margin_given_takes_the_floor_and_a_larger_one_is_kept() -> None:
    assert area_margin(_PROJECT, None) == pytest.approx(0.7)
    assert area_margin(_PROJECT, 1.2) == 1.2


def test_a_margin_below_the_floor_is_refused_naming_the_floor() -> None:
    with pytest.raises(BlockAreaError, match=r"0\.5 mm is below the board's floor of 0\.7 mm"):
        area_margin(_PROJECT, 0.5)


@pytest.mark.parametrize("margin", [math.nan, math.inf, -math.inf])
def test_a_margin_that_is_not_a_finite_number_is_refused(margin: float) -> None:
    with pytest.raises(BlockAreaError, match=f"a margin of {margin} mm is not a finite"):
        area_margin(_PROJECT, margin)
