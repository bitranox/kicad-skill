"""Cooling copper for heat parts: tab, side, box, thermal vias, solid pad, and rule 17's estimate."""

from __future__ import annotations

import pytest
from role_fixtures import board, pad, part

from kicad_skill.domain.pcb.cooling import (
    CoolingRules,
    cooling_layout,
    cooling_zones,
    keepout_items,
    solid_pad,
    thermal_resistance,
    via_items,
)
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.polygon import Box
from kicad_skill.domain.pcb.zones import insert_items


def regulator(x: float, y: float, angle: float = 0.0) -> str:
    """A DPAK-like regulator: a 6 x 6 mm tab pad 2 on GND above, pins 1 (VIN) and 3 (OUT) below it."""
    pads = " ".join(
        (
            pad("2", 0, -2, "GND", w=6, h=6),
            pad("1", -2.3, 3.5, "VIN", w=1, h=1.5),
            pad("3", 2.3, 3.5, "OUT", w=1, h=1.5),
        )
    )
    return (
        f'\t(footprint "Package_TO_SOT_SMD:TO-252-2" (layer "F.Cu") (at {x} {y} {angle:g})'
        f' (property "Reference" "U1" (at 0 -6 0) (layer "F.Fab")) (attr smd)'
        f' (fp_rect (start -3.5 -5.5) (end 3.5 4.5) (layer "F.CrtYd")) {pads})'
    )


def test_the_box_grows_from_the_tab_away_from_the_pins_up_to_the_target() -> None:
    (cooling,) = cooling_layout(read_board(board(regulator(25, 20))), ["U1"])
    assert cooling.tab_pad == "2"
    assert cooling.net == "GND"
    tab = Box(22, 15, 28, 21)
    assert cooling.box.y1 == pytest.approx(tab.y1)  # never back over the pins
    assert cooling.box.y0 < tab.y0
    assert cooling.area >= CoolingRules().target_area - 1e-6


def test_turned_half_a_turn_the_box_grows_the_other_way() -> None:
    (cooling,) = cooling_layout(read_board(board(regulator(25, 20, 180))), ["U1"])
    assert cooling.box.y0 == pytest.approx(19.0)  # the tab's edge nearest the pins, now above
    assert cooling.box.y1 > 25.0


def test_the_box_keeps_the_clearance_from_another_nets_pad() -> None:
    neighbour = part("R1", 25, 10, pad("1", 0, 0, "SIG"))
    (cooling,) = cooling_layout(read_board(board(regulator(25, 20), neighbour)), ["U1"])
    assert cooling.box.y0 >= 10.5 + CoolingRules().clearance - 1e-6


def test_a_pad_of_the_tabs_net_does_not_stop_the_box() -> None:
    same = part("R1", 25, 10, pad("1", 0, 0, "GND"))
    (alone,) = cooling_layout(read_board(board(regulator(25, 20))), ["U1"])
    (beside,) = cooling_layout(read_board(board(regulator(25, 20), same)), ["U1"])
    assert beside.box == alone.box


def test_the_box_stops_short_of_an_electrolytic_even_one_on_the_tabs_net() -> None:
    # rule 18: heat reaches an electrolytic through the copper, so none of the cooling copper runs under or to it
    body = '(fp_rect (start -3.4 -3.4) (end 3.4 3.4) (layer "F.CrtYd"))'
    pads = f"{pad('1', 0, -2.5, 'VIN')} {pad('2', 0, 2.5, 'GND')} {body}"
    elec = part("C1", 25, 6, pads, fp_id="Capacitor_SMD:CP_Elec_6.3x7.7")
    (cooling,) = cooling_layout(read_board(board(regulator(25, 20), elec)), ["U1"])
    assert cooling.box.y0 >= 6 + 3.4 + CoolingRules().clearance - 1e-6
    ceramic = part("C1", 25, 6, pads, fp_id="Capacitor_SMD:C_1206_3216Metric")
    (under,) = cooling_layout(read_board(board(regulator(25, 20), ceramic)), ["U1"])
    assert under.box.y0 < 6 + 3.4  # a ceramic part's body may sit over the copper; only its foreign pads stop it


def test_thermal_vias_sit_in_and_around_the_tab_and_clear_of_the_pins() -> None:
    (cooling,) = cooling_layout(read_board(board(regulator(25, 20))), ["U1"])
    rules = CoolingRules()
    assert any(Box(22, 15, 28, 21).contains(v) for v in cooling.vias)
    assert all(cooling.box.contains(v) for v in cooling.vias)
    reach = Box(22 - rules.via_reach, 15 - rules.via_reach, 28 + rules.via_reach, 21 + rules.via_reach)
    assert all(reach.contains(v, margin=1e-6) for v in cooling.vias)
    pins = [Box(22.2, 22.75, 23.2, 24.25), Box(26.8, 22.75, 27.8, 24.25)]
    keep = rules.clearance + rules.via_size / 2
    assert all(not pin.contains(v, margin=keep - 1e-6) for v in cooling.vias for pin in pins)


def test_a_footprint_with_its_own_plated_holes_on_the_tab_net_gets_no_vias() -> None:
    holes = " ".join(
        f'(pad "2" thru_hole circle (at {x} -2) (size 0.8 0.8) (drill 0.4) (layers "*.Cu") (net "GND"))'
        for x in (-1, 1)
    )
    text = board(regulator(25, 20)).replace('(net "GND"))', '(net "GND")) ' + holes, 1)
    (cooling,) = cooling_layout(read_board(text), ["U1"])
    assert cooling.vias == ()


def test_the_copper_items_read_back_as_two_solid_zones_a_keep_out_and_vias() -> None:
    (cooling,) = cooling_layout(read_board(board(regulator(25, 20))), ["U1"])
    text = insert_items(
        board(regulator(25, 20)), [*keepout_items([cooling]), *via_items([cooling]), *cooling_zones([cooling])]
    )
    geo = read_board(text)
    keepout, *zones = geo.zones
    assert keepout.keepout == ("tracks",)
    assert [(z.net, z.layers) for z in zones] == [("GND", ("F.Cu",)), ("GND", ("B.Cu",))]
    assert text.count("(connect_pads yes") == 2
    assert len(geo.vias) == len(cooling.vias)
    assert {v.net for v in geo.vias} == {"GND"}


def test_solid_pad_adds_or_replaces_the_zone_connection() -> None:
    text = board(regulator(25, 20))
    once = solid_pad(text, "U1", "2")
    assert once.count("(zone_connect 2)") == 1
    assert solid_pad(once, "U1", "2") == once
    assert solid_pad(once.replace("(zone_connect 2)", "(zone_connect 1)"), "U1", "2") == once
    assert solid_pad(text, "U9", "2") == text


def test_solid_pad_joins_every_pad_that_carries_the_number() -> None:
    hole = '(pad "2" thru_hole circle (at 1 -2) (size 0.8 0.8) (drill 0.4) (layers "*.Cu") (net "GND"))'
    text = board(regulator(25, 20)).replace('(net "GND"))', '(net "GND")) ' + hole, 1)
    joined = solid_pad(text, "U1", "2")
    assert joined.count("(zone_connect 2)") == 2
    assert joined.count("(zone_connect") == 2


@pytest.mark.parametrize(
    ("area", "expected"), [(0.0, 103.0), (97.0, 81.5), (194.0, 60.0), (645.0, 47.0), (2000.0, 47.0)]
)
def test_rule_17s_table_for_a_to_252(area: float, expected: float) -> None:
    assert thermal_resistance("Package_TO_SOT_SMD:TO-252-2", area) == pytest.approx(expected)


def test_between_tabled_areas_the_estimate_follows_the_logarithm() -> None:
    middle = (194.0 * 645.0) ** 0.5
    assert thermal_resistance("TO-252-2", middle) == pytest.approx((60.0 + 47.0) / 2)


def test_a_package_without_a_table_gets_no_estimate() -> None:
    assert thermal_resistance("Package_TO_THT:TO-220-3_Vertical", 300.0) is None
