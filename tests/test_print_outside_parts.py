"""No print lies under a part once it is fitted: what counts as under one, for every kind of print the tools place.

Boards are 50 x 40 mm. ``J1`` stands at (25, 20) with a courtyard of 12 x 8 mm unless a test says otherwise.
"""

from __future__ import annotations

import pytest
from role_fixtures import board, via
from text_fixtures import row, silk_all_but, silk_block, tht

from kicad_skill.domain.pcb.board_texts import TextPlan, place_texts
from kicad_skill.domain.pcb.geometry import Side, read_board
from kicad_skill.domain.pcb.polygon import Box
from kicad_skill.domain.pcb.silk import SilkLimits, place_references
from kicad_skill.domain.pcb.silk_room import read_room
from kicad_skill.domain.pcb.text_request import PartText, PinText, TableGroup, TextSide, TextsRequest, TextTable
from kicad_skill.domain.sexpr import spans

FRONT, BACK, BOTH, ANY = TextSide.FRONT, TextSide.BACK, TextSide.BOTH, TextSide.ANY
#: Silkscreen all round J1's courtyard, so on the front only the ground under it is free.
WALLS = tuple(silk_block(*b) for b in ((0, 0, 50, 15.9), (0, 24.1, 50, 40), (0, 15, 18.9, 25), (31.1, 15, 50, 25)))
#: A body on the fabrication layer that starts inside J1's courtyard and reaches 6 mm above it, to y 10.
BODY = '(fp_rect (start -5 -10) (end 5 3) (layer "F.Fab"))'
#: The same body as four lines with a gap at one corner.
OPEN_BODY = " ".join(
    f'(fp_line (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (layer "F.Fab"))'
    for a, b in (((-5, -9), (-5, 3)), ((-5, 3), (5, 3)), ((5, 3), (5, -10)), ((5, -10), (-5, -10)))
)
ABOVE = Box(20, 10, 30, 16)  # where that body reaches past the courtyard


def _plan(text: str, *pins: PinText, parts: tuple[PartText, ...] = (), table: TextTable | None = None) -> TextPlan:
    request = TextsRequest(pins=pins, parts=parts, table=table)
    return place_texts(read_board(text), spans(text), request, SilkLimits())


def _j1(*more: str, y: float = 20) -> str:
    return tht("J1", 25, y, [*row(2, 5), *more], (12, 8))


def _is_free(text: str, ink: Box, side: Side) -> bool:
    return read_room(read_board(text), spans(text), clearance=0.15, edge=0.3).free(ink, side)


# --- what a part covers ---


@pytest.mark.parametrize("body", [BODY, OPEN_BODY], ids=["closed", "with a gap"])
def test_a_body_past_the_courtyard_covers_what_it_reaches_over(body: str) -> None:
    under, beside = Box(24, 12, 26, 13), Box(31, 12, 33, 13)
    assert _is_free(board(_j1()), under, Side.FRONT)
    text = board(_j1(body))
    assert not _is_free(text, under, Side.FRONT)
    assert _is_free(text, beside, Side.FRONT)
    assert _is_free(text, under, Side.BACK), "the body is on the front alone"


@pytest.mark.parametrize("layer", ["B.CrtYd", "B.Fab"])
def test_what_a_part_draws_on_the_other_side_covers_that_side(layer: str) -> None:
    text = board(_j1(f'(fp_rect (start -5 6) (end 5 12) (layer "{layer}"))'))
    assert not _is_free(text, Box(24, 28, 26, 29), Side.BACK)


def test_on_the_other_side_a_part_covers_nothing_but_its_pads() -> None:
    assert _is_free(board(_j1()), Box(24, 19, 26, 20), Side.BACK)


def test_a_part_without_a_courtyard_covers_what_it_draws_and_its_pads() -> None:
    drawn = _j1('(fp_line (start -5 -3) (end 5 -3) (layer "F.Fab"))')
    bare = drawn.replace('(fp_rect (start -6.0 -4.0) (end 6.0 4.0) (layer "F.CrtYd"))', "")
    assert "CrtYd" not in bare
    assert not _is_free(board(bare), Box(24, 17.5, 26, 18.5), Side.FRONT)
    assert _is_free(board(bare), Box(24, 15, 26, 16), Side.FRONT)


def test_a_line_on_the_fabrication_layer_past_the_courtyard_is_no_body() -> None:
    text = board(_j1('(fp_line (start -5 -10) (end 5 -10) (layer "F.Fab"))'))
    assert _is_free(text, Box(24, 9.5, 26, 10.5), Side.FRONT)


# --- board place-texts ---


@pytest.mark.parametrize(("side", "on"), [(FRONT, []), (BOTH, ["B"]), (ANY, ["B"])])
def test_a_name_with_room_only_under_its_part_is_not_printed_there(side: TextSide, on: list[str]) -> None:
    plan = _plan(board(_j1(), *WALLS), PinText("J1.1", "IN", side))
    assert [t.side.value for t in plan.texts] == on
    told = [(n.of, n.side, n.other_side_has_room) for n in plan.not_placed]
    assert told == ([] if side is ANY else [("J1.1", FRONT, True)])
    assert all("the only free ones lie under J1" in n.reason for n in plan.not_placed)


def test_a_name_with_no_place_at_all_does_not_say_there_is_one_under_the_part() -> None:
    (missing,) = _plan(board(_j1(), silk_block(0, 0, 50, 40)), PinText("J1.1", "IN", FRONT)).not_placed
    assert "under" not in missing.reason


def test_names_and_texts_stand_beyond_a_body_past_the_courtyard() -> None:
    text = board(_j1(BODY))
    parts = (PartText("J1", "SUPPLY", FRONT),)
    plan = _plan(text, PinText("J1.1", "IN", FRONT), PinText("J1.2", "GND", FRONT), parts=parts)
    assert len(plan.texts) == 3
    assert not [t for t in plan.texts if t.ink.overlaps(ABOVE)]


def test_the_table_stands_beside_a_body_past_the_courtyard() -> None:
    # The body reaches over the middle of the board, where the table goes on an empty one.
    text = board(_j1(BODY, y=30))
    table = TextTable((TableGroup("JP1", (("1-2", "POT"), ("3-4", "0-10V"))),), FRONT)
    plan = _plan(text, table=table)
    assert plan.table is not None
    assert not plan.table.box.overlaps(Box(20.1, 20.1, 29.9, 25.9))


def test_names_stand_in_a_line_in_a_row_only_free_right_at_the_courtyard() -> None:
    # Room for one line of text, up to 0.2 mm off the courtyard, which ends at y 16.
    text = board(tht("J1", 25, 20, row(3, 3), (12, 8)), *silk_all_but((18, 14.5, 32, 16.5)))
    plan = _plan(text, *(PinText(f"J1.{n}", says, FRONT) for n, says in enumerate(("+12V", "SENSE", "GND"), 1)))
    assert [t.text for t in plan.texts] == ["+12V", "SENSE", "GND"]
    assert len({t.anchor.y for t in plan.texts}) == 1
    assert all(t.ink.y1 <= 16 for t in plan.texts)


def test_the_text_of_a_part_stands_in_a_row_only_free_right_at_the_courtyard() -> None:
    text = board(tht("J1", 25, 20, row(3, 3), (12, 8)), *silk_all_but((18, 14.5, 32, 16.5)))
    plan = _plan(text, parts=(PartText("J1", "SENSOR", FRONT),))
    assert [t.text for t in plan.texts] == ["SENSOR"]
    assert plan.texts[0].ink.y1 <= 16


def test_names_with_room_at_different_angles_are_all_placed() -> None:
    # Above pin 1 a low, wide place, above pin 2 a high, narrow one.
    text = board(tht("J1", 25, 20, row(2, 10), (14, 6)), *silk_all_but((16, 15, 24, 16.8), (29.1, 9, 30.9, 16.8)))
    plan = _plan(text, PinText("J1.1", "SUPPLY", FRONT), PinText("J1.2", "RETURN", FRONT))
    assert [(t.text, t.angle) for t in plan.texts] == [("SUPPLY", 0.0), ("RETURN", 90.0)]


# --- where the plug goes ---

#: J1 with its courtyard 2 mm off the lower edge, its pads nearer that side.
AT_EDGE = tht("J1", 25, 34, row(2, 5, y=3), (12, 8))


def test_names_keep_out_of_the_way_of_the_plug_where_they_can() -> None:
    # No line of both names fits above J1; the nearest places for each are between it and the edge.
    text = board(AT_EDGE, silk_block(18.5, 18, 25.2, 29.95))
    plan = _plan(text, PinText("J1.1", "IN", FRONT), PinText("J1.2", "GND", FRONT))
    assert len(plan.texts) == 2
    assert not [t for t in plan.texts if t.ink.overlaps(Box(19, 38, 31, 40))]
    assert not any(t.at_plug for t in plan.texts)


def test_a_name_with_no_other_place_stands_where_the_plug_goes_and_says_so() -> None:
    text = board(AT_EDGE, *silk_all_but((19, 30, 31, 40)))
    (name,) = _plan(text, PinText("J1.1", "IN", FRONT)).texts
    assert name.at_plug and name.ink.y0 > 38


def test_a_hole_in_a_letter_is_better_than_a_place_under_the_plug_and_one_in_a_sign_is_not() -> None:
    # A row of vias leaves no place above J1 without a hole; the strip at the edge has none.
    vias = [via(x / 10, 29.3, "N1") for x in range(180, 320, 3)]
    text = board(AT_EDGE, *vias, *silk_all_but((19, 28.3, 31, 40)))
    plain, signed = (_plan(text, PinText("J1.1", says, FRONT)).texts[0] for says in ("IN", "---"))
    assert (plain.at_plug, plain.cut.holes > 0) == (False, True)
    assert (signed.at_plug, signed.cut.sign) == (True, False)


def test_a_pin_header_and_the_other_side_have_no_room_to_keep_free_for_a_plug() -> None:
    header = AT_EDGE.replace("Lib:J1", "Connector_PinHeader_2.54mm:PinHeader_1x02")
    walls = silk_all_but((21.8, 38, 23.4, 40))  # room for one name, in the middle of where a plug would go
    (on_header,) = _plan(board(header, *walls), PinText("J1.1", "IN", FRONT)).texts
    walls = [wall.replace("F.SilkS", "B.SilkS") for wall in walls]
    (behind,) = _plan(board(AT_EDGE, *walls), PinText("J1.1", "IN", BACK)).texts
    assert on_header.ink.y0 > 38 and behind.ink.y0 > 38
    assert not on_header.at_plug and not behind.at_plug


# --- reference labels ---


def _label(text: str, ref: str) -> Box:
    label = read_board(text).footprint(ref).reference_text
    assert label is not None
    return label.ink.box


def test_a_reference_label_is_not_placed_under_a_body_past_the_courtyard() -> None:
    # Above R1 is no room, so its label goes below it, where the body of J1 may be.
    r1, wall = tht("R1", 25, 8.5, row(1, 0), (4, 2)), silk_block(20, 0, 30, 7.4)
    before = board(r1, _j1(BODY.replace("F.Fab", "F.Paste")), wall)
    after = board(r1, _j1(BODY), wall)
    assert _label(place_references(before).text, "R1").overlaps(ABOVE)
    assert not _label(place_references(after).text, "R1").overlaps(ABOVE)
