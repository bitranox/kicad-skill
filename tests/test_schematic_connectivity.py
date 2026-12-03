"""Which pins a drawing joins, and every way it can disagree with the netlist."""

from __future__ import annotations

from kicad_skill.schematic import Group, NameTag, Netlist, Part, PinAt, PinRef, Wire, check, connect


def _groups(drawing_groups: list[Group]) -> set[frozenset[PinRef]]:
    return {g.pins for g in drawing_groups if g.pins}


def _netlist(nets: dict[str, set[PinRef]]) -> Netlist:
    pins: dict[str, dict[str, str]] = {}
    for net, members in nets.items():
        for ref, pin in members:
            pins.setdefault(ref, {})[pin] = net
    parts = {ref: Part(ref, "", "", "Device:R", p) for ref, p in pins.items()}
    return Netlist(parts, {n: frozenset(m) for n, m in nets.items()})


R1_1, R1_2, R2_1, R2_2, C1_1 = ("R1", "1"), ("R1", "2"), ("R2", "1"), ("R2", "2"), ("C1", "1")


def test_a_wire_joins_the_pins_at_its_ends() -> None:
    d = connect([Wire((0, 0), (10.16, 0))], [PinAt((0, 0), R1_1), PinAt((10.16, 0), R2_1)], [])
    assert _groups(d.groups) == {frozenset({R1_1, R2_1})}


def test_wires_meeting_end_to_end_or_in_a_tee_join_and_the_tee_gets_a_dot() -> None:
    wires = [Wire((0, 0), (10.16, 0)), Wire((10.16, 0), (10.16, 10.16)), Wire((5.08, 0), (5.08, 5.08))]
    pins = [PinAt((0, 0), R1_1), PinAt((10.16, 10.16), R2_1), PinAt((5.08, 5.08), C1_1)]
    d = connect(wires, pins, [])
    assert _groups(d.groups) == {frozenset({R1_1, R2_1, C1_1})}
    assert d.junctions == [(5.08, 0.0)]


def test_crossing_wires_stay_apart() -> None:
    wires = [Wire((0, 5.08), (10.16, 5.08)), Wire((5.08, 0), (5.08, 10.16))]
    pins = [PinAt((0, 5.08), R1_1), PinAt((10.16, 5.08), R1_2), PinAt((5.08, 0), R2_1), PinAt((5.08, 10.16), R2_2)]
    d = connect(wires, pins, [])
    assert _groups(d.groups) == {frozenset({R1_1, R1_2}), frozenset({R2_1, R2_2})}
    assert d.junctions == []


def test_labels_and_power_symbols_with_one_name_are_one_net() -> None:
    wires = [Wire((0, 0), (0, 2.54)), Wire((20.32, 0), (20.32, 2.54))]
    pins = [PinAt((0, 0), R1_1), PinAt((20.32, 0), R2_1), PinAt((40.64, 0), C1_1)]
    tags = [NameTag((0, 2.54), "VIN"), NameTag((20.32, 1.27), "VIN"), NameTag((40.64, 0), "VIN", is_power=True)]
    d = connect(wires, pins, tags)
    assert _groups(d.groups) == {frozenset({R1_1, R2_1, C1_1})}


def test_a_pin_on_the_middle_of_a_wire_is_refused_with_its_position() -> None:
    d = connect([Wire((0, 0), (10.16, 0))], [PinAt((5.08, 0), R1_1)], [])
    assert any("R1.1" in p and "(5.08, 0)" in p for p in d.problems)


def test_a_wire_end_that_touches_nothing_is_reported() -> None:
    d = connect([Wire((0, 0), (10.16, 0))], [PinAt((0, 0), R1_1)], [])
    assert any("(10.16, 0)" in p and "connected to nothing" in p for p in d.problems)


NETS = {"VIN": {R1_1, R2_1, C1_1}, "GND": {R1_2, R2_2}}


def test_a_drawing_matching_the_netlist_has_no_problems() -> None:
    wires = [Wire((0, 0), (20.32, 0)), Wire((0, 10.16), (20.32, 10.16)), Wire((10.16, 0), (10.16, -5.08))]
    pins = [PinAt((0, 0), R1_1), PinAt((20.32, 0), R2_1), PinAt((10.16, -5.08), C1_1)]
    pins += [PinAt((0, 10.16), R1_2), PinAt((20.32, 10.16), R2_2)]
    sheet_pins = {R1_1: "VIN", R2_1: "VIN", C1_1: "VIN", R1_2: "GND", R2_2: "GND"}
    assert check(connect(wires, pins, []), sheet_pins, _netlist(NETS)) == []


def test_a_wire_joining_two_nets_is_refused_naming_both() -> None:
    d = connect([Wire((0, 0), (10.16, 0))], [PinAt((0, 0), R1_1), PinAt((10.16, 0), R1_2)], [])
    problems = check(d, {R1_1: "VIN", R1_2: "GND"}, _netlist(NETS))
    assert any("GND" in p and "VIN" in p and "joins" in p for p in problems)


def test_a_net_drawn_in_two_pieces_is_refused() -> None:
    wires = [Wire((0, 0), (10.16, 0))]
    pins = [PinAt((0, 0), R1_1), PinAt((10.16, 0), R2_1), PinAt((30.48, 0), C1_1)]
    tags = [NameTag((30.48, 0), "VIN")]
    problems = check(connect(wires, pins, tags), {R1_1: "VIN", R2_1: "VIN", C1_1: "VIN"}, _netlist(NETS))
    assert any("VIN" in p and "2 pieces" in p for p in problems)


def test_an_unwired_pin_of_a_real_net_is_refused() -> None:
    d = connect([Wire((0, 0), (10.16, 0))], [PinAt((0, 0), R1_1), PinAt((10.16, 0), R2_1)], [])
    problems = check(d, {R1_1: "VIN", R2_1: "VIN"}, _netlist({"VIN": {R1_1, R2_1}, "GND": {R1_2, R2_2}}))
    assert problems == []
    d = connect([], [PinAt((0, 0), R1_1)], [])
    problems = check(d, {R1_1: "VIN"}, _netlist({"VIN": {R1_1, R2_1}}))
    assert any("R1.1" in p and "not connected" in p for p in problems)


def test_a_label_naming_another_net_is_refused() -> None:
    d = connect([Wire((0, 0), (0, 2.54))], [PinAt((0, 0), R1_1)], [NameTag((0, 2.54), "GND")])
    problems = check(d, {R1_1: "VIN"}, _netlist({"VIN": {R1_1}, "GND": {R1_2}}))
    assert any("GND" in p and "VIN" in p and "label" in p for p in problems)


def test_a_net_that_continues_off_the_sheet_needs_a_name_here() -> None:
    d = connect([Wire((0, 0), (10.16, 0))], [PinAt((0, 0), R1_1), PinAt((10.16, 0), R2_1)], [])
    problems = check(d, {R1_1: "VIN", R2_1: "VIN"}, _netlist(NETS))
    assert any("VIN" in p and "off this sheet" in p for p in problems)
