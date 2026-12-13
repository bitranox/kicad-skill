"""Where a part's reference and value go: beside its body, clear of its pins, for a part with pins on every side."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from kicad_fixtures import make_netlist, needs_library

from kicad_skill.domain.schematic.geometry import Orientation
from kicad_skill.domain.schematic.lint import FIELD_DISTANCE, box_gap, cuts, field_box, lint_sheet
from kicad_skill.domain.schematic.sheet import field_room
from kicad_skill.schematic import Layout, OverlapError, Sheet

if TYPE_CHECKING:
    from kicad_skill.domain.schematic.lint import PartView
    from kicad_skill.schematic import SymbolLibrary

pytestmark = needs_library

BUFFER = ("74xGxx:74AHCT1G125", "74AHCT1G125")  # a triangle with pins on all four sides (pwm's U3)


def _buffer_view(library: SymbolLibrary) -> PartView:
    sheet = Sheet(make_netlist({"U3": BUFFER}, {}), library, project="fields")
    sheet.place("U3", (50.8, 50.8), fields="corner")
    return sheet.geometry().parts[0]


def test_corner_text_stands_beside_the_body_not_past_the_pins(library: SymbolLibrary) -> None:
    view = _buffer_view(library)
    assert view.outline is not None
    gaps = [round(box_gap(field_box(f), view.outline), 2) for f in view.fields]
    assert gaps == [0.76, 0.95]  # past the pin ends they stood 8.72 and 8.82 mm off (pwm's U3)
    _, y0, x1, y1 = view.outline
    reference, value = ((f.at, f.justify) for f in view.fields)
    assert reference == ((x1, round(y0 - 1.905, 3)), "left")  # above the body's top-right corner
    assert value == ((x1, round(y1 + 1.905, 3)), "left")  # below its bottom-right corner


def test_corner_text_cuts_no_pin_line(library: SymbolLibrary) -> None:
    view = _buffer_view(library)
    boxes = [field_box(f) for f in view.fields]
    assert not [(p.number, i) for p in view.pins for i, box in enumerate(boxes) if cuts(p.at, p.end, box)]


def test_the_written_sheet_puts_the_text_where_lint_sees_it(library: SymbolLibrary) -> None:
    sheet = Sheet(make_netlist({"U3": BUFFER}, {}), library, project="fields")
    sheet.place("U3", (50.8, 50.8), fields="corner")
    reference, value = sheet.geometry().parts[0].fields
    text = sheet.text()
    assert f'(property "Reference" "U3"\n\t\t\t(at {reference.at[0]:g} {reference.at[1]:g} 0)' in text
    assert f'(property "Value" "74AHCT1G125"\n\t\t\t(at {value.at[0]:g} {value.at[1]:g} 0)' in text


def test_layout_claims_the_corner_text_where_it_stands(library: SymbolLibrary) -> None:
    netlist = make_netlist({"U3": BUFFER, "R1": ("Device:R", "10k")}, {})
    layout = Layout(Sheet(netlist, library, project="fields"))
    layout.part("U3", (50.8, 50.8))  # pins on every side: the Layout picks "corner"
    value = layout.sheet.geometry().parts[0].fields[1]
    assert value.at == (55.88, 59.055)  # its text runs right to x 68.3, past U3's pins (x 63.5)
    with pytest.raises(OverlapError, match=r"R1 would overlap U3 near \(55.88, 58.42\)"):  # the value's claim
        layout.part("R1", (68.58, 59.69), facing={"1": "left", "2": "right"})  # its body on the value, clear of U3


def test_field_room_holds_each_pin_line_from_its_tip_to_the_body(library: SymbolLibrary) -> None:
    room = field_room(library.load(BUFFER[0]), 1, (50.8, 50.8), Orientation())
    assert room.body is not None
    lines = {line.tip: line.base for line in room.pins}
    out = next(tip for tip in lines if tip[0] > room.body[2])  # the output pin runs right, off the tip
    assert lines[out][0] == room.body[2]  # its line starts at the body's right edge


def test_corner_text_keeps_off_another_part_s_pin_line_in_the_view_and_the_written_file(
    library: SymbolLibrary,
) -> None:
    """R1, placed by hand below U3, runs its pin 1 up through the spot below U3's bottom-right corner: the drawer
    sets the value below the bottom-left corner instead, the same in the lint's view and in the written file."""
    sheet = Sheet(make_netlist({"U3": BUFFER, "R1": ("Device:R", "10k")}, {}), library, project="fields")
    sheet.place("U3", (50.8, 50.8), fields="corner")
    sheet.place("R1", (60.96, 63.5))  # pin 1 from (60.96, 59.69) to (60.96, 60.96)
    u3, r1 = sheet.geometry().parts
    value = u3.fields[1]
    assert (value.at, value.justify) == ((43.18, 59.055), "right")  # below the body's bottom-left corner
    assert not [p.number for p in (*u3.pins, *r1.pins) if p.line.under(field_box(value))]
    assert f'(property "Value" "74AHCT1G125"\n\t\t\t(at {value.at[0]:g} {value.at[1]:g} 0)' in sheet.text()


_STACKED = [
    ("MCU_Microchip_ATtiny:ATtiny85-20P", "above"),
    ("MCU_Microchip_ATtiny:ATtiny85-20P", "below"),
    ("Timer:NE555P", "above"),
    ("Timer:NE555P", "below"),
    ("Regulator_Linear:L7805", "below"),
    ("Device:C_Polarized", "below"),
    ("Connector:USB_B_Micro", "below"),
]


@pytest.mark.parametrize(("symbol", "side"), _STACKED, ids=[f"{s.split(':')[1]}-{side}" for s, side in _STACKED])
def test_text_stacked_above_or_below_stands_within_the_field_distance_of_the_body_and_off_every_pin_line(
    library: SymbolLibrary, symbol: str, side: str
) -> None:
    """Each part has a pin leaving the side its text goes to: measured from the pins' ends, the outer line stood
    more than FIELD_DISTANCE from the body, and the lint's field-distance fired on the drawer's own output."""
    sheet = Sheet(make_netlist({"X1": (symbol, "LONGVALUE123")}, {}), library, project="fields")
    sheet.place("X1", (101.6, 101.6), fields=side)
    (view,) = sheet.geometry().parts
    assert view.outline is not None
    assert [round(box_gap(field_box(f), view.outline), 2) <= FIELD_DISTANCE for f in view.fields] == [True, True]
    assert not [(f.text, p.number) for f in view.fields for p in view.pins if p.line.under(field_box(f))]
    assert [f.rule for f in lint_sheet(sheet.geometry()) if f.rule in ("field-distance", "text-overlap")] == []
