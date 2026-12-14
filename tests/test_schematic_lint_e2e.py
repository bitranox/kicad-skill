"""End to end: a sheet drawn badly on purpose yields exactly the findings it was built for; a tidy one yields none."""

from __future__ import annotations

from typing import TYPE_CHECKING

from kicad_fixtures import make_netlist, needs_library

from kicad_skill.schematic import RULES, Netlist, Sheet

if TYPE_CHECKING:
    from kicad_skill.schematic import SymbolLibrary

pytestmark = needs_library


def _netlist() -> Netlist:
    return make_netlist(
        {
            "U1": ("Regulator_Linear:L7805", "L7805"),
            "C1": ("Device:C", "100n"),
            "U2": ("74xx:74LS04", "74LS04"),
            "U3": ("74xx:74LS04", "74LS04"),
            "R1": ("Device:R", "10k"),
            "R2": ("Device:R", "10k"),
            "R3": ("Device:R", "1k"),
            "C2": ("Device:C_Polarized", "47u"),
            "C3": ("Device:C", "100n"),
            "R4": ("Device:R", "1k"),
            "R5": ("Device:R", "1k"),
            "R6": ("Device:R", "1k"),
            "R7": ("Device:R", "1k"),
            "R9": ("Device:R", "1k"),
        },
        {
            "VIN": {("U1", "1"), ("C1", "1")},
            "GND": {("U1", "2"), ("C1", "2")},
            "+5V": {("U1", "3"), ("C2", "1"), ("C3", "1")},
            "GND2": {("C2", "2"), ("C3", "2")},
            "N": {("U2", "2"), ("U3", "1")},
            "SDA": {("R1", "1")},
            "sda": {("R1", "2")},  # differs from SDA only by case
        },
    )


def _ugly(library: SymbolLibrary) -> Sheet:
    """Each block breaks one rule, far enough from the others not to break a second."""
    sheet = Sheet(_netlist(), library, project="ugly")
    sheet.place("U1", (50.8, 50.8))
    sheet.place("C1", (152.4, 50.8))  # decouples U1's input from 100 mm away
    sheet.place("U2", (101.6, 101.6))  # its output drives U3's input, which sits to its left
    sheet.place("U3", (50.8, 101.6))
    sheet.place("R2", (203.2, 50.8))
    sheet.wire((198.12, 50.8), (208.28, 50.8))  # straight through R2's body
    for end in ((198.12, 101.6), (208.28, 101.6), (203.2, 96.52), (203.2, 106.68)):
        sheet.wire((203.2, 101.6), end)
    sheet.wire((203.2, 101.6), (213.36, 96.52))  # a fifth: its first leg ends at the point too
    sheet.wire((195.58, 152.4), (210.82, 152.4))
    sheet.wire((203.2, 144.78), (203.2, 160.02))  # crosses the wire above
    sheet.place("R3", (152.4, 152.4), fields="right")
    sheet.wire((156.21, 144.78), (156.21, 160.02))  # through both of R3's texts
    sheet.power("+5V", (101.6, 152.4), rotation=180)  # a supply pointing down
    sheet.wire((50.8, 152.4), (50.8, 165.1))
    sheet.label("SDA", (50.8, 158.75), rotation=90)  # on the middle of a wire, reading upwards
    sheet.wire((25.4, 190.5), (38.1, 190.5))
    sheet.hierarchical_label("ALONE", (25.4, 190.5))  # no sheet pin or other label has this name
    c2 = sheet.place("C2", (63.5, 57.15))  # the bulk capacitor nearest U1's output
    c3 = sheet.place("C3", (76.2, 57.15))
    sheet.wire((58.42, 50.8), (76.2, 50.8), c3["1"])
    sheet.wire((63.5, 50.8), c2["1"])  # each capacitor on its own drop from the line
    sheet.place("R4", (254.0, 50.8))
    sheet.place("R5", (254.0, 58.42))  # its upper pin on R4's lower pin, no wire between
    tee = (254.0, 101.6)
    for end in ((264.16, 101.6), (254.0, 96.52), (254.0, 106.68)):
        sheet.wire(tee, end)
    sheet.label("TEE", tee, rotation=180)  # on the junction, not on a wire of its own
    sheet.wire((127.0, 190.5), (152.4, 190.5))
    sheet.wire((139.7, 190.5), (139.7, 185.42))
    sheet.label("STUB", (139.7, 185.42))  # on a stub off the line, not on the line
    for y, name in ((152.4, "UPPER"), (154.94, "LOWER")):  # header pins one pin apart, joined by name
        sheet.wire((254.0, y), (259.08, y))
        sheet.label(name, (254.0, y), rotation=180)  # LOWER's text rises toward UPPER's line
    sheet.place("R6", (101.6, 228.6), fields="right")
    sheet.place("R7", (107.95, 228.6), fields="right")  # its body nearer R6's texts than R6's own
    sheet.place("R9", (153.67, 228.6))
    sheet.wire((139.7, 228.6), (149.86, 228.6))
    sheet.power("+5V", (149.86, 228.6))  # its graphic 2.03 mm from R9's body
    sheet.frame((20.32, 12.7), (30.48, 20.32), "Top")  # 0.7 mm below A4's border, far above the title block
    return sheet


def test_an_ugly_sheet_yields_exactly_the_findings_it_was_built_for(library: SymbolLibrary) -> None:
    found = sorted((f.rule, f.severity, f.at) for f in _ugly(library).lint())
    assert found == sorted(
        [
            ("crowded-junction", "error", (203.2, 101.6)),
            ("pin-needs-wire", "warning", (254.0, 54.61)),
            ("label-needs-wire", "warning", (254.0, 101.6)),
            ("label-on-stub", "warning", (139.7, 185.42)),
            ("label-spacing", "warning", (254.0, 154.94)),
            ("wire-through-body", "error", (203.2, 50.8)),
            ("text-overlap", "warning", (154.686, 151.13)),
            ("text-overlap", "warning", (154.686, 153.67)),
            ("power-orientation", "warning", (101.6, 152.4)),
            ("text-not-level", "warning", (50.8, 158.75)),
            ("label-anchor", "warning", (50.8, 158.75)),
            ("decoupling-distance", "warning", (152.4, 46.99)),
            ("decoupling-order", "warning", (63.5, 53.34)),
            ("crossings", "info", (203.2, 152.4)),
            ("flow-direction", "info", (109.22, 101.6)),
            ("net-name-case", "error", None),
            ("hierarchical-label-once", "warning", (25.4, 190.5)),
            ("field-distance", "warning", (103.886, 227.33)),
            ("field-distance", "warning", (103.886, 229.87)),
            ("power-near-body", "warning", (149.86, 228.6)),
            ("frame-margin", "warning", (148.5, 12.7)),
        ]
    )


def test_the_ugly_sheet_breaks_every_rule(library: SymbolLibrary) -> None:
    assert {f.rule for f in _ugly(library).lint()} == set(RULES)


def _tidy(library: SymbolLibrary) -> Sheet:
    """A regulator with its input capacitor beside the input pin: wired, level, upright, uncrossed."""
    netlist = make_netlist(
        {"U1": ("Regulator_Linear:L7805", "L7805"), "C1": ("Device:C", "100n")},
        {"VIN": {("U1", "1"), ("C1", "1")}, "GND": {("U1", "2"), ("C1", "2")}, "+5V": {("U1", "3")}},
    )
    sheet = Sheet(netlist, library, project="tidy")
    u1 = sheet.place("U1", (76.2, 63.5), fields="right")
    c1 = sheet.place("C1", (63.5, 69.85))
    sheet.wire(u1["IN"], (58.42, 63.5))
    sheet.label("VIN", (58.42, 63.5), rotation=180)
    sheet.wire(c1["1"], (63.5, 63.5))  # a tee on the input wire
    for pin in (c1["2"], u1["GND"]):
        sheet.wire(pin, (pin[0], 78.74))
        sheet.power("GND", (pin[0], 78.74))
    sheet.wire(u1["OUT"], (93.98, 63.5))
    sheet.power("+5V", (93.98, 63.5))
    return sheet


def test_a_tidy_sheet_has_no_problem_and_no_finding(library: SymbolLibrary) -> None:
    sheet = _tidy(library)
    assert sheet.problems() == []
    assert sheet.lint() == []
