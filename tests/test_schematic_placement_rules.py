"""The rules behind the placement helpers: boxes, grid snapping, orientation choice, field sides, chain planning."""

from __future__ import annotations

from dataclasses import astuple

import pytest
from kicad_fixtures import make_netlist

from kicad_skill.domain.schematic.placement_nets import Link, Step, hang, plan_chain, plan_column, step_down
from kicad_skill.domain.schematic.placement_shapes import (
    Box,
    Facing,
    choose_orientation,
    fields_for,
    pin_facings,
    snap_up,
    text_box,
)
from kicad_skill.domain.schematic.values import capacitance
from kicad_skill.schematic import LibPin, LibSymbol, Netlist, Orientation

pytestmark = pytest.mark.os_agnostic


def _two_pin(name: str = "T:Two") -> LibSymbol:
    """A lying two-pin symbol: pin 1 left, pin 2 right, like a diode (cathode 1)."""
    pins = (LibPin("1", "K", 1, (-3.81, 0.0)), LibPin("2", "A", 1, (3.81, 0.0)))
    return LibSymbol(name, pins, 1, (-3.81, -1.27, 3.81, 1.27), {}, is_power=False, definition=[])


def _regulator() -> LibSymbol:
    pins = (LibPin("1", "IN", 1, (-7.62, 0.0)), LibPin("2", "GND", 1, (0.0, -7.62)), LibPin("3", "OUT", 1, (7.62, 0.0)))
    return LibSymbol("T:Reg", pins, 1, (-7.62, -7.62, 7.62, 1.905), {}, is_power=False, definition=[])


def _connector() -> LibSymbol:
    """Two pins on the left edge, pin 1 above pin 2, like Connector_Generic:Conn_01x02."""
    pins = (LibPin("1", "Pin_1", 1, (-5.08, 0.0)), LibPin("2", "Pin_2", 1, (-5.08, -2.54)))
    return LibSymbol("T:Conn", pins, 1, (-5.08, -3.81, 1.27, 1.27), {}, is_power=False, definition=[])


def test_boxes_that_share_area_overlap_and_boxes_that_touch_do_not() -> None:
    a = Box(0.0, 0.0, 2.0, 2.0)
    assert a.overlaps(Box(1.0, 1.0, 3.0, 3.0))
    assert not a.overlaps(Box(2.0, 0.0, 4.0, 2.0))
    assert not a.overlaps(Box(0.0, 2.0, 2.0, 4.0))
    assert a.union(Box(5.0, -1.0, 6.0, 0.5)) == Box(0.0, -1.0, 6.0, 2.0)
    assert a.moved(1.0, -1.0) == Box(1.0, -1.0, 3.0, 1.0)


@pytest.mark.parametrize(
    ("value", "snapped"), [(0.0, 0.0), (1.27, 1.27), (1.28, 2.54), (2.53, 2.54), (-1.0, 0.0), (-1.28, -1.27)]
)
def test_snap_up_goes_to_the_next_grid_point_and_keeps_one_already_on_it(value: float, snapped: float) -> None:
    assert snap_up(value) == pytest.approx(snapped)


@pytest.mark.parametrize(
    ("value", "farads"),
    [("100n", 100e-9), ("4u7", 4.7e-6), ("47u/50V", 47e-6), ("0.1uF", 0.1e-6), ("2n2", 2.2e-9), ("10p", 10e-12)],
)
def test_capacitance_reads_rkm_and_plain_values(value: str, farads: float) -> None:
    assert capacitance(value) == pytest.approx(farads)


@pytest.mark.parametrize("value", ["", "big", "100", "u"])
def test_capacitance_returns_none_for_what_it_cannot_read(value: str) -> None:
    assert capacitance(value) is None


def test_the_micro_sign_reads_as_micro() -> None:
    assert capacitance("10" + chr(0xB5)) == pytest.approx(10e-6)


def test_a_two_pin_part_is_turned_so_the_named_pin_faces_the_named_side() -> None:
    symbol = _two_pin()
    assert choose_orientation(symbol, 1, {"2": "left", "1": "right"}) == Orientation(180)
    up = choose_orientation(symbol, 1, {"1": "up", "2": "down"})
    facings = pin_facings(symbol, 1, (0.0, 0.0), up)
    assert facings["1"][1] == "up"
    assert facings["1"][0][1] < facings["2"][0][1]


def test_a_plain_turn_is_preferred_to_a_mirror_image() -> None:
    assert choose_orientation(_two_pin(), 1, {"1": "left"}) == Orientation(0)


def test_ground_pins_decide_between_orientations_that_satisfy_the_sides() -> None:
    """Pin 1 facing right fits the connector mirrored or turned 180; only the mirror image puts pin 2 below."""
    orient = choose_orientation(_connector(), 1, {"1": "right"}, low=["2"])
    facings = pin_facings(_connector(), 1, (0.0, 0.0), orient)
    assert facings["2"][0][1] > facings["1"][0][1]
    assert orient == Orientation(0, mirror=True)


def test_level_pins_must_end_on_one_line() -> None:
    orient = choose_orientation(_regulator(), 1, {"1": "left", "3": "right"}, level=["1", "3"], low=["2"])
    facings = pin_facings(_regulator(), 1, (0.0, 0.0), orient)
    assert facings["1"][0][1] == facings["3"][0][1]
    assert facings["2"][1] == "down"


def test_an_impossible_wish_is_refused_naming_it() -> None:
    with pytest.raises(ValueError, match=r"T:Reg: no orientation puts pin 1 up, pin 3 up"):
        choose_orientation(_regulator(), 1, {"1": "up", "3": "up"})


@pytest.mark.parametrize(
    ("facings", "box", "side"),
    [
        (["left", "right"], Box(0.0, 0.0, 8.0, 2.0), "auto"),
        (["left", "right"], Box(0.0, 0.0, 2.0, 8.0), "above"),
        (["right", "right"], Box(0.0, 0.0, 6.0, 5.0), "left"),
        (["left"], Box(0.0, 0.0, 6.0, 5.0), "right"),
        (["left", "right", "down"], Box(0.0, 0.0, 8.0, 8.0), "above"),
        (["up", "down"], Box(0.0, 0.0, 2.0, 8.0), "right"),
        (["up", "down", "right"], Box(0.0, 0.0, 8.0, 8.0), "left"),
        (["up", "down", "left", "right"], Box(0.0, 0.0, 8.0, 8.0), "corner"),
        ([], Box(0.0, 0.0, 2.0, 2.0), "above"),
    ],
)
def test_fields_go_to_a_side_the_pins_do_not_use(facings: list[Facing], box: Box, side: str) -> None:
    assert fields_for(facings, box) == side


def test_text_boxes_follow_the_justification() -> None:
    assert astuple(text_box((10.0, 5.0), "left", "AB")) == pytest.approx((10.0, 4.365, 12.54, 5.635))
    assert astuple(text_box((10.0, 5.0), "right", "AB")) == pytest.approx((7.46, 4.365, 10.0, 5.635))
    assert astuple(text_box((10.0, 5.0), "", "AB")) == pytest.approx((8.73, 4.365, 11.27, 5.635))


def _block() -> Netlist:
    """J1 -> F1 -> D1, TVS D2 and C1 on VIN, regulator U1, C2 and R1 + LED D3 on +5V; R9 elsewhere on VIN."""
    return make_netlist(
        {
            "J1": ("Connector_Generic:Conn_01x02", "IN"),
            "F1": ("Device:Polyfuse", "0.5A"),
            "D1": ("Device:D_Schottky", "1N5819"),
            "D2": ("Device:D_Zener", "P6KE30A"),
            "C1": ("Device:C_Polarized", "47u"),
            "U1": ("Regulator_Linear:L7805", "L7805"),
            "C2": ("Device:C", "100n"),
            "R1": ("Device:R", "2k2"),
            "D3": ("Device:LED", "PWR"),
            "R9": ("Device:R", "10k"),
        },
        {
            "VIN_RAW": {("J1", "1"), ("F1", "1")},
            "VIN_FUSED": {("F1", "2"), ("D1", "2")},
            "VIN": {("D1", "1"), ("D2", "1"), ("C1", "1"), ("U1", "1"), ("R9", "1")},
            "+5V": {("U1", "3"), ("C2", "1"), ("R1", "1")},
            "LED": {("R1", "2"), ("D3", "2")},
            "GND": {("J1", "2"), ("D2", "2"), ("C1", "2"), ("U1", "2"), ("C2", "2"), ("D3", "1")},
            "SENSE": {("R9", "2")},
        },
    )


def test_a_chain_is_resolved_into_in_out_and_ground_pins_from_the_netlist() -> None:
    links = plan_chain(_block(), ["J1", "F1", "D1", hang("D2", "C1"), "U1", hang("C2", ("R1", "D3"))], ground="GND")
    assert [link.ref for link in links] == ["J1", "F1", "D1", "U1"]
    assert links[0] == Link("J1", None, "1", "VIN_RAW", ("2",), ())
    assert links[1] == Link("F1", "1", "2", "VIN_FUSED", (), ())
    assert links[2].in_pin == "2"  # the anode faces the source
    assert links[2].out_pin == "1"
    assert links[2].columns == ((Step("D2", "1", "2"),), (Step("C1", "1", "2"),))
    assert links[3] == Link(
        "U1", "1", "3", "+5V", ("2",), ((Step("C2", "1", "2"),), (Step("R1", "1", "2"), Step("D3", "2", "1")))
    )


def test_a_first_part_with_one_free_pin_takes_it_as_its_input() -> None:
    links = plan_chain(_block(), ["F1", "D1"], ground="GND")
    assert links[0].in_pin == "1"


def test_the_last_part_without_columns_keeps_a_lone_output_net() -> None:
    links = plan_chain(_block(), ["D1", "U1"], ground="GND")
    assert links[-1].out_net == "+5V"
    assert links[-1].out_pin == "3"


@pytest.mark.parametrize(
    ("items", "message"),
    [
        ([], "at least one part"),
        ([hang("C1"), "U1"], "starts with a part"),
        (["J1", "D1"], "J1 and D1 share no net besides GND"),
        (["D1", hang("R1")], "D1 and R1 share no net"),
        (["U1", hang("R1")], "column R1 ends on net LED, not on GND"),
    ],
)
def test_a_chain_that_does_not_follow_the_netlist_is_refused(items: list[str], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        plan_chain(_block(), items, ground="GND")


def test_an_unknown_reference_is_refused() -> None:
    with pytest.raises(KeyError, match="X9 is not in the netlist"):
        plan_chain(_block(), ["X9"], ground="GND")


def test_a_column_is_turned_by_the_netlist_not_by_pin_number() -> None:
    assert plan_column(_block(), ["R1", "D3"], top_net="+5V", bottom_net="GND") == (
        Step("R1", "1", "2"),
        Step("D3", "2", "1"),
    )


def test_an_upright_part_needs_exactly_two_connected_pins_and_a_pin_on_the_net() -> None:
    with pytest.raises(ValueError, match="U1 has 3 connected pins"):
        step_down(_block(), "U1", "VIN")
    with pytest.raises(ValueError, match="C2 has no pin on net VIN"):
        step_down(_block(), "C2", "VIN")


def test_hang_takes_references_and_series_of_references() -> None:
    assert hang("C1", ["R1", "D3"]).columns == (("C1",), ("R1", "D3"))
