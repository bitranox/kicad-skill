"""Reading parts and nets from a KiCad netlist."""

from __future__ import annotations

from kicad_skill.schematic import parse_netlist

NET = """(export (version "E")
  (design (source "board.py") (tool "SKiDL (3.0.0)"))
  (components
    (comp (ref "R1") (value "10k") (footprint "Resistor_SMD:R_0603")
      (libsource (lib "Device") (part "R") (description "Resistor")))
    (comp (ref "C1") (value "100n") (footprint "Capacitor_SMD:C_0603")
      (fields (field (name "Footprint") "Capacitor_SMD:C_0603") (field (name "Datasheet"))
        (field (name "LCSC") "C14663"))
      (libsource (lib "Device") (part "C"))
      (sheetpath (names "/power_input1/") (tstamps "/e097af4a-6c7f-5014-a6e4-a6e70e0151af/"))))
  (nets
    (net (code "1") (name "VIN") (node (ref "R1") (pin "1")))
    (net (code "2") (name "N$1") (node (ref "R1") (pin "2") (pinfunction "A") (pintype "passive"))
      (node (ref "C1") (pin "1")))
    (net (code "3") (name "GND") (node (ref "C1") (pin "2") (pintype "POWER-IN")))))
"""


def test_parts_carry_value_footprint_and_library_symbol() -> None:
    part = parse_netlist(NET).parts["R1"]
    assert (part.value, part.footprint, part.lib_id) == ("10k", "Resistor_SMD:R_0603", "Device:R")


def test_parts_carry_their_netlist_fields_and_a_field_without_a_value_is_empty() -> None:
    netlist = parse_netlist(NET)
    assert dict(netlist.parts["C1"].fields) == {
        "Footprint": "Capacitor_SMD:C_0603",
        "Datasheet": "",
        "LCSC": "C14663",
    }
    assert dict(netlist.parts["R1"].fields) == {}


def test_each_pin_knows_its_net_and_each_net_its_pins() -> None:
    netlist = parse_netlist(NET)
    assert dict(netlist.parts["R1"].pins) == {"1": "VIN", "2": "N$1"}
    assert netlist.nets["N$1"] == frozenset({("R1", "2"), ("C1", "1")})
    assert netlist.nets["VIN"] == frozenset({("R1", "1")})


def test_parts_carry_the_sheet_path_their_netlist_gives_them() -> None:
    netlist = parse_netlist(NET)
    assert netlist.parts["C1"].sheetpath == "/power_input1/"
    assert netlist.parts["R1"].sheetpath == ""


def test_parts_carry_the_pin_types_their_netlist_gives_and_none_for_a_pin_without_one() -> None:
    netlist = parse_netlist(NET)
    assert dict(netlist.parts["C1"].pin_types) == {"2": "POWER-IN"}
    assert dict(netlist.parts["R1"].pin_types) == {"2": "passive"}


def test_the_netlist_names_the_tool_that_wrote_it() -> None:
    assert parse_netlist(NET).tool == "SKiDL (3.0.0)"
    assert parse_netlist(NET.replace('(design (source "board.py") (tool "SKiDL (3.0.0)"))', "")).tool == ""
