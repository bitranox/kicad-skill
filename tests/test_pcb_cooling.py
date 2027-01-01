"""Cooling copper for heat parts: tab, side, box, thermal vias, solid pad, and rule 17's estimate."""

from __future__ import annotations

from dataclasses import replace
from itertools import combinations
from math import dist
from typing import TYPE_CHECKING

import pytest
from role_fixtures import board, pad, part

from kicad_skill.domain.pcb.cooling import (
    CoolingRules,
    cooling_layout,
    cooling_rules,
    cooling_zones,
    keepout_items,
    solid_pad,
    thermal_resistance,
    via_items,
)
from kicad_skill.domain.pcb.cut_out_cooling import netless_vias_off
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.polygon import Box, Point
from kicad_skill.domain.pcb.zones import insert_items

if TYPE_CHECKING:
    from collections.abc import Iterable

#: The tab pad of :func:`regulator` at ``(25, 20)``.
_TAB = Box(22, 15, 28, 21)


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


def _nearest(points: Iterable[Point]) -> float:
    return min(dist((a.x, a.y), (b.x, b.y)) for a, b in combinations(points, 2))


def _on_raster(point: Point, *, shift: float) -> bool:
    """On the 1.2 mm raster through the tab's centre ``(25, 18)``, moved by ``shift`` in both axes."""
    steps = ((point.x - 25 - shift) / 1.2, (point.y - 18 - shift) / 1.2)
    return all(abs(step - round(step)) < 1e-3 for step in steps)


def test_beside_the_tab_a_second_raster_stands_half_a_step_off_and_the_tab_keeps_its_own() -> None:
    (cooling,) = cooling_layout(read_board(board(regulator(25, 20))), ["U1"])
    first = [v for v in cooling.vias if _on_raster(v, shift=0)]
    second = [v for v in cooling.vias if _on_raster(v, shift=0.6)]
    in_the_tab = [v for v in cooling.vias if _TAB.contains(v)]
    assert (len(in_the_tab), len(first), len(second), len(cooling.vias)) == (25, 63, 40, 103)
    assert set(in_the_tab) <= set(first)
    assert _nearest(cooling.vias) == pytest.approx(0.6 * 2**0.5)


def test_a_via_of_the_second_raster_keeps_room_to_every_pad_its_solder_could_run_from() -> None:
    joined = part("C1", 25, 13.45, pad("1", 0, 0, "GND"))  # its edge is 0.35 mm from two places
    (cooling,) = cooling_layout(read_board(board(regulator(25, 20), joined)), ["U1"])
    rules = CoolingRules()
    room = rules.via_size / 2 + rules.pad_room
    second = [v for v in cooling.vias if _on_raster(v, shift=0.6)]
    assert second
    for solder in (_TAB, Box(24.5, 12.95, 25.5, 13.95)):
        assert not [v for v in second if solder.contains(v, margin=room - 1e-6)]


@pytest.mark.parametrize(("gap", "count"), [(0.5, 103), (0.7, 63), (0.9, 63), (0.95, 32)])
def test_a_larger_hole_to_hole_rule_gives_fewer_vias_never_two_too_near(gap: float, count: int) -> None:
    rules = CoolingRules(hole_to_hole=gap)
    (cooling,) = cooling_layout(read_board(board(regulator(25, 20))), ["U1"], rules)
    assert _nearest(cooling.vias) >= rules.via_drill + gap - 1e-6
    assert len(cooling.vias) == count


def test_two_heat_parts_side_by_side_keep_the_hole_distance_between_their_vias() -> None:
    twin = regulator(32.7, 20).replace('"U1"', '"U2"')
    both = cooling_layout(read_board(board(regulator(25, 20), twin)), ["U1", "U2"])
    assert all(cooling.vias for cooling in both)
    assert _nearest([v for cooling in both for v in cooling.vias]) >= 0.55 - 1e-6


@pytest.mark.parametrize("net", ["GND", ""])
def test_a_thermal_via_keeps_the_hole_distance_to_a_pads_hole(net: str) -> None:
    named = f' (net "{net}")' if net else ""
    kind = "thru_hole" if net else "np_thru_hole"
    drilled = f'(pad "1" {kind} circle (at 0 0) (size 0.8 0.8) (drill 0.8) (layers "*.Cu"){named})'
    text = board(regulator(25, 20), part("H1", 25.1, 13.3, drilled))
    (cooling,) = cooling_layout(read_board(text), ["U1"], CoolingRules(hole_to_hole=0.9))
    assert cooling.vias
    assert min(dist((v.x, v.y), (25.1, 13.3)) for v in cooling.vias) >= 0.4 + 0.15 + 0.9 - 1e-6


def test_the_vias_are_written_as_near_as_they_were_judged() -> None:
    far = board(regulator(125.1234, 120.5678)).replace("(end 50 40)", "(end 250 240)")
    rules = CoolingRules(hole_to_hole=0.9)
    (cooling,) = cooling_layout(read_board(far), ["U1"], rules)
    written = read_board(insert_items(far, via_items([cooling]))).vias
    assert len(written) == 63
    assert _nearest(via.position for via in written) >= 1.2 - 1e-6
    assert {via.position for via in written} == set(cooling.vias)


def test_a_tab_centre_between_two_written_places_costs_no_via() -> None:
    """Rounded one by one, two neighbours of such a raster could stand a written step nearer than the pitch."""
    rules = CoolingRules(hole_to_hole=0.9)
    (cooling,) = cooling_layout(read_board(board(regulator(25.00015, 20.00015))), ["U1"], rules)
    assert len(cooling.vias) == 63


def test_only_the_thermal_vias_a_cut_out_holds_on_no_net_come_off_it() -> None:
    text = board(regulator(25, 20))
    (cooling,) = cooling_layout(read_board(text), ["U1"])
    held, on_the_net, missing = cooling.vias[:3]
    drawn = via_items([replace(cooling, vias=(held,), net=""), replace(cooling, vias=(on_the_net,))])
    other = '\t(via (at 3 3) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu"))\n'
    laid = replace(cooling, vias=(held, on_the_net, missing))
    bare, (found,) = netless_vias_off(insert_items(text, [*drawn, other]), [laid])
    assert found.vias == (held,)
    assert [(via.position, via.net) for via in read_board(bare).vias] == [(on_the_net, "GND"), (Point(3, 3), "")]


def test_the_hole_rule_is_the_boards_own() -> None:
    project = '{"board": {"design_settings": {"rules": {"min_hole_to_hole": 0.7}}}}'
    assert cooling_rules(project) == CoolingRules(hole_to_hole=0.7)
    assert cooling_rules(None) == CoolingRules()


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
