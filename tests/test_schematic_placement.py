"""The placement helpers draw by rule: positions, orientations, wiring and refusals on real KiCad symbols."""

from __future__ import annotations

import pytest
from kicad_fixtures import make_netlist, needs_library
from placement_fixtures import mcu_block, power_block

from kicad_skill.schematic import Layout, Line, Netlist, OverlapError, Placed, Rail, Sheet, SymbolLibrary, hang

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


def test_series_parts_run_left_to_right_on_one_line_with_their_input_left(library: SymbolLibrary) -> None:
    _, _, line = _power(library)
    p = line.parts
    assert p["J1"]["1"] == (0.0, 0.0)  # the start is the connector's output pin
    flow = [p["J1"]["1"], p["F1"]["1"], p["F1"]["2"], p["D1"]["A"], p["D1"]["K"], p["U1"]["IN"], p["U1"]["OUT"]]
    assert all(point[1] == 0.0 for point in flow)
    assert [point[0] for point in flow] == sorted(point[0] for point in flow)
    assert len({point[0] for point in flow}) == len(flow)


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
    assert p["U1"]["OUT"][0] < p["C3"]["1"][0] < p["C4"]["1"][0] < p["R1"]["1"][0]
    assert line.ground is not None
    assert line.ground == rails["GND"]
    lowest = max(point[1] for part in p.values() for point in part.pins.values())
    assert line.ground.y > lowest


def test_power_symbols_sit_on_their_rails_and_ground(library: SymbolLibrary) -> None:
    sheet, _, _ = _power(library)
    names = {pin: _names(sheet, pin) for pin in ("C3.1", "C1.2", "C1.1")}
    assert names["C3.1"] == frozenset({"+5V"})  # the rail made inside the block gets its symbol
    assert names["C1.2"] == frozenset({"GND"})
    assert names["C1.1"] == frozenset()  # VIN stays inside the block: no label


def test_a_net_that_leaves_the_block_gets_a_label_on_the_line(library: SymbolLibrary) -> None:
    sheet, _, _ = _power(library, extra=True)
    assert sheet.problems() == []
    assert _names(sheet, "C1.1") == frozenset({"VIN"})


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


def test_decouple_moves_past_a_part_in_the_way(library: SymbolLibrary) -> None:
    _, layout, _ = _mcu(library)
    blocker = layout.part("R4", (-25.4, -12.7))  # where C6 would go
    c6, _ = layout.decouple("U2", "VCC", ["C5", "C6"], side="left")
    assert c6["1"][0] < blocker["1"][0] - 2.54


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
    assert sheet.hierarchical_labels() == {"PWM_OUT": "input"}
    local = layout.edge_label("EN", u2["1"], hierarchical=False)
    assert local[0] > u2["1"][0]


def test_edge_label_refuses_the_wrong_net_and_a_free_point_without_a_side(library: SymbolLibrary) -> None:
    _, layout, u2 = _mcu(library)
    with pytest.raises(ValueError, match="U2 pin 6 is on net PWM_OUT, not EN"):
        layout.edge_label("EN", u2["6"])
    with pytest.raises(ValueError, match="say which side"):
        layout.edge_label("EN", (50.8, 50.8))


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
