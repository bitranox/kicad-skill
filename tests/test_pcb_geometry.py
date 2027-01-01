"""The board geometry reader on hand-written boards: footprints, pads, courtyards, texts, outline, zones and vias.

Expected board positions are worked out here from the file's rule (a child's position is relative
to the footprint and turns with it, its angle is absolute), independently of the reader's code.
The KiCad oracle tests (``test_pcb_geometry_kicad_oracle.py``) check the same rule against KiCad.
"""

from __future__ import annotations

import math
from itertools import pairwise

import pytest

from kicad_skill.domain.pcb.geometry import BoardGeometryError, CourtyardSource, Side, read_board
from kicad_skill.domain.pcb.pads import PAD_SAGITTA
from kicad_skill.domain.pcb.polygon import MAX_SAGITTA, Box, Point
from kicad_skill.domain.schematic.lint import text_width

HEADER = '(kicad_pcb\n\t(version 20260206)\n\t(generator "kicad_skill_tests")\n'


def _board(*items: str) -> str:
    return HEADER + "\n".join(items) + "\n)\n"


def _part(angle: float = 0.0, *, at: str = "10 20", side: str = "F", extra: str = "", courtyard: bool = True) -> str:
    rot = f" {angle:g}" if angle else ""
    crtyd = f'\t\t(fp_rect (start -2 -1) (end 2 1) (layer "{side}.CrtYd"))\n' if courtyard else ""
    return (
        f'\t(footprint "Lib:R_Test"\n\t\t(layer "{side}.Cu")\n\t\t(uuid "u-r1")\n\t\t(at {at}{rot})\n'
        f'\t\t(property "Reference" "R1" (at 0 -2{rot}) (layer "{side}.SilkS")'
        " (effects (font (size 1.2 1) (thickness 0.15))))\n"
        f'\t\t(property "Value" "10k" (at 0 2{rot}) (layer "{side}.Fab"))\n'
        "\t\t(attr smd)\n"
        f'\t\t(fp_line (start -3 0) (end 3 0) (layer "{side}.SilkS"))\n'
        f"{crtyd}"
        f'\t\t(pad "1" smd rect (at -1 0{rot}) (size 1 1.5) (layers "{side}.Cu") (net "A")'
        ' (pinfunction "IN") (pintype "input"))\n'
        f'\t\t(pad "2" smd rect (at 1 0{rot}) (size 1 1.5) (layers "{side}.Cu") (net "B"))\n'
        f"{extra}\t)"
    )


def _flattened_circle_area(area: float, radius: float) -> bool:
    """A circle flattened within the sagitta lies between the circle and one 0.05 mm smaller."""
    return math.pi * (radius - MAX_SAGITTA) ** 2 <= area <= math.pi * radius**2


def _close(a: Point, b: tuple[float, float]) -> bool:
    return math.isclose(a.x, b[0], abs_tol=1e-6) and math.isclose(a.y, b[1], abs_tol=1e-6)


def _expected(local: tuple[float, float], angle: float, origin: tuple[float, float] = (10, 20)) -> tuple[float, float]:
    """KiCad's rule for a footprint child, written out: turn counter-clockwise on screen (y down), then shift."""
    rad = math.radians(angle)
    x, y = local
    return (origin[0] + x * math.cos(rad) + y * math.sin(rad), origin[1] - x * math.sin(rad) + y * math.cos(rad))


@pytest.mark.parametrize("angle", [0.0, 30.0, 90.0, 180.0, -90.0])
def test_pads_sit_at_the_footprint_origin_plus_their_turned_offset(angle: float) -> None:
    board = read_board(_board(_part(angle)))
    (fp,) = board.footprints
    assert (fp.reference, fp.position, fp.angle, fp.side) == ("R1", Point(10, 20), angle, Side.FRONT)
    one, two = fp.pads
    assert _close(one.centre, _expected((-1, 0), angle))
    assert _close(two.centre, _expected((1, 0), angle))
    assert one.angle == two.angle == angle % 360


def test_a_pads_angle_is_read_as_written_not_added_to_the_footprints() -> None:
    # The file holds absolute pad angles: a pad written at 30 in a footprint at 90 is at 30 on the board.
    text = _board(_part(90.0).replace("(at -1 0 90) (size 1 1.5)", "(at -1 0 30) (size 1 1.5)"))
    assert read_board(text).footprints[0].pads[0].angle == 30.0


@pytest.mark.parametrize("angle", [0.0, 30.0, 90.0, 180.0])
def test_a_drawn_courtyard_turns_with_the_footprint(angle: float) -> None:
    (fp,) = read_board(_board(_part(angle))).footprints
    assert fp.courtyard_source is CourtyardSource.DRAWN
    corners = [_expected(c, angle) for c in ((-2, -1), (2, -1), (2, 1), (-2, 1))]
    (courtyard,) = fp.courtyards
    assert len(courtyard.points) == 4
    assert all(any(_close(p, c) for p in courtyard.points) for c in corners)
    assert math.isclose(courtyard.area, 8.0, rel_tol=1e-5)  # corners rounded to 1 nm


def test_a_footprint_on_the_bottom_side_uses_the_same_rule() -> None:
    # As KiCad writes a part flipped left-right about its origin: mirrored children, angle 180, B layers.
    text = _board(_part(180.0, side="B"))
    (fp,) = read_board(text).footprints
    assert fp.side is Side.BACK
    assert _close(fp.pads[1].centre, (9.0, 20.0))
    assert fp.courtyard_source is CourtyardSource.DRAWN
    assert fp.pads[0].layers == ("B.Cu",)


def test_without_a_courtyard_the_box_of_drawings_and_pad_copper_is_used() -> None:
    (fp,) = read_board(_board(_part(90.0, courtyard=False))).footprints
    assert fp.courtyard_source is CourtyardSource.FALLBACK
    # In the footprint's frame the silk line spans x -3..3 at y 0 and the 1 x 1.5 pads at x -1 and 1 reach
    # y -0.75..0.75 (a pad written at 90 in a part at 90 is unturned in the part): that box, turned upright.
    (courtyard,) = fp.courtyards
    assert courtyard.box == Box(9.25, 17, 10.75, 23)


def test_a_fallback_courtyard_holds_a_turned_pads_whole_copper() -> None:
    # Only pads, one of them 0.6 x 3 and turned 45 degrees in the part: the box reaches its corners.
    lines = '\t\t(pad "3" smd rect (at 0 0 45) (size 0.6 3) (layers "F.Cu") (net "C"))\n'
    text = _board(_part(courtyard=False, extra=lines).replace('(fp_line (start -3 0) (end 3 0) (layer "F.SilkS"))', ""))
    (fp,) = read_board(text).footprints
    reach = (0.3 + 1.5) / math.sqrt(2)
    assert fp.courtyard_box.x1 == pytest.approx(10 + max(1.5, reach), abs=1e-6)
    assert fp.courtyard_box.y0 == pytest.approx(20 - reach, abs=1e-6)


def test_a_turned_fallback_courtyard_boxes_an_off_centre_pad_where_it_is() -> None:
    # One 1 x 1 pad at (2, 0) in a part at 90: on the board it sits at (10, 18), and so does the box.
    text = _board(
        '\t(footprint "Lib:One" (layer "F.Cu") (at 10 20 90) (property "Reference" "R1" (at 0 -2 90))'
        ' (pad "1" smd rect (at 2 0 90) (size 1 1) (layers "F.Cu") (net "A")))'
    )
    (fp,) = read_board(text).footprints
    assert [p.number for p in fp.pads] == ["1"]
    assert fp.courtyard_box == Box(9.5, 17.5, 10.5, 18.5)


def test_a_courtyard_of_separate_lines_is_chained_into_its_polygon() -> None:
    lines = "".join(
        f'\t\t(fp_line (start {a}) (end {b}) (layer "F.CrtYd"))\n'
        for a, b in (("-2 -1", "2 -1"), ("2 1", "2 -1"), ("2 1", "-2 1"), ("-2 -1", "-2 1"))
    )
    (fp,) = read_board(_board(_part(courtyard=False, extra=lines))).footprints
    assert fp.courtyard_source is CourtyardSource.DRAWN
    assert [c.box for c in fp.courtyards] == [Box(8, 19, 12, 21)]


def test_a_courtyard_of_two_closed_pieces_keeps_each_piece() -> None:
    # A pot's body and its shaft: two closed outlines, never the hull that would fill the notch between them.
    second = '\t\t(fp_rect (start 3 -1) (end 5 0) (layer "F.CrtYd"))\n'
    (fp,) = read_board(_board(_part(extra=second))).footprints
    assert fp.courtyard_source is CourtyardSource.DRAWN
    assert sorted((c.box for c in fp.courtyards), key=lambda b: b.x0) == [Box(8, 19, 12, 21), Box(13, 19, 15, 20)]
    assert fp.courtyard_box == Box(8, 19, 15, 21)


def test_an_open_courtyard_drawing_becomes_the_hull_of_its_pieces() -> None:
    stray = '\t\t(fp_line (start 3 -1) (end 5 0) (layer "F.CrtYd"))\n'
    (fp,) = read_board(_board(_part(extra=stray))).footprints
    assert fp.courtyard_source is CourtyardSource.HULL
    (hull,) = fp.courtyards
    assert hull.box == Box(8, 19, 15, 21)


def test_a_round_courtyard_is_flattened() -> None:
    circle = '\t\t(fp_circle (center 0 0) (end 2.5 0) (layer "F.CrtYd"))\n'
    (fp,) = read_board(_board(_part(courtyard=False, extra=circle))).footprints
    assert fp.courtyard_source is CourtyardSource.DRAWN
    assert _flattened_circle_area(fp.courtyards[0].area, 2.5)


def test_footprint_details() -> None:
    extra = '\t\t(sheetname "/power/")\n\t\t(sheetfile "power.kicad_sch")\n\t\t(path "/a/b")\n\t\t(locked yes)\n'
    text = _board(_part(extra=extra).replace("(attr smd)", "(attr through_hole board_only dnp)"))
    (fp,) = read_board(text).footprints
    assert (fp.value, fp.fp_id, fp.uuid) == ("10k", "Lib:R_Test", "u-r1")
    assert (fp.sheetname, fp.sheetfile, fp.path, fp.locked) == ("/power/", "power.kicad_sch", "/a/b", True)
    assert (fp.smd, fp.through_hole, fp.dnp, fp.board_only) == (False, True, True, True)


def test_an_unlocked_smd_footprint() -> None:
    (fp,) = read_board(_board(_part())).footprints
    assert (fp.smd, fp.through_hole, fp.dnp, fp.board_only, fp.locked) == (True, False, False, False, False)
    assert (fp.sheetname, fp.path) == ("", "")


def test_pad_details_and_its_turned_outline() -> None:
    (fp,) = read_board(_board(_part(90.0))).footprints
    pad = fp.pads[0]
    assert (pad.number, pad.kind, pad.shape, pad.size, pad.drill) == ("1", "smd", "rect", (1.0, 1.5), None)
    assert (pad.net, pad.pinfunction, pad.pintype) == ("A", "IN", "input")
    assert fp.pads[1].pinfunction == fp.pads[1].pintype == ""
    # 1 wide and 1.5 high in its own frame, a quarter turn makes it 1.5 wide on the board.
    box = pad.outline.box
    assert math.isclose(box.width, 1.5) and math.isclose(box.height, 1.0)
    assert _close(box.centre, (10.0, 21.0))


@pytest.mark.parametrize(
    ("pad", "width", "height"),
    [
        ('(pad "1" thru_hole circle (at 0 0) (size 2 2) (drill 1) (layers "*.Cu"))', 2.0, 2.0),
        ('(pad "1" thru_hole oval (at 0 0 90) (size 2 1) (drill oval 1.2 0.6) (layers "*.Cu"))', 1.0, 2.0),
        (
            '(pad "1" smd custom (at 0 0) (size 1 1) (layers "F.Cu")'
            " (primitives (gr_poly (pts (xy -1 -0.5) (xy 3 -0.5) (xy 3 0.5)) (width 0) (fill yes))))",
            4.0,
            1.0,
        ),
    ],
)
def test_pad_outlines_by_shape(pad: str, width: float, height: float) -> None:
    text = _board(f'\t(footprint "X" (layer "F.Cu") (at 5 5) (property "Reference" "U1") {pad})')
    outline = read_board(text).footprints[0].pads[0].outline
    assert math.isclose(outline.box.width, width, rel_tol=1e-3)
    assert math.isclose(outline.box.height, height, rel_tol=1e-3)


@pytest.mark.parametrize(
    ("pad", "radius"),
    [
        ('(pad "1" smd roundrect (at 0 0 30) (size 2 1) (layers "F.Cu") (roundrect_rratio 0.2))', 0.2),
        ('(pad "1" smd roundrect (at 0 0 30) (size 2 1) (layers "F.Cu"))', 0.25),  # KiCad's default ratio
        ('(pad "1" thru_hole oval (at 0 0 30) (size 2 1) (drill 0.6) (layers "*.Cu"))', 0.5),  # a stadium
        ('(pad "1" smd rect (at 0 0 30) (size 2 1) (layers "F.Cu"))', 0.0),
    ],
)
def test_rounded_pads_have_rounded_copper(pad: str, radius: float) -> None:
    # The corner radius is the ratio times the shorter side; turned 30 degrees, the area and the reach
    # from the centre tell the rounding apart from the plain rectangle.
    text = _board(f'\t(footprint "X" (layer "F.Cu") (at 5 5) (property "Reference" "U1") {pad})')
    outline = read_board(text).footprints[0].pads[0].outline
    rounded = 2 * 1 - (4 - math.pi) * radius**2
    assert rounded - 2 * math.pi * radius * MAX_SAGITTA <= outline.area <= rounded + 1e-5  # corners rounded to 1 nm
    reach = max(math.dist((p.x, p.y), (5, 5)) for p in outline.points)
    corner_centre = math.hypot(1 - radius, 0.5 - radius)
    assert corner_centre + radius - PAD_SAGITTA <= reach <= corner_centre + radius + 1e-6


def test_a_circular_pad_is_a_16_gon_and_an_oval_drill_is_read() -> None:
    pads = (
        '(pad "1" thru_hole circle (at 0 0) (size 2 2) (drill 1) (layers "*.Cu"))'
        ' (pad "2" thru_hole oval (at 3 0) (size 2 1) (drill oval 1.2 0.6) (layers "*.Cu"))'
    )
    one, two = read_board(_board(f'\t(footprint "X" (layer "F.Cu") (at 5 5) {pads})')).footprints[0].pads
    assert len(one.outline.points) == 16 and one.drill == (1.0, 1.0)
    assert two.drill == (1.2, 0.6)


def test_a_drill_offset_moves_the_copper_off_the_hole() -> None:
    pad = '(pad "1" thru_hole rect (at 0 0 90) (size 2 2) (drill 1 (offset 1 0)) (layers "*.Cu"))'
    (read,) = read_board(_board(f'\t(footprint "X" (layer "F.Cu") (at 5 5 90) {pad})')).footprints[0].pads
    assert _close(read.centre, (5, 5))
    assert _close(read.outline.box.centre, (5, 4))  # the offset (1, 0) turned by the pad's 90 degrees


def test_the_reference_text_is_turned_and_boxed() -> None:
    (fp,) = read_board(_board(_part(90.0))).footprints
    ref = fp.reference_text
    assert ref is not None
    assert (ref.text, ref.layer, ref.angle, ref.size, ref.hidden) == ("R1", "F.SilkS", 90.0, (1.2, 1.0), False)
    assert _close(ref.position, _expected((0, -2), 90.0))
    # KiCad's ink, as its SVG export draws it (the oracle test): the advance less R's left bearing of 5
    # and 1's right bearing of 4 grid units (1/21 of the font width), glyphs the font height tall
    # whose middle sits 0.04 heights plus 0.0347 pens above the anchor, half the 0.15 pen all round.
    along = text_width("R1") / 1.27 - 9 / 21 + 0.15
    across = 1.2 + 0.15
    box = ref.outline.box  # upright text turned a quarter: its length lies along y
    assert math.isclose(box.height, along, abs_tol=1e-5) and math.isclose(box.width, across, abs_tol=1e-5)
    shift = (0.5 / 21, -(0.04 * 1.2 + 0.0347 * 0.15))  # the ink's middle from the anchor, upright
    assert _close(box.centre, _expected(shift, 90.0, (ref.position.x, ref.position.y)))


LEFT_START = 0.0335 * 1.2 + 0.438 * 0.15  # where a left-justified advance starts past the anchor (1.2 high, 0.15 pen)


@pytest.mark.parametrize(
    ("justify", "edge", "offset"),
    [
        ("(justify left)", "x0", LEFT_START + 5 / 21 - 0.075),
        ("(justify right)", "x1", -(LEFT_START + 4 / 21 - 0.075)),
        ("(justify left mirror)", "x1", -(LEFT_START + 5 / 21 - 0.075)),
        ("(justify right mirror)", "x0", LEFT_START + 4 / 21 - 0.075),
    ],
)
def test_a_justified_text_starts_or_ends_near_its_anchor(justify: str, edge: str, offset: float) -> None:
    text = _board(_part().replace("(thickness 0.15)))", f"(thickness 0.15)) {justify})", 1))
    ref = read_board(text).footprints[0].reference_text
    assert ref is not None
    box = ref.outline.box
    assert math.isclose(getattr(box, edge), ref.position.x + offset, abs_tol=1e-5)
    assert math.isclose(box.width, text_width("R1") / 1.27 - 9 / 21 + 0.15, abs_tol=1e-5)


def test_a_hidden_reference_text() -> None:
    text = _board(_part().replace('(layer "F.SilkS") (effects', '(layer "F.SilkS") (hide yes) (effects'))
    ref = read_board(text).footprints[0].reference_text
    assert ref is not None and ref.hidden


def test_kicad_9_names_nets_by_number() -> None:
    text = _board(
        '\t(net 0 "")\n\t(net 1 "A")\n\t(net 2 "/sub/B{slash}C")',
        _part().replace('(net "A")', '(net 1 "A")').replace('(net "B")', '(net 2 "/sub/B{slash}C")'),
        '\t(via (at 30 30) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1))',
        '\t(zone (net 2) (net_name "/sub/B{slash}C") (layer "F.Cu") (polygon (pts (xy 0 0) (xy 1 0) (xy 1 1))))',
    )
    board = read_board(text)
    assert [p.net for p in board.footprints[0].pads] == ["A", "/sub/B/C"]
    assert board.vias[0].net == "A"
    assert board.zones[0].net == "/sub/B/C"


def test_kicad_10_names_nets_on_each_item() -> None:
    text = _board(
        _part(),
        '\t(via (at 30 30) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "GND"))',
        '\t(zone (net "GND") (layers "F.Cu" "B.Cu") (polygon (pts (xy 0 0) (xy 4 0) (xy 4 4) (xy 0 4))))',
    )
    board = read_board(text)
    via, zone = board.vias[0], board.zones[0]
    assert (via.position, via.size, via.drill, via.net) == (Point(30, 30), 0.6, 0.3, "GND")
    assert via.layers == ("F.Cu", "B.Cu")
    assert (zone.net, zone.layers, zone.keepout, zone.owner) == ("GND", ("F.Cu", "B.Cu"), (), "")
    assert zone.polygons[0].area == 16.0 and not zone.is_keepout


def test_a_zone_knows_its_priority_and_one_that_names_none_has_the_lowest() -> None:
    area = "(polygon (pts (xy 0 0) (xy 9 0) (xy 9 9)))"
    named, bare = f'(net "VOUT") (layer "F.Cu") (priority 3) {area}', f'(net "GND") (layer "F.Cu") {area}'
    board = read_board(f"(kicad_pcb (zone {named}) (zone {bare}))")
    assert [(zone.net, zone.priority) for zone in board.zones] == [("VOUT", 3), ("GND", 0)]


def test_keep_out_zones_on_the_board_and_in_a_footprint() -> None:
    keepout = (
        '(zone (layer "F.Cu") (keepout (tracks not_allowed) (vias not_allowed) (pads allowed)'
        " (copperpour not_allowed) (footprints allowed)) (polygon (pts (xy 1 1) (xy 2 1) (xy 2 2))))"
    )
    board = read_board(_board(_part(extra=f"\t\t{keepout}\n"), f"\t{keepout}"))
    (board_zone,) = board.zones
    (part_zone,) = board.footprints[0].zones
    assert board_zone.keepout == ("tracks", "vias", "copperpour") and board_zone.is_keepout
    assert (board_zone.owner, part_zone.owner) == ("", "R1")
    assert part_zone.polygons[0].points[0] == Point(1, 1)  # footprint zones hold board coordinates


RECT_OUTLINE = '\t(gr_rect (start 0 0) (end 60 50) (layer "Edge.Cuts"))'


def test_a_rectangular_outline_and_a_round_cut_out() -> None:
    hole = '\t(gr_circle (center 30 25) (end 33 25) (layer "Edge.Cuts"))'
    silk = '\t(gr_line (start 0 0) (end 9 9) (layer "F.SilkS"))'
    board = read_board(_board(RECT_OUTLINE, hole, silk))
    assert board.outline is not None and board.outline.area == 3000.0
    (cut,) = board.cutouts
    assert _flattened_circle_area(cut.area, 3.0)
    assert board.open_outline == ()


def test_an_outline_of_lines_and_arcs_is_chained() -> None:
    # A 20 x 10 board with rounded corners of radius 2, its pieces in no particular order or direction.
    edges = [
        "(gr_line (start 2 0) (end 18 0)",
        "(gr_line (start 20 8) (end 20 2)",
        "(gr_line (start 18 10) (end 2 10)",
        "(gr_line (start 0 2) (end 0 8)",
        "(gr_arc (start 18 0) (mid 19.414214 0.585786) (end 20 2)",
        "(gr_arc (start 20 8) (mid 19.414214 9.414214) (end 18 10)",
        "(gr_arc (start 0 8) (mid 0.585786 9.414214) (end 2 10)",
        "(gr_arc (start 2 0) (mid 0.585786 0.585786) (end 0 2)",
    ]
    board = read_board(_board(*(f'\t{e} (layer "Edge.Cuts"))' for e in edges)))
    assert board.outline is not None
    assert math.isclose(board.outline.area, 200 - (4 - math.pi) * 4, rel_tol=2e-3)  # chords cut the arcs
    assert board.cutouts == () and board.open_outline == ()


def test_an_open_outline_is_reported_not_closed() -> None:
    board = read_board(_board('\t(gr_line (start 0 0) (end 10 0) (layer "Edge.Cuts"))'))
    assert board.outline is None
    assert board.open_outline == ((Point(0, 0), Point(10, 0)),)


def test_an_open_outline_listed_from_its_middle_is_one_polyline() -> None:
    lines = [(1, 2), (0, 1), (2, 3)]  # the middle piece first: the chain must grow at both ends
    board = read_board(_board(*(f'\t(gr_line (start {a} 0) (end {b} 0) (layer "Edge.Cuts"))' for a, b in lines)))
    assert len(board.open_outline) == 1
    assert sorted(p.x for p in board.open_outline[0]) == [0, 1, 2, 3]


def test_a_footprint_drawing_on_edge_cuts_joins_the_outline() -> None:
    slot = '\t\t(fp_circle (center 0 5) (end 1 5) (layer "Edge.Cuts"))\n'
    board = read_board(_board(RECT_OUTLINE, _part(90.0, extra=slot)))
    assert len(board.cutouts) == 1
    assert _close(board.cutouts[0].box.centre, _expected((0, 5), 90.0))


def test_tracks_and_arc_tracks_are_read() -> None:
    board = read_board(
        _board(
            _part(),
            '\t(segment (start 0 0) (end 1 1) (width 0.2) (layer "F.Cu") (net "A") (uuid "s1"))',
            '\t(arc (start 5 0) (mid 5.707107 0.292893) (end 6 1) (width 0.5) (layer "B.Cu") (net "B") (uuid "a1"))',
        )
    )
    line, arc = board.tracks
    assert (line.net, line.layer, line.start, line.end, line.width) == ("A", "F.Cu", Point(0, 0), Point(1, 1), 0.2)
    assert (line.mid, line.points, line.is_arc) == (None, (Point(0, 0), Point(1, 1)), False)
    assert (arc.net, arc.layer, arc.width, arc.is_arc) == ("B", "B.Cu", 0.5, True)
    assert (arc.start, arc.mid, arc.end) == (Point(5, 0), Point(5.707107, 0.292893), Point(6, 1))
    assert arc.points[0] == arc.start and arc.points[-1] == arc.end and len(arc.points) > 3
    # A quarter circle about (5, 1) of radius 1: every flattened corner lies on that circle.
    assert all(math.isclose(math.dist((p.x, p.y), (5, 1)), 1.0, abs_tol=1e-5) for p in arc.points)


def test_a_kicad_9_track_names_its_net_by_number() -> None:
    text = _board('\t(net 0 "")\n\t(net 4 "VIN")', '\t(segment (start 0 0) (end 2 0) (width 1) (layer "F.Cu") (net 4))')
    assert read_board(text).tracks[0].net == "VIN"


def test_footprints_are_found_by_reference() -> None:
    board = read_board(_board(_part()))
    assert board.footprint("R1").value == "10k"
    with pytest.raises(KeyError, match="R9"):
        board.footprint("R9")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("(kicad_sch (version 1))", "not a KiCad board"),
        ("(kicad_pcb (footprint", "does not parse"),
        (_board(_part().replace("(at 10 20)", "(at 10 x)")), "not a number"),
        (_board('\t(footprint "X" (layer "F.Cu") (property "Reference" "U7"))'), r"U7 has no \(at x y\) position"),
    ],
)
def test_what_is_not_a_readable_board_is_refused(text: str, message: str) -> None:
    with pytest.raises(BoardGeometryError, match=message):
        read_board(text)


# KiCad 10.0.8 joins line ends by their distance (not per axis): a courtyard's up to 0.020 mm
# (0.022 is malformed_courtyard), the board outline's up to 0.010 mm (0.012 is invalid_outline).
# Measured with kicad-cli DRC, one board per gap, straight and diagonal.


def _courtyard_lines(gap: tuple[float, float]) -> str:
    """A 4 x 2 courtyard of four lines whose last line stops ``gap`` short of the first corner."""
    corners = [(-2, -1), (2, -1), (2, 1), (-2, 1), (-2 + gap[0], -1 + gap[1])]
    return "".join(
        f'\t\t(fp_line (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (layer "F.CrtYd"))\n' for a, b in pairwise(corners)
    )


def _outline_lines(gap: tuple[float, float]) -> list[str]:
    corners = [(0, 0), (50, 0), (50, 40), (0, 40), (gap[0], gap[1])]
    return [f'\t(gr_line (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (layer "Edge.Cuts"))' for a, b in pairwise(corners)]


@pytest.mark.parametrize("gap", [(0, 0.02), (0.0141, 0.0141)])
def test_a_courtyard_gap_kicad_closes_reads_as_drawn(gap: tuple[float, float]) -> None:
    (fp,) = read_board(_board(_part(courtyard=False, extra=_courtyard_lines(gap)))).footprints
    assert fp.courtyard_source is CourtyardSource.DRAWN
    (outline,) = fp.courtyards
    assert math.isclose(outline.area, 8, abs_tol=0.05)


@pytest.mark.parametrize("gap", [(0, 0.022), (0.0156, 0.0156)])
def test_a_courtyard_gap_kicad_calls_malformed_stays_open(gap: tuple[float, float]) -> None:
    (fp,) = read_board(_board(_part(courtyard=False, extra=_courtyard_lines(gap)))).footprints
    assert fp.courtyard_source is CourtyardSource.HULL


def test_an_outline_gap_kicad_closes_reads_as_closed() -> None:
    board = read_board(_board(*_outline_lines((0, 0.01))))
    assert board.outline is not None and board.open_outline == ()
    assert math.isclose(board.outline.area, 2000, abs_tol=0.5)


@pytest.mark.parametrize("gap", [(0, 0.012), (0.0085, 0.0085)])
def test_an_outline_gap_kicad_calls_invalid_stays_open(gap: tuple[float, float]) -> None:
    board = read_board(_board(*_outline_lines(gap)))
    assert board.outline is None
    assert len(board.open_outline) == 1


def test_a_line_end_joins_the_nearest_end_not_the_first_within_reach() -> None:
    # Two courtyards drawn as lines, 0.015 mm apart: the left box's top line ends at (0, -1), where
    # its own right side starts and, 0.015 mm away, the right box's top line starts too.
    left = [((-2, -1), (0, -1)), ((0.015, -1), (2, -1)), ((0, -1), (0, 1)), ((0, 1), (-2, 1)), ((-2, 1), (-2, -1))]
    right = [((2, -1), (2, 1)), ((2, 1), (0.015, 1)), ((0.015, 1), (0.015, -1))]
    lines = "".join(
        f'\t\t(fp_line (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (layer "F.CrtYd"))\n' for a, b in left + right
    )
    (fp,) = read_board(_board(_part(courtyard=False, extra=lines))).footprints
    assert fp.courtyard_source is CourtyardSource.DRAWN
    assert sorted(round(c.area, 3) for c in fp.courtyards) == [3.97, 4.0]


def test_a_zero_length_courtyard_line_is_ignored_as_kicad_does() -> None:
    # Four stock footprints (nRF24L01_Breakout among them) carry one; kicad-cli DRC accepts them.
    dot = '\t\t(fp_line (start 2 -1) (end 2 -1) (layer "F.CrtYd"))\n'
    (fp,) = read_board(_board(_part(extra=dot))).footprints
    assert fp.courtyard_source is CourtyardSource.DRAWN
    assert [c.box for c in fp.courtyards] == [Box(8, 19, 12, 21)]
    assert [name for name, _ in fp.courtyard_layers] == ["F.CrtYd"]


def test_a_zero_length_outline_line_leaves_the_outline_open_as_kicad_does() -> None:
    # kicad-cli DRC reports such a board outline as invalid_outline.
    board = read_board(_board(*_outline_lines((0, 0)), '\t(gr_line (start 50 0) (end 50 0) (layer "Edge.Cuts"))'))
    assert board.outline is not None
    assert board.open_outline == ((Point(50, 0),) * 2,)


def test_a_teardrop_is_told_from_a_pour() -> None:
    corners = "(polygon (pts (xy 0 0) (xy 4 0) (xy 4 4)))"
    drop = f'(zone (net "A") (layer "F.Cu") (attr (teardrop (type padvia))) {corners})'
    board = read_board(f'(kicad_pcb {drop} (zone (net "A") (layer "F.Cu") {corners}))')
    assert [zone.is_teardrop for zone in board.zones] == [True, False]
