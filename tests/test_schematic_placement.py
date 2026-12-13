"""The placement helpers draw by rule: positions, orientations, wiring and refusals on real KiCad symbols."""

from __future__ import annotations

import pytest
from kicad_fixtures import make_netlist, needs_library
from placement_fixtures import mcu_block, power_block

from kicad_skill.domain.schematic.geometry import key
from kicad_skill.schematic import (
    ByPin,
    Fit,
    Layout,
    Line,
    Netlist,
    OverlapError,
    Placed,
    Rail,
    Sheet,
    SymbolLibrary,
    hang,
)

pytestmark = needs_library

POWER_ITEMS = ["J1", "F1", "D1", hang("D2", "C1", "C2"), "U1", hang("C3", "C4", ("R1", "D3"))]


def _names(sheet: Sheet, pin: str) -> frozenset[str]:
    """The labels and power symbols on the drawn net of ``pin`` (``"C1.2"``)."""
    ref, number = pin.split(".")
    return next(g.names for g in sheet.drawing().groups if (ref, number) in g.pins)


def _power(library: SymbolLibrary, *, extra: bool = False) -> tuple[Sheet, Layout, Line]:
    sheet = Sheet(power_block(extra=extra), library)
    layout = Layout(sheet)
    return sheet, layout, layout.chain(POWER_ITEMS, start=(0.0, 0.0))


def _above(part: Placed, top: str, bottom: str) -> bool:
    return part[top][0] == part[bottom][0] and part[top][1] < part[bottom][1]


def test_a_chain_draws_the_power_block_with_nothing_for_problems_to_report(library: SymbolLibrary) -> None:
    sheet, _, line = _power(library)
    assert sheet.problems() == []
    assert sorted(line.parts) == sorted(power_block().parts)


def test_a_chain_draws_no_power_flag_unless_asked(library: SymbolLibrary) -> None:
    sheet, _, line = _power(library)
    assert line.flags == ()
    assert [v for v in sheet.geometry().powers if v.flag] == []


def test_flags_mark_each_powered_net_no_power_output_drives(library: SymbolLibrary) -> None:
    # VIN feeds U1's power input and GND carries ground symbols, both fed through J1, so both get a
    # flag; +5V is driven by U1's power output and the nets before D1 hold no power pin, so none.
    sheet = Sheet(power_block(), library)
    line = Layout(sheet).chain(POWER_ITEMS, start=(0.0, 0.0), flags=True)
    assert line.ground is not None
    vin = line.rails["VIN"]
    tee, corner = (line.parts["D2"]["K"][0], vin.y), (line.ground.x0, line.ground.y)
    assert line.flags == (tee, corner)  # where each flag's wire leaves the line
    up, down = key((tee[0], tee[1] - 2.54)), key((corner[0], corner[1] + 2.54))  # one gap off, the wire's end
    assert sorted((v.at, v.rotation) for v in sheet.geometry().powers if v.flag) == sorted([(up, 0), (down, 180)])
    assert {(tee, up), (corner, down)} <= set(sheet.wire_points())
    assert sheet.problems() == []
    assert [f for f in sheet.lint() if f.severity == "error"] == []


def _bare_regulator() -> Netlist:
    return make_netlist(
        {"J1": ("Connector_Generic:Conn_01x02", "PWR"), "U1": ("Regulator_Linear:L7805", "L7805")},
        {"VIN": {("J1", "1"), ("U1", "1")}, "GND": {("J1", "2"), ("U1", "2")}, "+5V": {("U1", "3")}},
    )


def test_a_flag_on_a_net_without_columns_gets_its_own_point_on_the_line(library: SymbolLibrary) -> None:
    sheet = Sheet(_bare_regulator(), library)
    line = Layout(sheet).chain(["J1", "U1"], start=(0.0, 0.0), flags=True)
    vin = line.flags[0]
    assert vin[1] == 0.0
    assert line.parts["J1"]["1"][0] < vin[0] < line.parts["U1"]["IN"][0]
    assert sheet.problems() == []


def test_a_layout_flag_claims_its_graphic_at_the_wire_s_free_end(library: SymbolLibrary) -> None:
    netlist = make_netlist(
        {
            "J1": ("Connector_Generic:Conn_01x02", "PWR"),
            "U1": ("Regulator_Linear:L7805", "L7805"),
            "R9": ("Device:R", "1k"),
        },
        {"VIN": {("J1", "1"), ("U1", "1")}, "GND": {("J1", "2"), ("U1", "2")}, "+5V": {("U1", "3")}},
    )
    layout = Layout(Sheet(netlist, library))
    line = layout.chain(["J1", "U1"], start=(0.0, 0.0), flags=True)
    assert line.flags[0] == (6.35, 0.0)  # the wire leaves the line here; the flag stands 2.54 mm above
    with pytest.raises(OverlapError, match=r"overlap power flag on VIN near \(5.334, -5.08\)"):
        layout.part("R9", (6.35, -3.81), facing={"1": "left", "2": "right"})  # level with the flag, above its wire
    with pytest.raises(ValueError, match=r"power flag sits at \(6.35, -2.54\) at the end of its own wire"):
        layout.wire((6.35, -2.54), (12.7, -2.54))


def test_series_parts_run_left_to_right_on_one_line_with_their_input_left(library: SymbolLibrary) -> None:
    _, _, line = _power(library)
    p = line.parts
    assert p["J1"]["1"] == (0.0, 0.0)  # the start is the connector's output pin
    flow = [p["J1"]["1"], p["F1"]["1"], p["F1"]["2"], p["D1"]["A"], p["D1"]["K"], p["U1"]["IN"], p["U1"]["OUT"]]
    assert all(point[1] == 0.0 for point in flow)
    assert [point[0] for point in flow] == sorted(point[0] for point in flow)
    assert len({point[0] for point in flow}) == len(flow)


def test_hung_capacitors_go_smallest_nearest_the_regulator_on_both_sides(library: SymbolLibrary) -> None:
    # Listed bulk-nearest on both sides: on VIN the 100n moves next to U1 IN (rightmost), on +5V
    # next to U1 OUT (leftmost); the TVS and the LED column keep their places.
    sheet = Sheet(power_block(), library)
    items = ["J1", "F1", "D1", hang("D2", "C2", "C1"), "U1", hang("C3", "C4", ("R1", "D3"))]
    p = Layout(sheet).chain(items, start=(0.0, 0.0)).parts
    assert p["D2"]["1"][0] < p["C1"]["1"][0] < p["C2"]["1"][0] < p["U1"]["IN"][0]
    assert p["U1"]["OUT"][0] < p["C4"]["1"][0] < p["C3"]["1"][0] < p["R1"]["1"][0]
    assert [f for f in sheet.lint() if f.rule == "decoupling-order"] == []


def test_hang_keeps_the_callers_order_when_asked(library: SymbolLibrary) -> None:
    sheet = Sheet(power_block(), library)
    items = ["J1", "F1", "D1", hang("D2", "C1", "C2"), "U1", hang("C3", "C4", ("R1", "D3"), keep_order=True)]
    p = Layout(sheet).chain(items, start=(0.0, 0.0)).parts
    assert p["U1"]["OUT"][0] < p["C3"]["1"][0] < p["C4"]["1"][0]


def test_polarity_follows_the_netlist(library: SymbolLibrary) -> None:
    _, _, line = _power(library)
    p = line.parts
    assert p["D1"]["A"][0] < p["D1"]["K"][0]  # forward from the fuse to the regulator
    assert _above(p["D2"], "K", "A")  # the TVS cathode toward the rail
    assert _above(p["C1"], "1", "2")  # the electrolytic's + toward the rail
    assert _above(p["D3"], "A", "K")  # the LED's anode toward its resistor
    assert p["R1"]["2"][1] < p["D3"]["A"][1]  # R1 above D3 in one column
    assert p["U1"]["GND"][1] > p["U1"]["IN"][1]  # the regulator's ground pin down
    assert p["J1"]["2"][1] > p["J1"]["1"][1]  # the connector's ground pin below its supply pin


def test_columns_hang_on_their_net_left_to_right_and_the_ground_bus_runs_below_everything(
    library: SymbolLibrary,
) -> None:
    _, _, line = _power(library)
    p, rails = line.parts, line.rails
    assert rails["VIN"] == Rail("VIN", 0.0, p["D1"]["K"][0], p["U1"]["IN"][0])
    for ref in ("D2", "C1", "C2"):
        assert rails["VIN"].x0 < p[ref]["1"][0] < rails["VIN"].x1
        assert p[ref]["1"][1] == rails["VIN"].y + 2.54  # each column hangs one gap below its rail
    assert p["D2"]["1"][0] < p["C1"]["1"][0] < p["C2"]["1"][0]
    # the 100n output capacitor goes nearest U1 OUT, ahead of the bulk one the call listed first
    assert p["U1"]["OUT"][0] < p["C4"]["1"][0] < p["C3"]["1"][0] < p["R1"]["1"][0]
    assert line.ground is not None
    assert line.ground == rails["GND"]
    lowest = max(point[1] for part in p.values() for point in part.pins.values())
    assert line.ground.y > lowest


def test_the_ground_symbol_hangs_on_its_own_wire_under_the_last_column(library: SymbolLibrary) -> None:
    sheet, _, line = _power(library)
    assert line.ground is not None
    ground_pins = [
        p for ref, part in line.parts.items() for n, p in part.pins.items() if "GND" in _names(sheet, f"{ref}.{n}")
    ]
    assert ground_pins
    # the bus ends at the rightmost column dropping to it; the GND symbol hangs one gap below that
    # corner, on a wire of its own, so the corner is a junction on wires and the symbol is clear of it
    assert line.ground.x1 == max(p[0] for p in ground_pins)
    symbols = [p.at for p in sheet.geometry().powers if p.name == "GND" and not p.flag]
    assert line.ground_symbol == pytest.approx((line.ground.x1, line.ground.y + 2.54))
    assert line.ground_symbol in symbols
    assert (line.ground.x1, line.ground.y) not in symbols


def test_chain_end_x_puts_the_last_series_part_in_a_given_column(library: SymbolLibrary) -> None:
    _, _, natural = _power(library)
    u1_in = natural.parts["U1"]["1"]
    sheet = Sheet(power_block(), library)
    moved = Layout(sheet).chain(POWER_ITEMS, start=(0.0, 0.0), fit=Fit(end_x=u1_in[0] + 12.7))
    assert moved.parts["U1"]["1"] == (u1_in[0] + 12.7, 0.0)
    assert moved.parts["D1"]["1"] == natural.parts["D1"]["1"]  # the parts before stay; the line stretches
    assert sheet.problems() == []
    with pytest.raises(ValueError, match=r"end_x .* left of where U1 can go"):
        Layout(Sheet(power_block(), library)).chain(POWER_ITEMS, start=(0.0, 0.0), fit=Fit(end_x=u1_in[0] - 2.54))


def test_a_junction_dot_marks_the_bus_s_last_corner(library: SymbolLibrary) -> None:
    # The last drop, the bus and the ground symbol's own wire meet at the corner: a junction on wires.
    sheet, _, line = _power(library)
    assert line.ground is not None
    assert (line.ground.x1, line.ground.y) in sheet.drawing().junctions


def test_chain_ground_y_sets_the_ground_symbol_s_height(library: SymbolLibrary) -> None:
    _, _, line = _power(library)
    assert line.ground_symbol is not None
    lower = line.ground_symbol[1] + 7.62
    sheet = Sheet(power_block(), library)
    moved = Layout(sheet).chain(POWER_ITEMS, start=(0.0, 0.0), fit=Fit(ground_y=lower))
    assert moved.ground is not None
    assert moved.ground_symbol is not None
    assert moved.ground_symbol[1] == lower
    assert moved.ground.y == lower - 2.54  # the bus one gap above the symbol
    assert sheet.problems() == []


def test_chain_refuses_a_ground_level_above_the_lowest_part(library: SymbolLibrary) -> None:
    _, _, line = _power(library)
    assert line.ground is not None
    with pytest.raises(ValueError, match=r"GND symbol at y 0 would put the bus above .* \(lowest the symbol can go: "):
        Layout(Sheet(power_block(), library)).chain(POWER_ITEMS, start=(0.0, 0.0), fit=Fit(ground_y=0.0))


def test_power_symbols_sit_on_their_rails_and_ground(library: SymbolLibrary) -> None:
    sheet, _, _ = _power(library)
    names = {pin: _names(sheet, pin) for pin in ("C3.1", "C1.2", "C1.1")}
    assert names["C3.1"] == frozenset({"+5V"})  # the rail made inside the block gets its symbol
    assert names["C1.2"] == frozenset({"GND"})
    assert names["C1.1"] == frozenset()  # VIN stays inside the block: no label


def test_a_net_that_leaves_the_block_gets_a_label_on_the_line(library: SymbolLibrary) -> None:
    sheet, _, line = _power(library, extra=True)
    assert sheet.problems() == []
    assert _names(sheet, "C1.1") == frozenset({"VIN"})
    (label,) = [lab for lab in sheet.geometry().labels if lab.name == "VIN"]
    vin = line.rails["VIN"]
    assert label.at[1] == vin.y and vin.x0 < label.at[0] < vin.x1  # on the line itself, no stub
    rules = ("label-anchor", "label-needs-wire", "label-on-stub")
    assert [f for f in sheet.lint() if f.rule in rules] == []


def test_line_label_puts_a_label_on_a_line_and_claims_its_room(library: SymbolLibrary) -> None:
    sheet = Sheet(power_block(), library)
    layout = Layout(sheet)
    layout.wire((0.0, 0.0), (25.4, 0.0))
    layout.line_label("VIN", (5.08, 0.0))
    assert [(lab.name, lab.at) for lab in sheet.geometry().labels] == [("VIN", (5.08, 0.0))]
    with pytest.raises(OverlapError, match="label VIN"):
        layout.part("C2", (6.35, -1.27))


def test_a_local_label_claims_the_height_its_text_rises_to(library: SymbolLibrary) -> None:
    # at the label offset the builder writes, the text's ink reaches about 2.5 mm above the wire
    sheet = Sheet(power_block(), library)
    layout = Layout(sheet)
    layout.wire((0.0, 0.0), (25.4, 0.0))
    layout.line_label("VIN", (5.08, 0.0))
    with pytest.raises(OverlapError, match="label VIN"):
        layout.annotate("NOTE", (5.08, -1.27))  # clear of the 1.27 mm the label claimed before


def test_a_chain_refuses_a_start_off_the_grid(library: SymbolLibrary) -> None:
    with pytest.raises(ValueError, match=r"off the 1\.27 mm connection grid"):
        Layout(Sheet(power_block(), library)).chain(POWER_ITEMS, start=(1.0, 0.0))


def test_a_layout_refuses_a_gap_off_the_grid(library: SymbolLibrary) -> None:
    with pytest.raises(ValueError, match="gap 2 is not a positive multiple"):
        Layout(Sheet(power_block(), library), gap=2.0)


def test_rail_and_shunt_stand_a_part_upright_between_two_rails(library: SymbolLibrary) -> None:
    netlist = make_netlist(
        {"D2": ("Device:D_Zener", "P6KE30A"), "C1": ("Device:C_Polarized", "47u")},
        {"VIN": {("D2", "1"), ("C1", "1")}, "GND": {("D2", "2"), ("C1", "2")}},
    )
    sheet = Sheet(netlist, library)
    layout = Layout(sheet)
    top = layout.rail("VIN", (5.08, 0.0), (30.48, 0.0), hierarchical=True)
    bottom = layout.rail("GND", (5.08, 20.32), (30.48, 20.32))
    assert top == Rail("VIN", 0.0, 5.08, 30.48)
    (d2,) = layout.shunt("D2", x=5.08, top=top, bottom=bottom)  # at the rails' left ends: corners
    (c1,) = layout.shunt(["C1"], x=20.32, top=top, bottom=bottom)  # on their middles: tees
    assert _above(d2, "K", "A")
    assert _above(c1, "1", "2")
    assert d2["K"] == (5.08, 2.54)  # one gap below the rail
    assert sheet.problems() == []
    assert sheet.hierarchical_labels() == {"VIN": "input"}


def test_shunt_refuses_a_point_outside_a_rail_and_rails_too_close(library: SymbolLibrary) -> None:
    netlist = make_netlist({"C1": ("Device:C", "100n")}, {"VIN": {("C1", "1")}, "GND": {("C1", "2")}})
    layout = Layout(Sheet(netlist, library))
    top = layout.rail("VIN", (0.0, 0.0), (10.16, 0.0), tag=None)
    near = layout.rail("GND", (0.0, 7.62), (10.16, 7.62), tag=None)
    with pytest.raises(ValueError, match=r"x 12\.7 is outside rail VIN"):
        layout.shunt("C1", x=12.7, top=top, bottom=near)
    with pytest.raises(ValueError, match=r"rails VIN and GND are 7\.62 mm apart; the parts need 12\.7 mm"):
        layout.shunt("C1", x=5.08, top=top, bottom=near)


def test_rail_refuses_ends_out_of_order(library: SymbolLibrary) -> None:
    layout = Layout(Sheet(power_block(), library))
    with pytest.raises(ValueError, match="must be left of end"):
        layout.rail("GND", (10.16, 0.0), (0.0, 0.0))
    with pytest.raises(ValueError, match="must be left of end"):
        layout.rail("GND", (0.0, 0.0), (10.16, 2.54))


def _mcu(library: SymbolLibrary) -> tuple[Sheet, Layout, Placed]:
    sheet = Sheet(mcu_block(), library)
    layout = Layout(sheet)
    return sheet, layout, layout.part("U2", (0.0, 0.0))


def test_part_turns_an_anchor_so_named_pins_face_named_sides(library: SymbolLibrary) -> None:
    sheet = Sheet(mcu_block(), library)
    layout = Layout(sheet)
    u2 = layout.part("U2", (0.0, 0.0), facing={"PB1": "left"})
    assert layout.pins("U2", "left") == ["5", "6", "7", "2", "3", "1"]
    assert u2["6"][0] < u2["4"][0]
    assert layout.pins("U2", "up") == ["8"]


def test_pins_lists_a_side_top_to_bottom(library: SymbolLibrary) -> None:
    _, layout, u2 = _mcu(library)
    right = layout.pins("U2", "right")
    assert right == ["5", "6", "7", "2", "3", "1"]
    assert [u2[n][1] for n in right] == sorted(u2[n][1] for n in right)
    with pytest.raises(KeyError, match="U9 unit 1 was not placed through this layout"):
        layout.pins("U9", "left")


def test_decouple_puts_the_smallest_capacitor_nearest_the_supply_pin(library: SymbolLibrary) -> None:
    sheet, layout, u2 = _mcu(library)
    caps = layout.decouple("U2", "VCC", ["C5", "C6"], side="left")
    assert [c.ref for c in caps] == ["C6", "C5"]  # 100n before 4u7, whatever order they were given in
    c6, c5 = caps
    assert c5["1"][0] < c6["1"][0] < u2["VCC"][0]
    # the nearest grid x where C6 and its text keep a gap from the MCU's outline (left edge -12.7);
    # the MCU's own text sits lower than the capacitors, so it does not push them out
    assert c6["1"][0] == pytest.approx(-24.13)
    assert _above(c6, "1", "2")
    assert c6["1"][1] == u2["VCC"][1]  # the row runs one gap above the pin, the caps one gap below the row
    layout.power_pin("U2", "GND")
    open_pins = ("pin U2.1 ", "pin U2.5 ")  # the pulled pins, which this test leaves alone
    assert [p for p in sheet.problems() if not p.startswith(open_pins)] == []
    assert _names(sheet, "C6.2") == frozenset({"GND"})
    assert _names(sheet, "C6.1") == frozenset({"+5V"})


def test_decouple_ground_level_sets_the_height_of_each_capacitor_s_ground_symbol(library: SymbolLibrary) -> None:
    sheet, layout, u2 = _mcu(library)
    gnd = layout.power_pin("U2", "GND")  # the MCU's own ground symbol, below it
    caps = layout.decouple("U2", "VCC", ["C5", "C6"], side="left", ground_level=gnd[1])
    for cap in caps:
        assert (cap["2"][0], gnd[1]) in [p.at for p in sheet.geometry().powers if p.name == "GND"]
    assert u2["VCC"][1] < caps[0]["2"][1] < gnd[1]
    with pytest.raises(ValueError, match=r"GND symbol at y .* would sit nearer the pin than"):
        _, again, _ = _mcu(library)
        again.decouple("U2", "VCC", ["C6"], side="left", ground_level=u2["VCC"][1])


def test_decouple_moves_past_a_part_in_the_way(library: SymbolLibrary) -> None:
    _, layout, _ = _mcu(library)
    blocker = layout.part("R4", (-25.4, -12.7))  # where C6 would go
    c6, _ = layout.decouple("U2", "VCC", ["C5", "C6"], side="left")
    assert c6["1"][0] < blocker["1"][0] - 2.54


def test_helpers_leave_every_label_symbol_and_pin_on_a_wire_of_its_own(library: SymbolLibrary) -> None:
    rules = ("label-needs-wire", "pin-needs-wire", "crowded-junction")
    sheet, _, _ = _power(library)
    assert [f.message for f in sheet.lint() if f.rule in rules] == []
    sheet, layout, _ = _mcu(library)
    layout.decouple("U2", "VCC", ["C5", "C6"], side="left")  # VCC faces up: the +5V symbol on its own stub
    layout.power_pin("U2", "GND")
    assert [f.message for f in sheet.lint() if f.rule in rules] == []


def test_a_wire_onto_a_label_the_layout_placed_is_refused(library: SymbolLibrary) -> None:
    _, layout, u2 = _mcu(library)
    end = layout.edge_label("PWM_OUT", u2["6"], hierarchical=False)
    with pytest.raises(ValueError, match=r"label PWM_OUT sits at .* end of its own wire; join the line beside it"):
        layout.wire(end, (end[0], end[1] + 5.08))


def test_decouple_on_a_side_pin_runs_outward_with_the_supply_on_a_stub(library: SymbolLibrary) -> None:
    netlist = make_netlist(
        {"U1": ("Regulator_Linear:L7805", "L7805"), "C3": ("Device:C", "100n")},
        {"+5V": {("U1", "3"), ("C3", "1")}, "GND": {("U1", "2"), ("C3", "2")}},
    )
    sheet = Sheet(netlist, library)
    layout = Layout(sheet)
    u1 = layout.part("U1", (0.0, 0.0))
    (c3,) = layout.decouple("U1", "OUT", ["C3"])
    layout.power_pin("U1", "GND")
    assert c3["1"][0] > u1["OUT"][0]
    assert sheet.problems() == []


def test_decouple_refuses_a_part_the_layout_did_not_place_and_a_pin_facing_down(library: SymbolLibrary) -> None:
    _, layout, _ = _mcu(library)
    with pytest.raises(KeyError, match="place it with part"):
        layout.decouple("C5", "1", ["C6"])
    with pytest.raises(ValueError, match="faces up, left or right"):
        layout.decouple("U2", "GND", ["C6"])


def test_pull_puts_a_pull_up_above_and_a_pull_down_below_the_line(library: SymbolLibrary) -> None:
    sheet, layout, u2 = _mcu(library)
    r4 = layout.pull("R4", u2["5"])
    r5 = layout.pull("R5", u2["1"])
    assert _above(r4, "1", "2")  # +5V on top
    assert r4["2"][1] < u2["5"][1]
    assert _above(r5, "1", "2")  # the line on top, ground below
    assert r5["1"][1] > u2["1"][1]
    assert r4["2"][0] > u2["5"][0]  # stubbed out, clear of the MCU
    layout.decouple("U2", "VCC", ["C5", "C6"], side="left")
    layout.power_pin("U2", "GND")
    assert sheet.problems() == []


def test_pull_needs_exactly_one_pin_on_a_power_net(library: SymbolLibrary) -> None:
    netlist = make_netlist({"R1": ("Device:R", "1k")}, {"A": {("R1", "1")}, "B": {("R1", "2")}})
    with pytest.raises(ValueError, match="exactly one on a power net"):
        Layout(Sheet(netlist, library)).pull("R1", (0.0, 0.0))


def test_edge_label_puts_a_label_on_a_stub_pointing_out_of_the_block(library: SymbolLibrary) -> None:
    sheet, layout, u2 = _mcu(library)
    end = layout.edge_label("PWM_OUT", u2["6"])
    assert end == (u2["6"][0] + 2.54, u2["6"][1])
    # the label's shape follows the pin: ATtiny I/O pins are bidirectional, so the sheet pin goes right
    assert sheet.hierarchical_labels() == {"PWM_OUT": "bidirectional"}
    local = layout.edge_label("EN", u2["1"], hierarchical=False)
    assert local[0] > u2["1"][0]


@pytest.mark.parametrize("hierarchical", [False, True])
def test_edge_label_on_a_vertical_stub_still_reads_level(library: SymbolLibrary, hierarchical: bool) -> None:
    netlist = make_netlist({"R1": ("Device:R", "10k")}, {"SENSE": {("R1", "1")}, "TAP": {("R1", "2")}})
    sheet = Sheet(netlist, library)
    layout = Layout(sheet)
    r1 = layout.part("R1", (0.0, 0.0))
    assert layout.pins("R1", "up") == ["1"]
    end = layout.edge_label("SENSE", r1["1"], hierarchical=hierarchical)
    layout.edge_label("TAP", r1["2"], hierarchical=hierarchical)
    assert end == (r1["1"][0], r1["1"][1] - 2.54)  # the stub still leaves the pin the way it faces
    assert [label.rotation for label in sheet.geometry().labels] == [0, 0]
    assert [f.message for f in sheet.lint() if f.rule == "text-not-level"] == []
    assert sheet.problems() == []


def test_edge_label_takes_its_shape_from_the_pins_electrical_type(library: SymbolLibrary) -> None:
    netlist = make_netlist(
        {"U3": ("74xGxx:74AHCT1G125", "74AHCT1G125"), "R1": ("Device:R", "1k")},
        {"A": {("U3", "2")}, "Y": {("U3", "4")}, "T": {("R1", "1")}},
    )
    sheet = Sheet(netlist, library)
    layout = Layout(sheet)
    u3 = layout.part("U3", (0.0, 0.0))
    r1 = layout.part("R1", (50.8, 0.0))
    layout.edge_label("A", u3["2"])
    layout.edge_label("Y", u3["4"])
    layout.edge_label("T", r1["1"])
    layout.edge_label("Y", (25.4, 25.4), "right", shape="output")  # a free point names its shape
    assert sheet.hierarchical_labels() == {"A": "input", "Y": "tri_state", "T": "passive"}


def test_edge_label_refuses_the_wrong_net_and_a_free_point_without_a_side(library: SymbolLibrary) -> None:
    _, layout, u2 = _mcu(library)
    with pytest.raises(ValueError, match="U2 pin 6 is on net PWM_OUT, not EN"):
        layout.edge_label("EN", u2["6"])
    with pytest.raises(ValueError, match="say which side"):
        layout.edge_label("EN", (50.8, 50.8))


def test_power_pin_on_a_side_pin_steps_out_before_turning_to_its_symbol(library: SymbolLibrary) -> None:
    # A connector's middle pin on ground: a stub straight down from its tip would land on the tip
    # of the pin below it and join the two nets.
    netlist = make_netlist(
        {"J2": ("Connector_Generic:Conn_01x03", "IN"), "R1": ("Device:R", "1k"), "R2": ("Device:R", "1k")},
        {"A": {("J2", "1"), ("R1", "1")}, "GND": {("J2", "2")}, "B": {("J2", "3"), ("R2", "1")}},
    )
    sheet = Sheet(netlist, library)
    layout = Layout(sheet)
    j2 = layout.part("J2", (0.0, 0.0))
    symbol = layout.power_pin("J2", "2")
    pin = j2["2"]
    assert symbol[1] > pin[1]  # the ground symbol hangs below
    assert symbol[0] != pin[0]  # on a stub that left the pin's tip first, clear of the pins above and below
    assert not [p for p in sheet.problems() if "joins" in p]


def test_power_pin_level_sets_the_height_of_the_ground_symbol(library: SymbolLibrary) -> None:
    # Ground symbols of neighbouring groups stand at one height: the pin's stub runs on down to it.
    sheet, layout, u3 = _spare_gate(library)
    gnd = u3["5"]
    end = layout.power_pin("U3", "4", around="right", level=gnd[1] - 7.62)
    assert end[1] == gnd[1] - 7.62
    netlist = make_netlist({"U3": ("74xx:74LS125", "74HCT125")}, {"GND": {("U3", "5")}})
    sheet = Sheet(netlist, library)
    layout = Layout(sheet)
    u3 = layout.part("U3", (0.0, 0.0), unit=2)
    end = layout.power_pin("U3", "5", level=u3["5"][1] + 12.7)
    assert end[1] == u3["5"][1] + 12.7  # the input pin steps out left first, then runs down to the level
    assert [p.at for p in sheet.geometry().powers] == [end]
    assert sheet.problems() == []


def test_power_pin_refuses_a_level_nearer_the_pin_than_its_stub(library: SymbolLibrary) -> None:
    netlist = make_netlist({"U3": ("74xx:74LS125", "74HCT125")}, {"GND": {("U3", "5")}})
    layout = Layout(Sheet(netlist, library))
    u3 = layout.part("U3", (0.0, 0.0), unit=2)
    refusal = r"U3 pin 5: GND symbol at y 0 would sit nearer the pin than the stub's end at 2\.54"
    with pytest.raises(ValueError, match=refusal):
        layout.power_pin("U3", "5", level=u3["5"][1])


def test_power_pin_refuses_a_supply_pin_facing_down_instead_of_wiring_back_through_the_body(
    library: SymbolLibrary,
) -> None:
    # A spare 74125 gate's enable pin faces down; tied to +5V, a stub up to the supply symbol
    # would run back over the pin into the gate.
    netlist = make_netlist({"U3": ("74xx:74LS125", "74HCT125")}, {"+5V": {("U3", "4")}, "GND": {("U3", "5")}})
    layout = Layout(Sheet(netlist, library))
    u3 = layout.part("U3", (0.0, 0.0), unit=2)
    assert layout.pins("U3", "down", unit=2) == ["4"]
    with pytest.raises(ValueError, match=r"U3 pin 4 on \+5V faces down; turn the part"):
        layout.power_pin("U3", "4")
    assert u3["4"] == (0.0, 6.35)


def _spare_gate(library: SymbolLibrary) -> tuple[Sheet, Layout, Placed]:
    netlist = make_netlist({"U3": ("74xx:74LS125", "74HCT125")}, {"+5V": {("U3", "4")}, "GND": {("U3", "5")}})
    sheet = Sheet(netlist, library)
    layout = Layout(sheet)
    u3 = layout.part("U3", (0.0, 0.0), unit=2)
    layout.power_pin("U3", "5")
    return sheet, layout, u3


def test_power_pin_around_right_routes_a_supply_pin_facing_down_past_the_part_to_a_symbol_above(
    library: SymbolLibrary,
) -> None:
    sheet, layout, u3 = _spare_gate(library)
    end = layout.power_pin("U3", "4", around="right")
    body = sheet.geometry().parts[0].outline
    assert body is not None
    assert end[0] > body[2]  # beside the gate, not over it
    assert end[1] < u3["4"][1] + 5.08  # the supply symbol stands above the bend below the gate
    assert sheet.problems() == []
    assert [f.message for f in sheet.lint() if f.severity != "info"] == []


def test_power_pin_around_left_takes_the_other_side(library: SymbolLibrary) -> None:
    netlist = make_netlist({"U3": ("74xx:74LS125", "74HCT125")}, {"+5V": {("U3", "4")}})
    sheet = Sheet(netlist, library)
    layout = Layout(sheet)
    layout.part("U3", (0.0, 0.0), unit=2)
    end = layout.power_pin("U3", "4", around="left")
    body = sheet.geometry().parts[0].outline
    assert body is not None
    assert end[0] < body[0]
    assert [f.message for f in sheet.lint() if f.severity != "info"] == []


def test_power_pin_around_routes_a_ground_pin_facing_up_to_a_symbol_below(library: SymbolLibrary) -> None:
    netlist = make_netlist(
        {"U3": ("74xGxx:74AHCT1G125", "74AHCT1G125")},
        {"GND": {("U3", "1"), ("U3", "3")}, "+5V": {("U3", "5")}},
    )
    sheet = Sheet(netlist, library)
    layout = Layout(sheet)
    layout.part("U3", (0.0, 0.0))
    for pin in ("3", "5"):
        layout.power_pin("U3", pin)
    layout.power_pin("U3", "1", around="right")
    assert sheet.problems() == []
    assert [f.message for f in sheet.lint() if f.severity != "info"] == []


def test_a_wire_drawn_through_the_layout_counts_toward_its_frame(library: SymbolLibrary) -> None:
    sheet = Sheet(make_netlist({"R1": ("Device:R", "10k")}, {"A": {("R1", "1")}, "B": {("R1", "2")}}), library)
    layout = Layout(sheet)
    r1 = layout.part("R1", (0.0, 0.0))
    layout.wire(r1["2"], (r1["2"][0], 50.8))
    assert layout.frame("R1").y1 > 50.8
    with pytest.raises(ValueError, match="grid"):
        layout.wire((0.0, 0.0), (1.0, 0.0))


def test_part_anchor_puts_the_named_pin_where_asked(library: SymbolLibrary) -> None:
    netlist = make_netlist(
        {"U4": ("Reference_Voltage:TL431DBZ", "TL431")}, {"V": {("U4", "1"), ("U4", "2")}, "GND": {("U4", "3")}}
    )
    layout = Layout(Sheet(netlist, library))
    u4 = layout.part("U4", ByPin("K", (10.16, 20.32)), facing={"K": "up", "A": "down"})
    assert u4["1"] == (10.16, 20.32)
    with pytest.raises(KeyError, match="NOPE"):
        layout.part("U4", ByPin("NOPE", (0.0, 0.0)))


def test_a_unit_of_a_multi_unit_part_takes_only_its_own_room(library: SymbolLibrary) -> None:
    # The 74125's power unit is 25.4 mm tall; a gate unit is far smaller, so the ground symbol
    # on the gate's enable pin, and a second gate below it, fit where the power unit would reach.
    netlist = make_netlist(
        {"U3": ("74xx:74LS125", "74HCT125")},
        {"GND": {("U3", "1")}, "A": {("U3", "2")}, "Y": {("U3", "3")}, "+5V": {("U3", "4")}},
    )
    sheet = Sheet(netlist, library)
    layout = Layout(sheet)
    u3 = layout.part("U3", (0.0, 0.0), unit=1)
    assert layout.power_pin("U3", "1") == (u3["1"][0], u3["1"][1] + 2.54)
    gate2 = layout.part("U3", (0.0, 20.32), unit=2, facing={"4": "up"})
    assert gate2["4"][1] < 20.32


def test_a_gate_units_text_is_written_where_the_layout_measured_it(library: SymbolLibrary) -> None:
    # The sheet put a unit's reference and value beside the whole package's box (the 25.4 mm
    # power unit), far above a gate, while the layout had claimed the room beside the gate.
    netlist = make_netlist({"U3": ("74xx:74LS125", "74HCT125")}, {"A": {("U3", "2")}, "Y": {("U3", "3")}})
    sheet = Sheet(netlist, library)
    layout = Layout(sheet)
    layout.part("U3", (0.0, 0.0), unit=1, fields="above")
    (view,) = sheet.geometry().parts
    assert view.outline is not None
    reference = next(f for f in view.fields if f.text.startswith("U3"))
    assert view.outline[1] - 5.08 < reference.at[1] < view.outline[1]  # two text lines above the gate


def test_a_net_tie_between_two_grounds_stays_level_with_each_ground_below_its_pin(library: SymbolLibrary) -> None:
    # Both pins of a net tie joining GNDA and GNDD are on a ground; keeping "ground pins low" cannot
    # prefer one of them, so the tie must not be turned upright with one ground pin facing up.
    netlist = make_netlist({"NT1": ("Device:NetTie_2", "NetTie_2")}, {"GNDD": {("NT1", "1")}, "GNDA": {("NT1", "2")}})
    sheet = Sheet(netlist, library)
    layout = Layout(sheet)
    nt1 = layout.part("NT1", (0.0, 0.0))
    assert nt1["1"][1] == nt1["2"][1]
    for pin in ("1", "2"):
        symbol = layout.power_pin("NT1", pin)
        assert symbol[1] > nt1[pin][1]
    assert sheet.problems() == []


def test_a_part_with_pins_on_every_side_keeps_its_text_off_the_pins_and_their_labels(library: SymbolLibrary) -> None:
    # A single 74125 gate: enable and VCC up, GND down, input left, output right. Text beside the
    # body sits where the output's wire and label go.
    netlist = make_netlist(
        {"U3": ("74xGxx:74AHCT1G125", "74AHCT1G125")},
        {"GND": {("U3", "3")}, "+5V": {("U3", "5")}, "IN": {("U3", "2")}, "OUT": {("U3", "4")}},
    )
    layout = Layout(Sheet(netlist, library))
    u3 = layout.part("U3", (0.0, 0.0))
    layout.edge_label("OUT", u3["4"], hierarchical=False)
    layout.edge_label("IN", u3["2"], hierarchical=False)
    layout.power_pin("U3", "5")
    layout.power_pin("U3", "3")


def test_a_pin_faces_the_way_its_line_points_even_where_graphics_reach_past_its_tip(library: SymbolLibrary) -> None:
    # A lying LED's light arrows reach further left than its cathode pin's tip; the cathode still
    # faces left, so its ground stub steps out left before turning down, clear of the arrows.
    netlist = make_netlist({"D7": ("Device:LED", "green")}, {"GND": {("D7", "1")}, "LED": {("D7", "2")}})
    sheet = Sheet(netlist, library)
    layout = Layout(sheet)
    d7 = layout.part("D7", (0.0, 0.0))
    assert layout.pins("D7", "left") == ["1"]
    assert layout.pins("D7", "right") == ["2"]
    symbol = layout.power_pin("D7", "1")
    assert symbol[0] < d7["1"][0]
    assert [f for f in sheet.lint() if f.rule == "wire-through-body"] == []


def test_power_pin_refuses_a_net_without_a_power_symbol(library: SymbolLibrary) -> None:
    _, layout, _ = _mcu(library)
    with pytest.raises(ValueError, match="net EN, which has no power symbol"):
        layout.power_pin("U2", "1")


def test_a_part_that_would_cover_another_is_refused(library: SymbolLibrary) -> None:
    _, layout, _ = _mcu(library)
    with pytest.raises(OverlapError, match="R4 would overlap U2"):
        layout.part("R4", (2.54, 0.0))


def test_frame_encloses_everything_the_layout_drew(library: SymbolLibrary) -> None:
    sheet, layout, line = _power(library)
    box = layout.frame("Power supply")
    pins = [point for part in line.parts.values() for point in part.pins.values()]
    assert all(box.x0 < x < box.x1 and box.y0 < y < box.y1 for x, y in pins)
    sheet.position_on_page()
    assert sheet.problems() == []


def test_frame_refuses_an_empty_layout(library: SymbolLibrary) -> None:
    with pytest.raises(ValueError, match="nothing to frame"):
        Layout(Sheet(power_block(), library)).frame("Empty")


def test_a_layout_finds_a_power_symbol_only_for_library_names(library: SymbolLibrary) -> None:
    layout = Layout(Sheet(Netlist({}, {}), library))
    assert layout.power_symbol("+5V") is not None
    assert layout.power_symbol("VIN") is None


def test_chain_names_annotation_writes_a_leaving_net_s_name_above_the_line_instead_of_a_label(
    library: SymbolLibrary,
) -> None:
    # Fit(names="annotation"): the net's other pins are wired on this sheet, so its name is only a name
    sheet = Sheet(power_block(extra=True), library)
    labelled = Sheet(power_block(extra=True), library)
    line = Layout(sheet).chain(POWER_ITEMS, start=(0.0, 0.0), fit=Fit(names="annotation"))
    Layout(labelled).chain(POWER_ITEMS, start=(0.0, 0.0))
    assert _names(sheet, "C1.1") == frozenset()  # no label on VIN
    ((name, (x, y)),) = [t for t in sheet.annotations() if t[0] == "VIN"]
    assert name == "VIN"
    vin = line.rails["VIN"]
    assert vin.x0 <= x < vin.x1 and y < vin.y  # above the line, after the part that drives it
    assert len(sheet.wire_points()) == len(labelled.wire_points())  # no stub in either mode
    assert all((x, vin.y) not in (a, b) for a, b in sheet.wire_points())  # no wire end under the text


def test_layout_annotate_claims_its_room(library: SymbolLibrary) -> None:
    sheet = Sheet(power_block(), library)
    layout = Layout(sheet)
    layout.annotate("VIN", (0.0, 0.0))
    assert sheet.annotations() == [("VIN", (0.0, 0.0))]
    with pytest.raises(OverlapError, match="annotation VIN"):
        layout.part("C2", (1.27, 0.0))


def test_chain_refuses_an_unknown_names_mode(library: SymbolLibrary) -> None:
    with pytest.raises(ValueError, match="names 'tags' is not one of"):
        Layout(Sheet(power_block(), library)).chain(
            POWER_ITEMS,
            start=(0.0, 0.0),
            fit=Fit(names="tags"),  # pyright: ignore[reportArgumentType] - the refusal is the point
        )
