"""Reading parts and nets from a KiCad netlist."""

from __future__ import annotations

from kicad_skill.schematic import parse_netlist

NET = """(export (version "E")
  (components
    (comp (ref "R1") (value "10k") (footprint "Resistor_SMD:R_0603")
      (libsource (lib "Device") (part "R") (description "Resistor")))
    (comp (ref "C1") (value "100n") (footprint "Capacitor_SMD:C_0603")
      (fields (field (name "Footprint") "Capacitor_SMD:C_0603") (field (name "Datasheet"))
        (field (name "LCSC") "C14663"))
      (libsource (lib "Device") (part "C"))))
  (nets
    (net (code "1") (name "VIN") (node (ref "R1") (pin "1")))
    (net (code "2") (name "N$1") (node (ref "R1") (pin "2") (pintype "passive")) (node (ref "C1") (pin "1")))
    (net (code "3") (name "GND") (node (ref "C1") (pin "2")))))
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
