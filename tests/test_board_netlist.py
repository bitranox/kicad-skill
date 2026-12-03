"""The board's own netlist, read from the nets its pads carry, without KiCad."""

from __future__ import annotations

import pytest

from kicad_skill.check import BoardFileError
from kicad_skill.domain.board import board_netlist

BOARD = """(kicad_pcb
  (footprint "Resistor_THT:R" (property "Reference" "R1") (property "Value" "10k")
    (pad "1" thru_hole circle (net "VIN")) (pad "2" thru_hole circle (net "OUT")))
  (footprint "Capacitor_THT:C" (property "Reference" "C1") (property "Value" "100n")
    (pad "1" thru_hole circle (net 3 "OUT")) (pad "2" thru_hole circle (net 4 "GND")))
  (footprint "MountingHole:M3" (property "Reference" "H1") (pad "" np_thru_hole circle))
  (footprint "TO220" (property "Reference" "U1")
    (pad "2" thru_hole rect (net "GND")) (pad "2" smd rect (net "GND")) (pad "3" smd rect)))
"""


def test_pads_are_grouped_by_the_net_they_carry_in_both_net_spellings() -> None:
    netlist = board_netlist(BOARD)
    assert netlist.nets["OUT"] == frozenset({("R1", "2"), ("C1", "1")})
    assert netlist.nets["GND"] == frozenset({("C1", "2"), ("U1", "2")})
    assert netlist.nets["VIN"] == frozenset({("R1", "1")})


def test_every_referenced_footprint_is_a_part_with_its_value_and_footprint() -> None:
    parts = board_netlist(BOARD).parts
    assert sorted(parts) == ["C1", "H1", "R1", "U1"]
    assert (parts["R1"].value, parts["R1"].footprint) == ("10k", "Resistor_THT:R")
    assert parts["H1"].pins == {}
    assert parts["U1"].pins == {"2": "GND"}


def test_a_footprint_without_a_reference_is_left_out() -> None:
    assert board_netlist('(kicad_pcb (footprint "X" (pad "1" smd (net "A"))))').parts == {}


def test_a_truncated_board_is_refused() -> None:
    with pytest.raises(BoardFileError):
        board_netlist('(kicad_pcb (footprint "X"')
