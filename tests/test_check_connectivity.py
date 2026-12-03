"""Two netlists match when the same pins are joined, whatever the nets are called."""

from __future__ import annotations

from typing import TYPE_CHECKING

from kicad_fixtures import make_netlist

from kicad_skill.check import connectivity_diff, pin_groups

if TYPE_CHECKING:
    from kicad_skill.schematic import Netlist, PinRef

PARTS = {"R1": ("Device:R", "10k"), "C1": ("Device:C", "100n"), "U1": ("X:U", "U")}


def _netlist(nets: dict[str, set[PinRef]]) -> Netlist:
    return make_netlist(PARTS, nets)


BOARD = _netlist(
    {"VIN": {("R1", "1"), ("C1", "1"), ("U1", "1")}, "GND": {("R1", "2"), ("C1", "2")}, "X": {("U1", "2")}}
)


def test_pin_groups_are_the_multi_pin_nets() -> None:
    assert pin_groups(BOARD) == {
        frozenset({("R1", "1"), ("C1", "1"), ("U1", "1")}),
        frozenset({("R1", "2"), ("C1", "2")}),
    }


def test_renamed_nets_with_the_same_pins_match() -> None:
    renamed = _netlist(
        {"N$1": {("R1", "1"), ("C1", "1"), ("U1", "1")}, "N$2": {("R1", "2"), ("C1", "2")}, "Y": {("U1", "2")}}
    )
    diff = connectivity_diff(BOARD, renamed)
    assert (diff.only_in_a, diff.only_in_b, diff.matches) == (frozenset(), frozenset(), True)


def test_two_shorted_nets_show_on_both_sides() -> None:
    shorted = _netlist({"VIN": {("R1", "1"), ("R1", "2"), ("C1", "1"), ("C1", "2"), ("U1", "1")}, "X": {("U1", "2")}})
    diff = connectivity_diff(BOARD, shorted)
    assert diff.only_in_a == pin_groups(BOARD)
    assert diff.only_in_b == {frozenset({("R1", "1"), ("R1", "2"), ("C1", "1"), ("C1", "2"), ("U1", "1")})}
    assert not diff.matches


def test_a_pin_left_unconnected_is_a_difference() -> None:
    loose = _netlist(
        {"VIN": {("R1", "1"), ("C1", "1")}, "GND": {("R1", "2"), ("C1", "2")}, "Z": {("U1", "1")}, "X": {("U1", "2")}}
    )
    diff = connectivity_diff(BOARD, loose)
    assert diff.only_in_a == {frozenset({("R1", "1"), ("C1", "1"), ("U1", "1")})}
    assert diff.only_in_b == {frozenset({("R1", "1"), ("C1", "1")})}


def test_only_one_side_differing_is_still_no_match() -> None:
    extra = _netlist(
        {
            "VIN": {("R1", "1"), ("C1", "1"), ("U1", "1")},
            "GND": {("R1", "2"), ("C1", "2")},
            "X": {("U1", "2"), ("U1", "3")},
        }
    )
    diff = connectivity_diff(BOARD, extra)
    assert (diff.only_in_a, len(diff.only_in_b), diff.matches) == (frozenset(), 1, False)
