"""Readability lint of a drawn sheet: each rule fires on a drawing that breaks it, and not on one that keeps it."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from kicad_fixtures import make_netlist, needs_library
from placement_fixtures import mcu_block, power_block

from kicad_skill.schematic import RULES, Finding, Layout, Netlist, Orientation, Schematic, Sheet, hang, text_width

if TYPE_CHECKING:
    from kicad_skill.schematic import SymbolLibrary

pytestmark = needs_library


def _rules(findings: list[Finding], rule: str) -> list[Finding]:
    return [f for f in findings if f.rule == rule]


def _resistors(*refs: str) -> Netlist:
    return make_netlist(dict.fromkeys(refs, ("Device:R", "10k")), {})


def _sheet(library: SymbolLibrary, netlist: Netlist | None = None) -> Sheet:
    return Sheet(netlist or make_netlist({}, {}), library, project="lint")


# --- the Finding record -----------------------------------------------------------------------


def test_every_finding_names_a_known_rule_and_a_severity(library: SymbolLibrary) -> None:
    sheet = _sheet(library)
    sheet.wire((25.4, 25.4), (25.4, 50.8))
    sheet.wire((12.7, 38.1), (38.1, 38.1))
    sheet.label("SDA", (25.4, 25.4), rotation=90)
    findings = sheet.lint()
    assert findings
    assert {f.rule for f in findings} <= set(RULES)
    assert {f.severity for f in findings} <= {"error", "warning", "info"}


def test_lint_never_blocks_writing(library: SymbolLibrary) -> None:
    sheet = _sheet(library, _resistors("R1"))
    sheet.place("R1", (25.4, 25.4))
    sheet.power("+5V", (25.4, 21.59), rotation=180)
    sheet.power("GND", (25.4, 29.21))
    assert sheet.lint()
    assert sheet.problems() == []
    assert sheet.text().startswith("(kicad_sch")


# --- crowded-junction -------------------------------------------------------------------------


def test_four_wires_ending_at_one_point_are_an_allowed_junction(library: SymbolLibrary) -> None:
    sheet = _sheet(library)
    centre = (25.4, 25.4)
    for end in ((20.32, 25.4), (30.48, 25.4), (25.4, 20.32), (25.4, 30.48)):
        sheet.wire(centre, end)
    assert _rules(sheet.lint(), "crowded-junction") == []


def test_five_connections_at_one_point_are_a_crowded_junction(library: SymbolLibrary) -> None:
    sheet = _sheet(library)
    centre = (25.4, 25.4)
    for end in ((20.32, 25.4), (30.48, 25.4), (25.4, 20.32), (25.4, 30.48), (30.48, 30.48)):
        sheet.wire(centre, end)  # the last one bends: its first leg also ends here
    found = _rules(sheet.lint(), "crowded-junction")
    assert [(f.severity, f.at) for f in found] == [("error", centre)]


def test_a_wire_passing_through_counts_twice(library: SymbolLibrary) -> None:
    sheet = _sheet(library)
    sheet.wire((20.32, 25.4), (30.48, 25.4))  # through the point: two connections
    sheet.wire((25.4, 25.4), (25.4, 20.32))
    sheet.wire((25.4, 25.4), (25.4, 30.48))
    assert _rules(sheet.lint(), "crowded-junction") == []
    sheet.wire((25.4, 25.4), (35.56, 20.32))  # a fifth
    assert [f.at for f in _rules(sheet.lint(), "crowded-junction")] == [(25.4, 25.4)]


# --- pin-needs-wire ---------------------------------------------------------------------------


def test_two_pins_touching_without_a_wire_are_a_warning(library: SymbolLibrary) -> None:
    sheet = _sheet(library, _resistors("R1", "R2"))
    r1 = sheet.place("R1", (25.4, 25.4))
    r2 = sheet.place("R2", (25.4, 33.02))
    assert r1["2"] == r2["1"]  # R2 hangs straight off R1's lower pin
    found = _rules(sheet.lint(), "pin-needs-wire")
    assert [(f.severity, f.at) for f in found] == [("warning", r1["2"])]
    assert "R1" in found[0].message
    assert "R2" in found[0].message


def test_a_pin_where_two_wires_branch_is_a_warning(library: SymbolLibrary) -> None:
    sheet = _sheet(library, _resistors("R1"))
    r1 = sheet.place("R1", (25.4, 25.4))
    sheet.wire(r1["2"], (25.4, 35.56))
    sheet.wire(r1["2"], (35.56, 29.21))  # a second wire leaves the same pin
    found = _rules(sheet.lint(), "pin-needs-wire")
    assert [(f.severity, f.at) for f in found] == [("warning", r1["2"])]


def test_a_pin_with_one_wire_branching_on_the_wire_is_clean(library: SymbolLibrary) -> None:
    sheet = _sheet(library, _resistors("R1"))
    r1 = sheet.place("R1", (25.4, 25.4))
    sheet.wire(r1["2"], (25.4, 33.02))
    sheet.wire((25.4, 33.02), (25.4, 38.1))
    sheet.wire((25.4, 33.02), (35.56, 33.02))  # the branch is on the wire, with its dot
    assert _rules(sheet.lint(), "pin-needs-wire") == []


# --- label-needs-wire -------------------------------------------------------------------------


def test_a_label_directly_on_a_pin_is_a_warning(library: SymbolLibrary) -> None:
    sheet = _sheet(library, _resistors("R1"))
    r1 = sheet.place("R1", (25.4, 25.4))
    sheet.label("A", r1["1"])
    sheet.hierarchical_label("B", r1["2"])
    found = _rules(sheet.lint(), "label-needs-wire")
    assert sorted((f.severity, f.at) for f in found) == sorted([("warning", r1["1"]), ("warning", r1["2"])])


def test_a_label_on_a_junction_is_a_warning(library: SymbolLibrary) -> None:
    sheet = _sheet(library)
    tee = (25.4, 25.4)
    for end in ((35.56, 25.4), (25.4, 20.32), (25.4, 30.48)):
        sheet.wire(tee, end)
    sheet.hierarchical_label("AIN", tee, rotation=180)
    found = _rules(sheet.lint(), "label-needs-wire")
    assert [(f.severity, f.at) for f in found] == [("warning", tee)]


def test_a_label_on_a_free_wire_end_is_clean(library: SymbolLibrary) -> None:
    sheet = _sheet(library)
    sheet.wire((25.4, 25.4), (38.1, 25.4))
    sheet.label("END", (25.4, 25.4))
    sheet.hierarchical_label("OUT", (38.1, 25.4))
    assert _rules(sheet.lint(), "label-needs-wire") == []


def test_a_label_on_a_bend_or_between_two_wires_is_a_warning(library: SymbolLibrary) -> None:
    # the label connects its net elsewhere: with two wires under it the reader sees a junction
    sheet = _sheet(library)
    sheet.wire((25.4, 38.1), (38.1, 38.1))
    sheet.wire((38.1, 38.1), (38.1, 50.8))
    sheet.label("CORNER", (38.1, 38.1))
    sheet.wire((50.8, 25.4), (63.5, 25.4))
    sheet.wire((63.5, 25.4), (76.2, 25.4))
    sheet.label("ON_LINE", (63.5, 25.4))
    found = _rules(sheet.lint(), "label-needs-wire")
    assert [f.at for f in found] == [(38.1, 38.1), (63.5, 25.4)]  # in the order drawn


def test_a_power_symbol_on_a_pin_or_where_two_wires_meet_is_a_warning(library: SymbolLibrary) -> None:
    sheet = _sheet(library, _resistors("R1"))
    r1 = sheet.place("R1", (25.4, 25.4))
    sheet.power("+5V", r1["1"])
    corner = (50.8, 38.1)
    sheet.wire((38.1, 38.1), corner)
    sheet.wire(corner, (50.8, 25.4))
    sheet.power("GND", corner)  # with the symbol's pin, three connections: a junction
    found = _rules(sheet.lint(), "label-needs-wire")
    assert [f.at for f in found] == [r1["1"], corner]  # in the order drawn


def test_a_power_symbol_on_its_own_wire_end_and_a_flag_on_its_own_wire_are_clean(library: SymbolLibrary) -> None:
    sheet = _sheet(library)
    tee = (25.4, 25.4)
    for end in ((35.56, 25.4), (15.24, 25.4), (25.4, 30.48)):
        sheet.wire(tee, end)
    sheet.power("GND", (25.4, 30.48))
    sheet.power_flag(tee)  # on a wire of its own, 2.54 mm above the tee
    assert _rules(sheet.lint(), "label-needs-wire") == []


def test_a_power_flag_on_a_tee_a_bend_or_a_pin_is_a_warning(library: SymbolLibrary) -> None:
    sheet = _sheet(library, _resistors("R1"))
    r1 = sheet.place("R1", (63.5, 25.4))
    tee, corner = (25.4, 25.4), (50.8, 38.1)
    for end in ((35.56, 25.4), (15.24, 25.4), (25.4, 30.48)):
        sheet.wire(tee, end)
    sheet.wire((38.1, 38.1), corner, (50.8, 50.8))
    for at in (tee, corner, r1["1"]):
        sheet.power_flag(at, stub=0)
    found = _rules(sheet.lint(), "label-needs-wire")
    assert [f.message for f in found] == [
        "power flag at (25.4, 25.4) sits where 3 wires meet; put it at the free end of its own wire",
        "power flag at (50.8, 38.1) sits where 2 wires meet; put it at the free end of its own wire",
        f"power flag at ({r1['1'][0]:g}, {r1['1'][1]:g}) sits on a pin; put it at the free end of its own wire",
    ]


def test_a_power_flag_at_the_end_of_one_wire_is_clean(library: SymbolLibrary) -> None:
    sheet = _sheet(library)
    sheet.wire((25.4, 25.4), (25.4, 22.86))
    sheet.power_flag((25.4, 22.86), stub=0)  # a generator that drew the flag's wire itself
    assert _rules(sheet.lint(), "label-needs-wire") == []


# --- wire-through-body ------------------------------------------------------------------------


def test_a_wire_across_a_body_is_reported(library: SymbolLibrary) -> None:
    sheet = _sheet(library, _resistors("R1"))
    sheet.place("R1", (25.4, 25.4))
    sheet.wire((20.32, 25.4), (30.48, 25.4))
    found = _rules(sheet.lint(), "wire-through-body")
    assert [(f.severity, f.at) for f in found] == [("error", (25.4, 25.4))]
    assert "R1" in found[0].message


def test_a_wire_crossing_a_pin_line_is_reported_even_outside_the_body(library: SymbolLibrary) -> None:
    sheet = _sheet(library, make_netlist({"U1": ("Regulator_Linear:L7805", "L7805")}, {}))
    u1 = sheet.place("U1", (50.8, 50.8))
    assert u1["IN"] == (43.18, 50.8)  # the IN pin line runs from here to the body edge at x = 45.72
    sheet.wire((44.45, 45.72), (44.45, 55.88))
    found = _rules(sheet.lint(), "wire-through-body")
    assert [f.at for f in found] == [(44.45, 50.8)]
    assert "U1.1" in found[0].message


def test_wires_that_end_on_pins_are_not_through_the_body(library: SymbolLibrary) -> None:
    sheet = _sheet(library, _resistors("R1"))
    r1 = sheet.place("R1", (25.4, 25.4))
    sheet.wire(r1["1"], (25.4, 15.24))
    sheet.wire(r1["2"], (25.4, 35.56))
    sheet.wire(r1["2"], (35.56, 29.21))
    assert _rules(sheet.lint(), "wire-through-body") == []


def test_a_wire_leading_out_of_a_pin_past_graphics_beside_it_is_not_through_the_body(library: SymbolLibrary) -> None:
    # An upright LED's light arrows reach below its cathode pin's end, beside the pin line: the
    # wire continuing that pin downward runs past the arrows, not through the body.
    sheet = _sheet(library, make_netlist({"D3": ("Device:LED", "green")}, {}))
    d3 = sheet.place("D3", (25.4, 25.4), orient=Orientation(90))
    cathode, anode = d3["1"], d3["2"]
    assert cathode[1] > anode[1]  # the cathode points down
    sheet.wire(cathode, (cathode[0], cathode[1] + 5.08))
    sheet.wire(anode, (anode[0], anode[1] - 5.08))
    assert _rules(sheet.lint(), "wire-through-body") == []


def test_a_wire_from_a_pin_back_across_its_own_body_is_still_reported(library: SymbolLibrary) -> None:
    sheet = _sheet(library, _resistors("R1"))
    r1 = sheet.place("R1", (25.4, 25.4))
    sheet.wire(r1["1"], (25.4, 35.56))  # from the top pin down through the body
    assert _rules(sheet.lint(), "wire-through-body") != []


# --- text-overlap -----------------------------------------------------------------------------


def _upright_r1(sheet: Sheet) -> tuple[float, float]:
    """R1 upright at (25.4, 25.4), fields on the right; returns where its value text sits."""
    sheet.place("R1", (25.4, 25.4), fields="right")
    return (27.686, 26.67)  # 1.27 mm right of the body edge (x = 26.416), one line below the centre


def test_a_wire_through_a_field_is_reported(library: SymbolLibrary) -> None:
    sheet = _sheet(library, _resistors("R1"))
    value_at = _upright_r1(sheet)
    sheet.wire((29.21, 20.32), (29.21, 33.02))
    found = _rules(sheet.lint(), "text-overlap")
    assert {f.message for f in found} == {
        "R1 'R1' overlaps the wire (29.21, 20.32)-(29.21, 33.02)",
        "R1 '10k' overlaps the wire (29.21, 20.32)-(29.21, 33.02)",
    }
    assert value_at in {f.at for f in found}


def test_fields_of_two_parts_overlapping_are_reported_once(library: SymbolLibrary) -> None:
    sheet = _sheet(library, _resistors("R1", "R2"))
    _upright_r1(sheet)
    sheet.place("R2", (33.02, 25.4), fields="left")  # its texts end where R1's start: they overlap, no body does
    found = _rules(sheet.lint(), "text-overlap")
    assert sorted(f.message for f in found) == ["R1 '10k' overlaps R2 '10k'", "R1 'R1' overlaps R2 'R2'"]
    assert all(f.severity == "warning" for f in found)


def test_a_field_over_another_body_a_label_or_a_power_symbol_is_reported(library: SymbolLibrary) -> None:
    sheet = _sheet(library, _resistors("R1", "R2"))
    _upright_r1(sheet)
    sheet.place("R2", (30.48, 26.67), orient=Orientation(90))  # lying, its body under R1's value
    sheet.label("LONG_NET_NAME", (27.94, 24.13))  # its text on R1's reference
    sheet.power("GND", (29.21, 22.86))  # its graphic hangs down into R1's reference
    messages = {f.message for f in _rules(sheet.lint(), "text-overlap")}
    assert "R1 '10k' overlaps the body of R2" in messages
    assert "R1 'R1' overlaps label LONG_NET_NAME" in messages
    assert any(m.startswith("R1 ") and m.endswith("overlaps the GND symbol") for m in messages)


def test_a_part_with_its_fields_clear_of_everything_has_no_overlap(library: SymbolLibrary) -> None:
    sheet = _sheet(library, _resistors("R1", "R2"))
    r1 = sheet.place("R1", (25.4, 25.4), fields="right")
    sheet.place("R2", (50.8, 25.4), fields="right")
    sheet.wire(r1["1"], (25.4, 15.24))
    sheet.power("GND", (50.8, 35.56))
    assert _rules(sheet.lint(), "text-overlap") == []


def test_a_wire_through_a_labels_text_is_reported(library: SymbolLibrary) -> None:
    # A part's ground drop running down through a column of header labels reads as part of each name.
    sheet = _sheet(library)
    sheet.wire((25.4, 25.4), (50.8, 25.4))
    sheet.label("PWM_MISO", (25.4, 25.4), rotation=180)  # text runs left from the line's end, above it
    sheet.wire((50.8, 30.48), (76.2, 30.48))
    sheet.hierarchical_label("ADC_SCK", (76.2, 30.48))  # text centred on the line, right of the arrow
    left, right = 21.59, 82.55  # on the grid, inside each text
    assert text_width("PWM_MISO") > 25.4 - left
    assert text_width("ADC_SCK") > right - 76.2
    sheet.wire((left, 15.24), (left, 38.1))
    sheet.wire((right, 15.24), (right, 38.1))
    messages = {f.message for f in _rules(sheet.lint(), "text-overlap")}
    assert any(m.startswith("label PWM_MISO overlaps the wire ") for m in messages), messages
    assert any(m.startswith("label ADC_SCK overlaps the wire ") for m in messages), messages


def test_a_labels_own_line_and_a_stub_ending_at_it_are_not_through_its_text(library: SymbolLibrary) -> None:
    sheet = _sheet(library)
    sheet.wire((25.4, 25.4), (50.8, 25.4))
    sheet.wire((50.8, 25.4), (76.2, 25.4))
    sheet.label("LED_MOSI", (38.1, 25.4))  # on the middle of a line between parts, as line_label draws it
    sheet.wire((76.2, 25.4), (76.2, 38.1))
    sheet.wire((25.4, 50.8), (25.4, 38.1))  # a stub running up to a level label's anchor
    sheet.label("RESET", (25.4, 38.1))
    sheet.wire((63.5, 50.8), (76.2, 50.8))
    sheet.hierarchical_label("OUT", (76.2, 50.8))
    assert [f.message for f in _rules(sheet.lint(), "text-overlap")] == []


def test_text_width_follows_kicads_stroke_font_advances() -> None:
    unit = 1.27 / 21
    assert text_width("m") == pytest.approx(28 * unit)  # the widest measured glyph
    assert text_width("i") == pytest.approx(10 * unit)
    assert text_width("~{RESET}") == pytest.approx(text_width("RESET"))  # the overbar markup is not drawn
    assert text_width(chr(0x2126)) == pytest.approx(28 * unit)  # a glyph not measured counts as the widest


# --- power-orientation ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "rotation", "kind", "way"), [("+5V", 90, "supply", "up"), ("GND", 180, "ground", "down")]
)
def test_a_turned_power_symbol_is_reported_with_the_way_it_should_point(
    library: SymbolLibrary, name: str, rotation: int, kind: str, way: str
) -> None:
    sheet = _sheet(library)
    sheet.power(name, (25.4, 25.4), rotation=rotation)
    found = _rules(sheet.lint(), "power-orientation")
    assert len(found) == 1
    assert found[0].message.startswith(f"{kind} symbol {name} at (25.4, 25.4) is turned {rotation}")
    assert found[0].message.endswith(f"pointing {way}")


def test_upright_power_symbols_and_any_power_flag_pass(library: SymbolLibrary) -> None:
    sheet = _sheet(library)
    sheet.power("+5V", (25.4, 25.4))
    sheet.power("GND", (25.4, 38.1))
    sheet.power_flag((50.8, 25.4), rotation=90)  # off any power symbol: power_flag refuses a wire off one's point
    assert _rules(sheet.lint(), "power-orientation") == []


# --- text-not-level ---------------------------------------------------------------------------


def test_a_vertical_label_is_reported_and_a_level_one_is_not(library: SymbolLibrary) -> None:
    sheet = _sheet(library)
    for x, rotation in ((25.4, 0), (50.8, 90), (76.2, 180), (101.6, 270)):
        sheet.wire((x, 25.4), (x, 38.1))
        sheet.label(f"N{rotation}", (x, 25.4), rotation=rotation)
    sheet.wire((127.0, 25.4), (127.0, 38.1))
    sheet.hierarchical_label("H", (127.0, 25.4), rotation=270)
    found = _rules(sheet.lint(), "text-not-level")
    assert [f.at for f in found] == [(50.8, 25.4), (101.6, 25.4), (127.0, 25.4)]
    assert found[2].message.startswith("hierarchical label H")


# --- label-anchor and a label that touches nothing --------------------------------------------


def test_a_local_label_on_the_middle_of_a_horizontal_wire_is_clean(library: SymbolLibrary) -> None:
    # the name of a line drawn between parts sits on the line, its text above it, no stub
    sheet = _sheet(library)
    sheet.wire((25.4, 25.4), (50.8, 25.4))
    sheet.label("MID", (38.1, 25.4))
    rules = ("label-anchor", "label-needs-wire", "label-on-stub")
    assert [f for f in sheet.lint() if f.rule in rules] == []


def test_a_hierarchical_label_or_a_label_on_a_vertical_wire_s_middle_is_a_warning(library: SymbolLibrary) -> None:
    sheet = _sheet(library)
    sheet.wire((25.4, 25.4), (50.8, 25.4))
    sheet.hierarchical_label("MID", (38.1, 25.4))  # its flag belongs at a wire end
    sheet.wire((63.5, 25.4), (63.5, 50.8))
    sheet.label("UP", (63.5, 38.1))  # level text from a vertical wire reads as a branch
    sheet.label("END", (63.5, 50.8))
    found = _rules(sheet.lint(), "label-anchor")
    assert [(f.severity, f.at) for f in found] == [("warning", (38.1, 25.4)), ("warning", (63.5, 38.1))]


# --- label-on-stub ----------------------------------------------------------------------------


def test_a_local_label_on_a_stub_off_a_line_is_a_warning(library: SymbolLibrary) -> None:
    # the stub reads as a branch to a part; the label belongs on the line itself
    sheet = _sheet(library)
    sheet.wire((25.4, 25.4), (50.8, 25.4))
    sheet.wire((38.1, 25.4), (38.1, 20.32))
    sheet.label("LED", (38.1, 20.32))
    found = _rules(sheet.lint(), "label-on-stub")
    assert [(f.severity, f.at) for f in found] == [("warning", (38.1, 20.32))]
    assert "on the line" in found[0].message


def test_a_label_on_a_stub_from_a_pin_and_a_hierarchical_label_on_a_stub_are_clean(library: SymbolLibrary) -> None:
    sheet = _sheet(library, _resistors("R1"))
    r1 = sheet.place("R1", (25.4, 25.4))
    sheet.wire(r1["1"], (25.4, 17.78))
    sheet.label("TOP", (25.4, 17.78))  # a header pin joined only by its name: the stub is its own
    sheet.wire((50.8, 25.4), (76.2, 25.4))
    sheet.wire((63.5, 25.4), (63.5, 20.32))
    sheet.hierarchical_label("OUT", (63.5, 20.32))  # a sheet label keeps its flag clear of the line
    assert _rules(sheet.lint(), "label-on-stub") == []


# --- label-spacing ----------------------------------------------------------------------------


def _header_labels(library: SymbolLibrary, pitch: float) -> Sheet:
    """Two local labels at the free ends of stubs ``pitch`` apart, text running left, like a header's pins."""
    sheet = _sheet(library)
    for y, name in ((25.4, "PWM_MISO"), (25.4 + pitch, "ADC_SCK")):
        sheet.wire((50.8, y), (55.88, y))
        sheet.label(name, (50.8, y), rotation=180)
    return sheet


def test_two_local_labels_stacked_one_pin_apart_are_a_warning_on_the_lower_one(library: SymbolLibrary) -> None:
    # lifted half a text height off its wire, the lower name sits nearer the line above
    found = _rules(_header_labels(library, 2.54).lint(), "label-spacing")
    assert [(f.severity, f.at) for f in found] == [("warning", (50.8, 27.94))]
    assert "PWM_MISO" in found[0].message
    assert "5.08 mm" in found[0].message


@pytest.mark.parametrize("pitch", [5.08, 7.62])
def test_local_labels_two_pins_apart_or_more_are_clean(library: SymbolLibrary, pitch: float) -> None:
    assert _rules(_header_labels(library, pitch).lint(), "label-spacing") == []


def test_a_wire_close_above_a_local_label_s_text_is_a_warning(library: SymbolLibrary) -> None:
    sheet = _sheet(library)
    sheet.wire((25.4, 25.4), (50.8, 25.4))
    sheet.label("LOW", (30.48, 27.94))
    sheet.wire((30.48, 27.94), (30.48, 33.02))
    found = _rules(sheet.lint(), "label-spacing")
    assert [f.at for f in found] == [(30.48, 27.94)]


def test_a_wire_close_below_a_label_or_above_beside_its_text_is_clean(library: SymbolLibrary) -> None:
    sheet = _sheet(library)
    sheet.wire((25.4, 30.48), (50.8, 30.48))  # below the label's wire: its text rises away from it
    sheet.wire((63.5, 25.4), (76.2, 25.4))  # above, but right of where the text ends
    sheet.wire((25.4, 27.94), (38.1, 27.94))
    sheet.label("TOP", (25.4, 27.94))
    assert _rules(sheet.lint(), "label-spacing") == []


def test_a_label_on_the_middle_of_its_own_line_is_not_crowded_by_that_line(library: SymbolLibrary) -> None:
    sheet = _sheet(library)
    sheet.wire((25.4, 25.4), (50.8, 25.4))
    sheet.label("MID", (30.48, 25.4))
    assert _rules(sheet.lint(), "label-spacing") == []


def test_a_label_whose_piece_reaches_no_pin_is_a_problem(library: SymbolLibrary) -> None:
    netlist = make_netlist({"R1": ("Device:R", "10k")}, {"A": {("R1", "1")}})
    sheet = _sheet(library, netlist)
    sheet.label("A", sheet.place("R1", (25.4, 25.4))["1"])
    sheet.label("LOST", (50.8, 25.4))
    sheet.wire((50.8, 38.1), (63.5, 38.1))
    sheet.label("B", (50.8, 38.1))  # on a wire, but nothing on its net is a pin
    sheet.label("B", (63.5, 38.1))
    sheet.wire((50.8, 50.8), (63.5, 50.8))
    sheet.label("A", (50.8, 50.8))  # joined by name to the label on R1's pin
    sheet.label("A", (63.5, 50.8))
    sheet.hierarchical_label("GONE", (76.2, 25.4))
    assert sheet.problems() == [
        "label LOST at (50.8, 25.4) reaches no pin",
        "label B at (50.8, 38.1) reaches no pin",
        "label B at (63.5, 38.1) reaches no pin",
        "hierarchical label GONE at (76.2, 25.4) connects to nothing",
    ]


def test_a_label_reaching_a_pin_or_a_hierarchical_label_on_a_wire_is_no_problem(library: SymbolLibrary) -> None:
    netlist = make_netlist({"R1": ("Device:R", "10k")}, {"A": {("R1", "1")}, "B": {("R1", "2")}})
    sheet = _sheet(library, netlist)
    r1 = sheet.place("R1", (25.4, 25.4))
    sheet.label("A", r1["1"])
    sheet.wire(r1["2"], (25.4, 38.1))
    sheet.label("B", (25.4, 33.02))  # on the middle of the wire
    sheet.label("B", (25.4, 38.1))
    sheet.wire((50.8, 25.4), (63.5, 25.4))
    sheet.hierarchical_label("UP", (50.8, 25.4))  # leads on through its sheet pin
    sheet.hierarchical_label("UP", (63.5, 25.4))
    assert sheet.problems() == []


# --- decoupling-distance ----------------------------------------------------------------------


def _regulator(*caps: tuple[str, str], ground: str = "GND") -> Netlist:
    parts = {"U1": ("Regulator_Linear:L7805", "L7805")} | {c: ("Device:C", "100n") for c, _ in caps}
    nets: dict[str, set[tuple[str, str]]] = {"VIN": {("U1", "1")}, ground: {("U1", "2")}, "+5V": {("U1", "3")}}
    for cap, net in caps:
        nets[net].add((cap, "1"))
        nets[ground].add((cap, "2"))
    return make_netlist(parts, nets)


def test_a_decoupling_capacitor_far_from_the_supply_pin_is_a_warning(library: SymbolLibrary) -> None:
    sheet = _sheet(library, _regulator(("C1", "VIN"), ("C2", "VIN")))
    sheet.place("U1", (50.8, 50.8))  # IN at (43.18, 50.8)
    sheet.place("C1", (43.18, 58.42))  # its VIN pin 3.81 mm below IN
    sheet.place("C2", (101.6, 50.8))
    found = _rules(sheet.lint(), "decoupling-distance")
    assert [(f.severity, f.at) for f in found] == [("warning", (101.6, 46.99))]
    assert "C2 decouples VIN" in found[0].message
    assert "U1.1" in found[0].message
    assert _rules(sheet.lint(decoupling_distance=100.0), "decoupling-distance") == []


def test_a_capacitor_to_a_ground_called_0v_decouples_like_one_to_gnd(library: SymbolLibrary) -> None:
    sheet = _sheet(library, _regulator(("C2", "VIN"), ground="0V"))
    sheet.place("U1", (50.8, 50.8))
    sheet.place("C2", (101.6, 50.8))
    found = _rules(sheet.lint(), "decoupling-distance")
    assert ["C2 decouples VIN" in one.message for one in found] == [True]


def test_a_capacitor_on_a_rail_without_an_ic_supply_pin_on_the_sheet_is_info(library: SymbolLibrary) -> None:
    sheet = _sheet(library, _regulator(("C3", "+5V")))
    sheet.place("C3", (25.4, 25.4))  # +5V is fed by U1's power output, which is no supply pin
    found = _rules(sheet.lint(), "decoupling-distance")
    assert [(f.severity, f.at) for f in found] == [("info", (25.4, 21.59))]


def test_a_capacitor_wired_to_the_supply_pin_is_at_the_pin_however_long_the_wire(library: SymbolLibrary) -> None:
    # The reader follows the wire from the capacitor to the pin it serves; the distance that matters
    # is the one a capacitor reached only through a label or a power symbol leaves to guesswork.
    sheet = _sheet(library, _regulator(("C2", "VIN")))
    u1 = sheet.place("U1", (50.8, 50.8))
    c2 = sheet.place("C2", (101.6, 50.8))
    sheet.wire(c2["1"], (101.6, 43.18), (u1["IN"][0], 43.18), u1["IN"])
    assert _rules(sheet.lint(), "decoupling-distance") == []


def test_capacitors_decouple_drew_pass_the_decoupling_rule(library: SymbolLibrary) -> None:
    sheet = Sheet(mcu_block(), library)
    layout = Layout(sheet)
    layout.part("U2", (0.0, 0.0))
    layout.decouple("U2", "VCC", ["C5", "C6"], side="left")
    assert _rules(sheet.lint(), "decoupling-distance") == []


def test_capacitors_hung_on_a_regulators_input_and_output_lines_pass_the_decoupling_rule(
    library: SymbolLibrary,
) -> None:
    # C1 and C2 on VIN, wired along the line to the regulator's IN; C3 and C4 on its OUT, which
    # is a power output: the pin they serve, though no IC supply pin is on the sheet.
    sheet = Sheet(power_block(), library)
    Layout(sheet).chain(
        ["J1", "F1", "D1", hang("D2", "C1", "C2"), "U1", hang("C3", "C4", ("R1", "D3"))], start=(0.0, 0.0)
    )
    assert _rules(sheet.lint(), "decoupling-distance") == []


def _output_caps(bulk: str, small: str) -> Netlist:
    return make_netlist(
        {"U1": ("Regulator_Linear:L7805", "L7805"), "C3": ("Device:C_Polarized", bulk), "C4": ("Device:C", small)},
        {
            "VIN": {("U1", "1")},
            "GND": {("U1", "2"), ("C3", "2"), ("C4", "2")},
            "+5V": {("U1", "3"), ("C3", "1"), ("C4", "1")},
        },
    )


def _caps_on_the_output(library: SymbolLibrary, netlist: Netlist, near: str, far: str) -> Sheet:
    sheet = _sheet(library, netlist)
    u1 = sheet.place("U1", (50.8, 50.8))
    first = sheet.place(near, (63.5, 54.61))  # pin 1 on the line from OUT
    second = sheet.place(far, (76.2, 54.61))
    sheet.wire(u1["OUT"], first["1"], second["1"])
    return sheet


def test_a_bulk_capacitor_nearer_the_pin_than_a_smaller_one_is_a_warning(library: SymbolLibrary) -> None:
    sheet = _caps_on_the_output(library, _output_caps("47u", "100n"), near="C3", far="C4")
    found = _rules(sheet.lint(), "decoupling-order")
    assert [(f.severity, f.at, f.message) for f in found] == [
        (
            "warning",
            (63.5, 50.8),
            "C3 (47u) sits nearer U1.3 than C4 (100n); draw the smallest capacitor nearest the pin it serves",
        )
    ]


def test_the_smallest_capacitor_nearest_the_pin_is_in_order(library: SymbolLibrary) -> None:
    sheet = _caps_on_the_output(library, _output_caps("47u", "100n"), near="C4", far="C3")
    assert _rules(sheet.lint(), "decoupling-order") == []


def test_capacitors_of_equal_or_unreadable_value_are_in_any_order(library: SymbolLibrary) -> None:
    assert (
        _rules(
            _caps_on_the_output(library, _output_caps("100n", "100n"), near="C3", far="C4").lint(), "decoupling-order"
        )
        == []
    )
    assert (
        _rules(
            _caps_on_the_output(library, _output_caps("bulk", "100n"), near="C3", far="C4").lint(), "decoupling-order"
        )
        == []
    )


def test_a_capacitor_between_two_signals_is_no_decoupling(library: SymbolLibrary) -> None:
    sheet = _sheet(library, make_netlist({"C1": ("Device:C", "1n")}, {"A": {("C1", "1")}, "B": {("C1", "2")}}))
    sheet.place("C1", (25.4, 25.4))
    assert _rules(sheet.lint(), "decoupling-distance") == []


# --- crossings --------------------------------------------------------------------------------


def test_crossings_are_counted_with_their_positions(library: SymbolLibrary) -> None:
    sheet = _sheet(library)
    sheet.wire((12.7, 25.4), (63.5, 25.4))
    sheet.wire((25.4, 12.7), (25.4, 38.1))
    sheet.wire((50.8, 12.7), (50.8, 38.1))
    sheet.wire((38.1, 25.4), (38.1, 38.1))  # a tee, not a crossing
    found = _rules(sheet.lint(), "crossings")
    assert [(f.severity, f.at) for f in found] == [("info", (25.4, 25.4)), ("info", (50.8, 25.4))]
    assert found[0].message.endswith("(crossing 1 of 2 on this sheet)")


# --- flow-direction ---------------------------------------------------------------------------


def _inverters() -> Netlist:
    return make_netlist(
        {"U2": ("74xx:74LS04", "74LS04"), "U3": ("74xx:74LS04", "74LS04")},
        {"N": {("U2", "2"), ("U3", "1")}},  # U2's output Y drives U3's input A
    )


def test_an_output_right_of_the_input_it_drives_is_reported(library: SymbolLibrary) -> None:
    sheet = _sheet(library, _inverters())
    u2 = sheet.place("U2", (101.6, 50.8))
    sheet.place("U3", (50.8, 50.8))
    found = _rules(sheet.lint(), "flow-direction")
    assert [(f.severity, f.at) for f in found] == [("info", u2["2"])]
    assert found[0].message == "U2.2 (output) drives U3.1 (input) on N from its right"


def test_an_output_left_of_its_input_flows_the_right_way(library: SymbolLibrary) -> None:
    sheet = _sheet(library, _inverters())
    sheet.place("U2", (50.8, 50.8))
    sheet.place("U3", (101.6, 50.8))
    assert _rules(sheet.lint(), "flow-direction") == []


# --- net-name-case and hierarchical-label-once ------------------------------------------------


def test_net_names_differing_only_by_case_are_an_error(library: SymbolLibrary) -> None:
    netlist = make_netlist({"R1": ("Device:R", "10k")}, {"SDA": {("R1", "1")}, "sda": {("R1", "2")}})
    found = _rules(_sheet(library, netlist).lint(), "net-name-case")
    assert found == [Finding("net-name-case", "error", "net names SDA and sda differ only by case")]


def test_a_label_differing_from_a_net_only_by_case_is_an_error(library: SymbolLibrary) -> None:
    netlist = make_netlist({"R1": ("Device:R", "10k")}, {"VIN": {("R1", "1")}})
    sheet = _sheet(library, netlist)
    sheet.wire((25.4, 25.4), (38.1, 25.4))
    sheet.label("Vin", (25.4, 25.4))
    assert [f.message for f in _rules(sheet.lint(), "net-name-case")] == ["net names VIN and Vin differ only by case"]


def test_a_hierarchical_label_nothing_else_names_is_a_warning(library: SymbolLibrary) -> None:
    sheet = _sheet(library)
    sheet.wire((25.4, 25.4), (38.1, 25.4))
    sheet.hierarchical_label("ALONE", (25.4, 25.4))
    found = _rules(sheet.lint(), "hierarchical-label-once")
    assert [(f.severity, f.at) for f in found] == [("warning", (25.4, 25.4))]


def test_a_hierarchical_label_with_its_sheet_pin_is_used_twice(library: SymbolLibrary) -> None:
    netlist = make_netlist({"R1": ("Device:R", "10k")}, {"VIN": {("R1", "1")}, "GND": {("R1", "2")}})
    design = Schematic(netlist, library, project="lintdesign")
    child = design.new_sheet(title="Child")
    r1 = child.place("R1", (25.4, 25.4))
    child.hierarchical_label("VIN", r1["1"])
    child.power("GND", r1["2"])
    design.add_sheet(child, name="child", file="child.kicad_sch", at=(25.4, 25.4))
    assert [f for f in design.lint() if f.rule == "hierarchical-label-once"] == []


def test_a_root_wire_across_a_sheet_symbol_is_reported_and_one_ending_at_its_pin_is_not(library: SymbolLibrary) -> None:
    netlist = make_netlist({"R1": ("Device:R", "10k")}, {"VIN": {("R1", "1")}, "GND": {("R1", "2")}})
    design = Schematic(netlist, library, project="lintbox")
    child = design.new_sheet(title="Child")
    r1 = child.place("R1", (25.4, 25.4))
    child.hierarchical_label("VIN", r1["1"])
    child.power("GND", r1["2"])
    box = design.add_sheet(child, name="child", file="child.kicad_sch", at=(50.8, 50.8))
    pin = box["VIN"]
    design.root.wire(pin, (pin[0] - 12.7, pin[1]))  # leaves the box outward: fine
    design.root.wire((38.1, 55.88), (101.6, 55.88))  # straight across the box
    found = [f.message for f in design.lint() if f.rule == "wire-through-body"]
    assert found == ["root sheet: the wire (38.1, 55.88)-(101.6, 55.88) runs through the sheet symbol child"]


# --- the design -------------------------------------------------------------------------------


def test_a_design_prefixes_each_finding_with_its_sheet(library: SymbolLibrary) -> None:
    netlist = make_netlist({"R1": ("Device:R", "10k")}, {"VIN": {("R1", "1")}, "GND": {("R1", "2")}, "gnd": set()})
    design = Schematic(netlist, library, project="lintprefix")
    child = design.new_sheet(title="Child")
    r1 = child.place("R1", (25.4, 25.4))
    child.hierarchical_label("VIN", r1["1"], rotation=90)
    child.power("GND", r1["2"], rotation=90)
    box = design.add_sheet(child, name="child", file="child.kicad_sch", at=(50.8, 50.8))
    design.root.wire(box["VIN"], (38.1, 53.34))
    design.root.label("VIN", (38.1, 53.34), rotation=270)
    messages = sorted(f.message.split(":", 1)[0] + ":" + f.rule for f in design.lint())
    assert messages == [
        "design:net-name-case",
        "root sheet:text-not-level",
        "sheet child:label-needs-wire",  # the label and the power symbol sit right on R1's pins
        "sheet child:label-needs-wire",
        "sheet child:power-orientation",
        "sheet child:text-not-level",
    ]
