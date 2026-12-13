"""place_fields on a hand-made room: which corner a part's text takes, and when it keeps the spot outside the pins."""

from __future__ import annotations

import pytest

import kicad_skill.schematic as public
from kicad_skill.domain.schematic import sheet
from kicad_skill.domain.schematic.geometry import GRID
from kicad_skill.domain.schematic.lint import FieldView, PinLine, cuts, field_box
from kicad_skill.domain.schematic.sheet import FieldRoom, FieldSpots, field_spots, place_fields


def _on_box(box: tuple[float, float, float, float], side: str) -> FieldSpots:
    """``field_spots``' two spots on ``box``, by name."""
    reference, value = field_spots(box, side)
    return FieldSpots(reference=reference, value=value)


def test_a_corner_whose_pins_block_both_sides_keeps_the_spot_outside_the_pins() -> None:
    body = (0.0, 0.0, 10.16, 10.16)
    box = (-5.08, -5.08, 15.24, 15.24)
    # a pin up from each top corner, and one down 3.81 mm right of the body: past a short text, under a long one
    pins = (
        PinLine((10.16, -5.08), (10.16, 0.0)),
        PinLine((0.0, -5.08), (0.0, 0.0)),
        PinLine((13.97, 15.24), (13.97, 10.16)),
    )
    room = FieldRoom(box, body, pins)
    spots = place_fields(room, "corner", reference="U1", value="LONGVALUE")
    assert spots.reference == field_spots(box, "corner")[0]  # both top corners have a pin running up from them
    assert spots.value == ((0.0, 12.065), "right")  # LONGVALUE from the bottom right corner runs under that pin
    assert place_fields(room, "corner", reference="U1", value="V").value == ((10.16, 12.065), "left")  # clears it
    assert not any(cuts(line.tip, line.base, field_box(FieldView("LONGVALUE", *spots.value))) for line in pins)


def test_a_unit_drawing_no_graphics_keeps_the_spot_outside_the_pins() -> None:
    box = (0.0, 0.0, 10.16, 10.16)
    assert place_fields(FieldRoom(box), "corner", reference="U1", value="X") == _on_box(box, "corner")


@pytest.mark.parametrize("side", ["auto", "right", "left"])
def test_every_other_side_is_field_spots_on_the_box(side: str) -> None:
    box = (0.0, 0.0, 10.16, 5.08)
    room = FieldRoom(box, (1.27, 1.27, 8.89, 3.81), (PinLine((0.0, 2.54), (1.27, 2.54)),))
    assert place_fields(room, side, reference="R1", value="10k") == _on_box(box, side)


def test_the_reference_is_judged_by_its_own_width_and_the_value_by_its_own() -> None:
    body = (0.0, 0.0, 10.16, 10.16)
    box = (-5.08, -5.08, 15.24, 15.24)
    # a pin up 3.81 mm right of the body and one down 3.81 mm right of it: each cuts a long text, not a short one
    pins = (PinLine((13.97, -5.08), (13.97, 0.0)), PinLine((13.97, 15.24), (13.97, 10.16)))
    room = FieldRoom(box, body, pins)
    spots = place_fields(room, "corner", reference="U1", value="LONGVALUE")
    assert spots == FieldSpots(reference=((10.16, -1.905), "left"), value=((0.0, 12.065), "right"))
    spots = place_fields(room, "corner", reference="LONGREF", value="V")
    assert spots == FieldSpots(reference=((0.0, -1.905), "right"), value=((10.16, 12.065), "left"))


def test_the_public_module_offers_the_text_placement_a_sheet_draws_with_and_the_flag_wire_s_length() -> None:
    offered = set(public.__all__)
    assert {"FLAG_STUB", "FieldRoom", "FieldSpots", "field_room", "place_fields"} <= offered
    assert "field_spots" not in offered, "its corner spot stands past the pins, where a sheet no longer puts text"
    assert (public.place_fields, public.field_room) == (sheet.place_fields, sheet.field_room)
    assert public.FLAG_STUB == sheet.FLAG_STUB == 2 * GRID


def test_a_pin_of_length_0_has_no_line_and_lies_under_no_text() -> None:
    """The drawer, a review's text and flag checks and the lint all skip such a pin: only its point is there."""
    point, pin = PinLine((2.54, 2.54), (2.54, 2.54)), PinLine((2.54, 0.0), (2.54, 5.08))
    box = (0.0, 1.27, 5.08, 3.81)
    assert (point.drawn, point.under(box)) == (False, False)
    assert (pin.drawn, pin.under(box)) == (True, True)


_BODY = (0.0, 0.0, 10.16, 10.16)
_TALL = (0.0, -5.08, 10.16, 15.24)  # pins up from the top edge and down from the bottom one


@pytest.mark.parametrize(
    ("side", "reference", "value"),
    [
        ("above", ((5.08, -4.445), ""), ((5.08, -1.905), "")),
        ("below", ((5.08, 12.065), ""), ((5.08, 14.605), "")),
    ],
)
def test_text_above_or_below_stacks_off_the_body_centred_where_no_pin_leaves_that_side(
    side: str, reference: tuple[tuple[float, float], str], value: tuple[tuple[float, float], str]
) -> None:
    """The box reaches 5.08 mm past the body (pins on the left side); the text is measured from the body."""
    room = FieldRoom(_TALL, _BODY, (PinLine((-5.08, 5.08), (0.0, 5.08)),))
    assert place_fields(room, side, reference="U1", value="LONGVALUE") == FieldSpots(reference=reference, value=value)


@pytest.mark.parametrize(
    ("side", "reference", "value"),
    [
        ("above", ((10.16, -4.445), "left"), ((10.16, -1.905), "left")),
        ("below", ((10.16, 12.065), "left"), ((10.16, 14.605), "left")),
    ],
)
def test_a_pin_leaving_the_middle_of_that_side_pushes_both_lines_to_the_right_edge(
    side: str, reference: tuple[tuple[float, float], str], value: tuple[tuple[float, float], str]
) -> None:
    """Only the inner line crosses the 2.54 mm pin; both lines move, so they stay one above the other."""
    pins = (PinLine((5.08, -2.54), (5.08, 0.0)), PinLine((5.08, 12.7), (5.08, 10.16)))
    room = FieldRoom(_TALL, _BODY, pins)
    assert place_fields(room, side, reference="U1", value="LONGVALUE") == FieldSpots(reference=reference, value=value)


@pytest.mark.parametrize("side", ["above", "below"])
def test_text_above_or_below_with_pins_at_every_spot_keeps_the_spots_on_the_box(side: str) -> None:
    pins = tuple(
        PinLine((x, y_tip), (x, y_base)) for x in (0.0, 5.08, 10.16) for y_tip, y_base in ((-5.08, 0.0), (15.24, 10.16))
    )
    room = FieldRoom(_TALL, _BODY, pins)
    assert place_fields(room, side, reference="U1", value="LONGVALUE") == _on_box(_TALL, side)
