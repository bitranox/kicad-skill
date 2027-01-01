"""A block's cut-out: the area as the outline, the block's parts as written, everything else in reach as obstacles."""

from __future__ import annotations

import pytest
from role_fixtures import board, pad, part, track

from kicad_skill.domain.pcb.block_area import block_area
from kicad_skill.domain.pcb.cut_out import CutOut, CutOutError, cut_out
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.polygon import Box, Point
from kicad_skill.domain.sexpr import spans

#: The block's area: a box round R1 (at 10 10) and R2 (at 16 10), each with a 4 x 2 mm courtyard (role_fixtures).
_AREA = (Box(7, 8, 19, 12).polygon(),)


def _r(ref: str, x: float, y: float, first: str, second: str) -> str:
    return part(ref, x, y, pad("1", -1, 0, first), pad("2", 1, 0, second))


def _via(x: float, y: float, net: str, ident: str) -> str:
    return f'\t(via (at {x} {y}) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "{net}") (uuid "{ident}"))'


def _zone(net: str, box: tuple[float, float, float, float], *, keepout: bool = False, ident: str = "z") -> str:
    x0, y0, x1, y1 = box
    rule = " (keepout (tracks not_allowed) (vias not_allowed))" if keepout else ""
    return (
        f'\t(zone (net "{net}") (net_name "{net}") (layer "F.Cu") (uuid "{ident}"){rule}'
        f" (polygon (pts (xy {x0} {y0}) (xy {x1} {y0}) (xy {x1} {y1}) (xy {x0} {y1}))))"
    )


def _with_id(item: str, ident: str) -> str:
    return item[:-1] + f' (uuid "{ident}"))'


def _cut(*items: str, members: tuple[str, ...] = ("R1", "R2"), grounds: tuple[str, ...] = ("GND",)) -> CutOut:
    return cut_out(board(*items), members=members, area=_AREA, grounds=grounds)


def _pad_nets(text: str, reference: str) -> list[str]:
    fp = next(fp for fp in read_board(text).footprints if fp.reference == reference)
    return [pad.net for pad in fp.pads]


_BLOCK = (_r("R1", 10, 10, "A", "B"), _r("R2", 16, 10, "B", "GND"))


def test_the_outline_is_the_area_and_nothing_else_is_on_edge_cuts() -> None:
    cut = _cut(*_BLOCK)
    geometry = read_board(cut.text)
    assert geometry.outline is not None
    assert set(geometry.outline.points) == set(_AREA[0].points)
    assert geometry.cutouts == ()
    assert "gr_rect" not in cut.text


def test_each_piece_of_the_area_is_one_closed_outline() -> None:
    two = (Box(7, 8, 12, 12).polygon(), Box(14, 8, 19, 12).polygon())
    text = cut_out(board(*_BLOCK), members=("R1", "R2"), area=two, grounds=()).text
    geometry = read_board(text)
    assert geometry.outline is not None
    assert {frozenset(geometry.outline.points), *(frozenset(c.points) for c in geometry.cutouts)} == {
        frozenset(p.points) for p in two
    }


def test_the_blocks_parts_keep_their_nets_and_the_routed_nets_are_those_with_two_pads_grounds_left_out() -> None:
    cut = _cut(*_BLOCK)
    assert _pad_nets(cut.text, "R1") == ["A", "B"]
    assert _pad_nets(cut.text, "R2") == ["B", "GND"]
    assert cut.nets == ("B",)
    assert _cut(_r("R1", 10, 10, "A", "GND"), _r("R2", 16, 10, "A", "GND")).nets == ("A",)


def test_a_net_with_one_pad_in_the_block_is_not_routed_there() -> None:
    cut = _cut(_r("R1", 10, 10, "A", "LEAVES"), _r("R2", 16, 10, "A", "OTHER"), _r("R3", 40, 30, "LEAVES", "X"))
    assert cut.nets == ("A",)


def test_a_part_whose_courtyard_meets_the_area_is_an_obstacle_with_no_net_on_any_pad() -> None:
    cut = _cut(*_BLOCK, _r("R3", 10, 12.8, "B", "GND"))
    assert cut.obstacles == ("R3",)
    assert _pad_nets(cut.text, "R3") == ["", ""]


def test_a_part_out_of_reach_of_the_area_is_left_out() -> None:
    cut = _cut(*_BLOCK, _r("R3", 40, 30, "B", "GND"))
    assert cut.obstacles == ()
    assert [fp.reference for fp in read_board(cut.text).footprints] == ["R1", "R2"]


def test_copper_in_reach_is_carried_a_ground_item_keeping_its_net_and_any_other_losing_it() -> None:
    signal = _with_id(track("B", (8, 7), (8, 13)), "t-in")
    away = _with_id(track("B", (30, 30), (40, 30)), "t-out")
    cut = _cut(*_BLOCK, signal, away, _via(12, 10, "GND", "v-gnd"), _via(13, 9, "B", "v-sig"))
    assert cut.copper == ("t-in", "v-gnd", "v-sig")
    geometry = read_board(cut.text)
    assert [track.net for track in geometry.tracks] == [""]
    assert sorted(via.net for via in geometry.vias) == ["", "GND"]


def test_a_track_crossing_the_area_without_a_corner_inside_it_is_carried() -> None:
    across = _with_id(track("C", (5, 10), (25, 10)), "t-across")
    assert _cut(*_BLOCK, across).copper == ("t-across",)


def test_ground_pours_and_keepouts_in_reach_are_carried_and_every_other_zone_left_out() -> None:
    zones = (
        _zone("GND", (0, 0, 50, 40), ident="pour-gnd"),
        _zone("VIN", (0, 0, 50, 40), ident="pour-vin"),
        _zone("", (9, 9, 11, 11), keepout=True, ident="rule"),
        _zone("GND", (30, 30, 40, 38), ident="far-gnd"),
    )
    cut = _cut(*_BLOCK, *zones)
    assert cut.zones == 2
    kept = [item for item in spans(cut.text).items if item.head == "zone"]
    assert [next(c.items[1].text for c in z.items if c.head == "uuid") for z in kept] == ["pour-gnd", "rule"]


def test_groups_are_left_out() -> None:
    group = '\t(group "block:mcu" (uuid "g1") (members "x"))'
    assert "(group" not in _cut(*_BLOCK, group).text


def test_a_member_the_board_lacks_is_refused_by_name() -> None:
    with pytest.raises(CutOutError, match="no part R9"):
        _cut(*_BLOCK, members=("R1", "R9"))


def _slotted(ref: str, x: float, y: float, *drawn: str, angle: float = 0) -> str:
    """A part with one pad and a 4 x 2 mm courtyard that draws ``drawn`` on Edge.Cuts."""
    shapes = " ".join(f'({shape} (layer "Edge.Cuts"))' for shape in drawn)
    return (
        f'\t(footprint "Lib:X" (layer "F.Cu") (at {x} {y} {angle}) (property "Reference" "{ref}" (at 0 0)'
        f' (layer "F.Fab")) (fp_rect (start -2 -1) (end 2 1) (layer "F.CrtYd")) {shapes} {pad("1", -1.5, 0, "A")})'
    )


def _drawn_on_edge_cuts(text: str) -> list[str]:
    """What the cut-out draws on Edge.Cuts, by who draws it."""
    items = spans(text).items
    own = [i.head for i in items if i.is_list and '(layer "Edge.Cuts")' in text[i.start : i.end]]
    return [head for head in own if head != "gr_poly"]


_SLOT = "fp_rect (start -0.3 -0.7) (end 0.3 0.7)"
#: The same slot out of four lines, and a hole out of two arcs.
_LINES = (
    "fp_line (start -0.3 -0.7) (end 0.3 -0.7)",
    "fp_line (start 0.3 0.7) (end 0.3 -0.7)",
    "fp_line (start 0.3 0.7) (end -0.3 0.7)",
    "fp_line (start -0.3 -0.7) (end -0.3 0.7)",
)
_ARCS = ("fp_arc (start -0.5 0) (mid 0 -0.5) (end 0.5 0)", "fp_arc (start 0.5 0) (mid 0 0.5) (end -0.5 0)")


@pytest.mark.parametrize("ref", ["R1", "J1"], ids=["part of the block", "part beside it"])
@pytest.mark.parametrize(
    ("drawn", "angle", "half"),
    [((_SLOT,), 0, (0.3, 0.7)), ((_SLOT,), 90, (0.7, 0.3)), (_LINES, 0, (0.3, 0.7)), (_ARCS, 0, (0.5, 0.5))],
    ids=["rectangle", "turned", "lines", "arcs"],
)
def test_a_slot_a_part_draws_is_a_hole_of_the_cut_out(
    ref: str, drawn: tuple[str, ...], angle: float, half: tuple[float, float]
) -> None:
    cut = _cut(_slotted(ref, 10, 10, *drawn, angle=angle), _BLOCK[1], members=("R2", "R1") if ref == "R1" else ("R2",))
    (hole,) = read_board(cut.text).cutouts
    box = hole.box
    assert (box.x0, box.y0, box.x1, box.y1) == pytest.approx(
        (10 - half[0], 10 - half[1], 10 + half[0], 10 + half[1]), abs=0.05
    )
    # the part keeps everything else, and its drawing is not there twice
    assert _drawn_on_edge_cuts(cut.text) == []
    assert _pad_nets(cut.text, ref) == (["A"] if ref == "R1" else [""])


def test_a_slot_outside_the_area_goes_with_its_drawing_though_its_part_is_kept() -> None:
    cut = _cut(*_BLOCK, _slotted("J1", 10, 12.8, "fp_circle (center 0 1) (end 0.3 1)"))
    assert (cut.obstacles, read_board(cut.text).cutouts, _drawn_on_edge_cuts(cut.text)) == (("J1",), (), [])


def test_a_part_that_draws_the_boards_outline_bars_no_block() -> None:
    frame = _slotted("MP1", 25, 20, "fp_rect (start -25 -20) (end 25 20)", _SLOT)
    text = board(*_BLOCK, frame).replace('(gr_rect (start 0 0) (end 50 40) (layer "Edge.Cuts"))', "")
    area = (Box(7, 8, 30, 30).polygon(),)
    geometry = read_board(cut_out(text, members=("R1", "R2"), area=area, grounds=()).text)
    assert geometry.outline is not None
    assert geometry.outline.box == area[0].box
    assert [hole.box for hole in geometry.cutouts] == [Box(24.7, 19.3, 25.3, 20.7)]


@pytest.mark.parametrize(
    "drawn",
    [("fp_line (start 0 0) (end 1 0)",), _LINES[:3], (_SLOT, "fp_line (start 1 0) (end 2 0)"), ("fp_curve (pts)",)],
    ids=["line", "three sides", "slot and line", "unreadable"],
)
def test_a_drawing_that_closes_no_hole_is_refused_by_part_and_way_out(drawn: tuple[str, ...]) -> None:
    with pytest.raises(CutOutError, match=r"H1 draws a line on Edge\.Cuts that closes no hole.*close it"):
        _cut(*_BLOCK, _slotted("H1", 10, 12.8, *drawn))


def test_a_slot_the_areas_edge_runs_through_is_refused_by_part_and_way_out() -> None:
    crossing = _slotted("J1", 10, 12.8, "fp_rect (start -0.5 -1.5) (end 0.5 0.5)")
    with pytest.raises(CutOutError, match=r"J1 draws a hole on Edge\.Cuts that the edge of the area.*margin"):
        _cut(*_BLOCK, crossing)


@pytest.mark.parametrize("top", [-0.8, -1.8], ids=["outside", "inside"])
def test_a_slot_that_only_touches_the_areas_edge_is_not_refused(top: float) -> None:
    """The slot is 1 mm high and lies along the edge at y 12, above it or below."""
    cut = _cut(*_BLOCK, _slotted("J1", 10, 12.8, f"fp_rect (start -0.5 {top}) (end 0.5 {top + 1})"))
    assert (cut.obstacles, _drawn_on_edge_cuts(cut.text)) == (("J1",), [])


def test_a_cut_out_of_the_board_the_areas_edge_runs_through_is_not_held_against_a_part_with_a_slot() -> None:
    of_the_board = '\t(gr_rect (start 14 11) (end 15 13) (layer "Edge.Cuts"))'
    cut = _cut(*_BLOCK, of_the_board, _slotted("J1", 10, 12.8, "fp_rect (start -0.5 -1.8) (end 0.5 -1.2)"))
    assert (cut.obstacles, _drawn_on_edge_cuts(cut.text)) == (("J1",), [])


@pytest.mark.parametrize("wide", [0.25, 1.0, 4.0])
def test_the_area_steps_round_a_slot_that_reaches_out_of_it(wide: float) -> None:
    """So the block is not barred: the slot lies outside the cut-out, whose outline keeps the router off it."""
    slot = _slotted("J1", 23.03, 20.01, f"fp_rect (start -0.4 {-wide / 2}) (end 3 {wide / 2})")
    text = board(_r("R1", 20, 20, "A", "A"), slot)
    area = block_area(read_board(text), ["R1"], margin=2.0)
    cut = cut_out(text, members=["R1"], area=area, grounds=())
    geometry = read_board(cut.text)
    assert (cut.obstacles, geometry.cutouts, _drawn_on_edge_cuts(cut.text)) == (("J1",), (), [])
    assert geometry.outline is not None
    assert not geometry.outline.contains(Point(23.03, 20.01))


def test_the_cut_out_keeps_the_full_boards_coordinates() -> None:
    cut = _cut(*_BLOCK)
    r1 = next(fp for fp in read_board(cut.text).footprints if fp.reference == "R1")
    assert r1.position == Point(10, 10)


def _hole_boxes(hole: str, *, margin: float) -> tuple[Box, ...]:
    """The cut-outs of the board R1 (at 20 20) is routed on, when the full board has ``hole``."""
    text = board(_r("R1", 20, 20, "A", "B"), hole)
    area = block_area(read_board(text), ["R1"], margin=margin)
    geometry = read_board(cut_out(text, members=["R1"], area=area, grounds=()).text)
    assert geometry.outline is not None
    assert geometry.outline.contains(Point(20, 20.9))
    return tuple(cutout.box for cutout in geometry.cutouts)


@pytest.mark.parametrize(
    ("hole", "margin", "box"),
    [
        ('(gr_rect (start 19.7 19.3) (end 20.3 20.7) (layer "Edge.Cuts"))', 0.7, Box(19.7, 19.3, 20.3, 20.7)),
        ('(gr_circle (center 24 20) (end 25 20) (layer "Edge.Cuts"))', 3.5, Box(23, 19, 25, 21)),
    ],
    ids=["slot under the part", "round hole beside it"],
)
def test_a_hole_of_the_board_inside_the_area_is_a_hole_of_the_cut_out(hole: str, margin: float, box: Box) -> None:
    found = _hole_boxes(hole, margin=margin)
    corners = [side for cutout in found for side in (cutout.x0, cutout.y0, cutout.x1, cutout.y1)]
    # a circle is read as a polygon with corners on it, which may stay 0.05 mm short of its box
    assert corners == pytest.approx([box.x0, box.y0, box.x1, box.y1], abs=0.05)


@pytest.mark.parametrize(
    ("hole", "margin"),
    [
        ('(gr_rect (start 40 30) (end 42 32) (layer "Edge.Cuts"))', 0.7),
        ('(gr_rect (start 23 19) (end 26 21) (layer "Edge.Cuts"))', 3.0),
    ],
    ids=["outside the area", "open to the area's rim"],
)
def test_a_hole_not_inside_the_area_is_not_written(hole: str, margin: float) -> None:
    assert _hole_boxes(hole, margin=margin) == ()


#: Copper just below the area, whose lower edge is y 12: a straight track and an arc whose top is as far down.
_STRAIGHT = '\t(segment (start 5 {y}) (end 25 {y}) (width 1.0) (layer "F.Cu") (net "X") (uuid "wide"))'
_ARC = '\t(arc (start 11.1 {end}) (mid 13 {y}) (end 14.9 {end}) (width 1.0) (layer "F.Cu") (net "X") (uuid "wide"))'


@pytest.mark.parametrize("track_text", [_STRAIGHT, _ARC], ids=["track", "arc"])
@pytest.mark.parametrize(("outside", "carried"), [(0.05, ("wide",)), (0.48, ("wide",)), (0.55, ())])
def test_a_track_reaches_the_area_by_its_copper_not_only_its_centre_line(
    track_text: str, outside: float, carried: tuple[str, ...]
) -> None:
    y = 12 + outside
    assert _cut(*_BLOCK, track_text.format(y=y, end=y + 1.9)).copper == carried
