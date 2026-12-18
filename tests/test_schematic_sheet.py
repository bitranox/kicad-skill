"""Placing parts, drawing wires and writing the sheet."""

from __future__ import annotations

import os
import uuid
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest
from kicad_fixtures import make_netlist, needs_library

from kicad_skill.domain.schematic.geometry import Orientation
from kicad_skill.domain.schematic.sheet import field_spots
from kicad_skill.domain.sexpr import Symbol, head, loads
from kicad_skill.schematic import Netlist, Sheet, SheetError, SymbolLibrary, free_area, notes_area

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from kicad_skill.schematic import Placed, Point

pytestmark = needs_library


def _items(tree: Any, name: str) -> list[Any]:
    return [x for x in tree if head(x) == name]


def _prop(symbol: Any, name: str) -> str:
    return next(str(p[2]) for p in _items(symbol, "property") if p[1] == name)


def draw_divider(sheet: Sheet) -> None:
    """A correct drawing of the ``divider`` netlist."""
    u1 = sheet.place("U1", (50.8, 50.8))
    r1 = sheet.place("R1", (76.2, 63.5))
    r2 = sheet.place("R2", (76.2, 81.28))
    c1 = sheet.place("C1", (88.9, 81.28))
    sheet.wire(u1["IN"], (38.1, 50.8), (38.1, 55.88))
    sheet.label("VIN", (38.1, 55.88), rotation=270)
    sheet.wire(r1["1"], (76.2, 55.88))
    sheet.label("VIN", (76.2, 55.88), rotation=90)
    sheet.wire(r1["2"], r2["1"])
    sheet.wire((76.2, 72.39), (88.9, 72.39), c1["1"])
    for pin in (r2["2"], c1["2"], u1["GND"]):
        sheet.wire(pin, (pin[0], 91.44))
        sheet.power("GND", (pin[0], 91.44))
    sheet.wire(u1["OUT"], (63.5, 50.8), (63.5, 45.72))
    sheet.power("+5V", (63.5, 45.72))


def test_pins_are_found_by_number_or_by_unique_name(divider: Netlist, library: SymbolLibrary) -> None:
    u1 = Sheet(divider, library).place("U1", (50.8, 50.8))
    assert u1["IN"] == u1["1"] == pytest.approx((43.18, 50.8))
    assert u1["OUT"] == pytest.approx((58.42, 50.8))


def test_an_unknown_pin_is_refused_with_the_pins_there_are(divider: Netlist, library: SymbolLibrary) -> None:
    u1 = Sheet(divider, library).place("U1", (50.8, 50.8))
    with pytest.raises(KeyError, match=r"U1 has no pin 'VCC'.*IN"):
        u1["VCC"]


def test_a_part_missing_from_the_netlist_is_refused(divider: Netlist, library: SymbolLibrary) -> None:
    with pytest.raises(KeyError, match="R9 is not in the netlist"):
        Sheet(divider, library).place("R9", (0.0, 0.0))


def test_positions_off_the_connection_grid_are_refused(divider: Netlist, library: SymbolLibrary) -> None:
    sheet = Sheet(divider, library)
    with pytest.raises(ValueError, match="grid"):
        sheet.place("R1", (10.0, 10.16))
    with pytest.raises(ValueError, match="grid"):
        sheet.wire((0.0, 0.0), (5.0, 0.0))


def test_an_unaligned_wire_gets_one_corner_horizontal_first_by_default(
    divider: Netlist, library: SymbolLibrary
) -> None:
    sheet = Sheet(divider, library)
    sheet.wire((0.0, 0.0), (10.16, 5.08))
    sheet.wire((0.0, 20.32), (10.16, 25.4), first="v")
    assert sheet.wire_points() == [
        ((0.0, 0.0), (10.16, 0.0)),
        ((10.16, 0.0), (10.16, 5.08)),
        ((0.0, 20.32), (0.0, 25.4)),
        ((0.0, 25.4), (10.16, 25.4)),
    ]


def test_a_correct_drawing_has_no_problems_and_writes_a_readable_file(
    divider: Netlist, library: SymbolLibrary, tmp_path: Path
) -> None:
    sheet = Sheet(divider, library, project="demo", title="Divider")
    draw_divider(sheet)
    assert sheet.problems() == []
    out = sheet.write(tmp_path / "demo.kicad_sch")
    tree = loads(out.read_text(encoding="utf-8"))
    symbols = {_prop(s, "Reference"): s for s in _items(tree, "symbol")}
    assert _prop(symbols["R2"], "Value") == "4k7"
    assert _prop(symbols["R2"], "Footprint") == "FP:R2"
    assert sorted(str(s[1]) for s in _items(_items(tree, "lib_symbols")[0], "symbol")) == [
        "Device:C",
        "Device:R",
        "Regulator_Linear:L7805",
        "power:+5V",
        "power:GND",
    ]
    power_refs = [r for r in symbols if r.startswith("#PWR")]
    assert len(power_refs) == 4
    assert [tuple(map(float, j[1][1:])) for j in _items(tree, "junction")] == [(76.2, 72.39)]


def test_the_header_names_kicad_skill_and_the_uuids_keep_their_namespace(
    divider: Netlist, library: SymbolLibrary, tmp_path: Path
) -> None:
    sheet = Sheet(divider, library, project="demo", title="Divider")
    draw_divider(sheet)
    tree = loads(sheet.write(tmp_path / "demo.kicad_sch").read_text(encoding="utf-8"))
    assert _items(tree, "generator")[0][1:] == ["kicad_skill"]
    # a fixed number, raised only when the written layout changes: a release must not rewrite every sheet's header
    assert _items(tree, "generator_version")[0][1:] == ["1"]
    # the UUIDs link board and schematic, so they keep the name string of the tool that wrote the first sheets
    root = uuid.uuid5(uuid.NAMESPACE_URL, "kicad-schematic-builder:demo:root")
    assert str(_items(tree, "uuid")[0][1]) == str(root)


def test_every_other_netlist_field_is_written_hidden_and_the_datasheet_comes_from_the_netlist(
    library: SymbolLibrary,
) -> None:
    netlist = make_netlist({"R1": ("Device:R", "10k")}, {})
    fields = {"LCSC": "C25804", "MPN": "0603WAF1002T5E", "Datasheet": "https://example.com/r.pdf", "Footprint": "X"}
    part = replace(netlist.parts["R1"], fields=fields)
    sheet = Sheet(Netlist({"R1": part}, {}), library, project="fields")
    sheet.place("R1", (25.4, 25.4))
    symbol = next(s for s in _items(loads(sheet.text()), "symbol") if _prop(s, "Reference") == "R1")
    props = {str(p[1]): p for p in _items(symbol, "property")}
    assert [name for name in props if name not in {"Reference", "Value"}] == ["Footprint", "Datasheet", "LCSC", "MPN"]
    assert (_prop(symbol, "LCSC"), _prop(symbol, "MPN")) == ("C25804", "0603WAF1002T5E")
    assert _prop(symbol, "Datasheet") == "https://example.com/r.pdf"
    assert _prop(symbol, "Footprint") == "FP:R1"  # the netlist's footprint, not a stray Footprint field
    hidden = [str(p[1]) for p in props.values() if [Symbol("hide"), Symbol("yes")] in _items(p, "effects")[0]]
    assert hidden == ["Footprint", "Datasheet", "LCSC", "MPN"]


def test_a_wrong_drawing_is_refused_and_nothing_is_written(
    divider: Netlist, library: SymbolLibrary, tmp_path: Path
) -> None:
    sheet = Sheet(divider, library)
    draw_divider(sheet)
    sheet.wire(sheet.place("C1", (101.6, 81.28))["1"], (101.6, 91.44))
    with pytest.raises(SheetError, match="C1 is placed twice"):
        sheet.write(tmp_path / "x.kicad_sch")
    sheet = Sheet(divider, library)
    draw_divider(sheet)
    sheet.wire((63.5, 45.72), (76.2, 45.72), (76.2, 55.88))
    with pytest.raises(SheetError, match=r"joins nets \+5V and VIN"):
        sheet.write(tmp_path / "x.kicad_sch")
    assert not (tmp_path / "x.kicad_sch").exists()


def test_a_unit_of_a_multi_unit_part_brings_only_its_own_pins(library: SymbolLibrary) -> None:
    netlist = make_netlist({"U3": ("74xx:74LS125", "74HCT125")}, {"A": {("U3", "2")}, "Y": {("U3", "3")}})
    sheet = Sheet(netlist, library)
    unit1 = sheet.place("U3", (50.8, 50.8), unit=1)
    with pytest.raises(KeyError, match="no pin '5'"):
        unit1["5"]
    unit2 = sheet.place("U3", (50.8, 76.2), unit=2)
    assert unit2["5"] != unit1["2"]


VERTICAL = (-1.016, -3.81, 1.016, 3.81)  # a resistor standing upright, sheet coordinates around (0, 0)
HORIZONTAL = (-3.81, -1.27, 3.81, 1.27)  # a diode lying down


def test_fields_go_beside_an_upright_part_and_above_and_below_a_lying_one() -> None:
    assert field_spots(VERTICAL, "auto") == (((2.286, -1.27), "left"), ((2.286, 1.27), "left"))
    assert field_spots(HORIZONTAL, "auto") == (((0.0, -3.175), ""), ((0.0, 3.175), ""))


def test_fields_can_be_put_on_a_chosen_side() -> None:
    assert field_spots(VERTICAL, "left") == (((-2.286, -1.27), "right"), ((-2.286, 1.27), "right"))
    (ref_at, _), (value_at, _) = field_spots(VERTICAL, "above")
    assert value_at == pytest.approx((0.0, -5.715))  # value just above the part, reference a line higher
    assert ref_at == pytest.approx((0.0, -8.255))


def test_corner_fields_sit_off_the_right_corners_where_no_pin_of_a_side_runs() -> None:
    # For a part with pins on all four sides: reference above its top-right corner, value below
    # its bottom-right corner, both starting at the right edge and running away from the body.
    assert field_spots(HORIZONTAL, "corner") == (((3.81, -3.175), "left"), ((3.81, 3.175), "left"))


def test_a_frame_and_its_title_are_written(divider: Netlist, library: SymbolLibrary, tmp_path: Path) -> None:
    sheet = Sheet(divider, library)
    draw_divider(sheet)
    sheet.frame((25.4, 38.1), (101.6, 96.52), "Power supply")
    tree = loads(sheet.write(tmp_path / "f.kicad_sch").read_text(encoding="utf-8"))
    rect = _items(tree, "rectangle")[0]
    assert [list(map(float, x[1:])) for x in rect[1:3]] == [[25.4, 38.1], [101.6, 96.52]]
    assert [t[1] for t in _items(tree, "text")] == ["Power supply"]


def _frame_of(sheet: Sheet, tmp_path: Path) -> tuple[float, float, float, float]:
    tree = loads(sheet.write(tmp_path / "f.kicad_sch").read_text(encoding="utf-8"))
    (x0, y0), (x1, y1) = [tuple(map(float, x[1:])) for x in _items(tree, "rectangle")[0][1:3]]
    return x0, y0, x1, y1


@pytest.mark.parametrize("paper", ["A4", "A3"])
def test_positioning_puts_the_frame_above_the_title_block_a_little_above_its_middle(
    divider: Netlist, library: SymbolLibrary, tmp_path: Path, paper: str
) -> None:
    sheet = Sheet(divider, library, paper=paper)
    draw_divider(sheet)
    sheet.frame((25.4, 38.1), (101.6, 96.52), "Power supply")
    sheet.position_on_page()
    assert sheet.problems() == []
    left, top, right, bottom = free_area(paper)
    x0, y0, x1, y1 = _frame_of(sheet, tmp_path)
    assert left < x0 and x1 < right and top < y0 and y1 < bottom  # inside the border, clear of the title block
    assert abs((x0 + x1) / 2 - (left + right) / 2) <= 0.635
    free = (bottom - top) - (y1 - y0)
    assert abs((y0 - top) - free * 5 / 11) <= 0.635  # gap above : gap below = 5 : 6


def test_everything_moves_by_one_grid_step_multiple(divider: Netlist, library: SymbolLibrary, tmp_path: Path) -> None:
    sheet = Sheet(divider, library)
    draw_divider(sheet)
    sheet.frame((25.4, 38.1), (101.6, 96.52), "Power supply")
    (px, py), (qx, qy) = sheet.wire_points()[0]
    sheet.position_on_page()
    dx, dy = sheet.offset
    assert _frame_of(sheet, tmp_path)[:2] == pytest.approx((25.4 + dx, 38.1 + dy))
    (ax, ay), (bx, by) = sheet.wire_points()[0]
    assert (ax, ay, bx, by) == pytest.approx((px + dx, py + dy, qx + dx, qy + dy))
    assert abs(dx / 1.27 - round(dx / 1.27)) < 1e-6 and abs(dy / 1.27 - round(dy / 1.27)) < 1e-6


def test_placed_pins_follow_the_move(divider: Netlist, library: SymbolLibrary) -> None:
    sheet = Sheet(divider, library)
    u1 = sheet.place("U1", (50.8, 50.8))
    before = u1["IN"]
    sheet.frame((25.4, 38.1), (101.6, 96.52), "Block")
    sheet.position_on_page()
    after = u1["IN"]
    assert after != before
    assert (after[0] - before[0], after[1] - before[1]) == pytest.approx(sheet.offset)


def test_a_frame_too_tall_for_the_space_above_the_title_block_is_refused(
    divider: Netlist, library: SymbolLibrary
) -> None:
    sheet = Sheet(divider, library)
    sheet.frame((0.0, 0.0), (101.6, 160.02), "Tall")
    with pytest.raises(ValueError, match="title block"):
        sheet.position_on_page()


def test_frames_too_large_for_the_page_are_told_to_split_over_more_sheets_not_to_grow_the_paper(
    divider: Netlist, library: SymbolLibrary
) -> None:
    sheet = Sheet(divider, library)
    sheet.frame((0.0, 0.0), (101.6, 160.02), "Tall")
    with pytest.raises(ValueError, match="split the drawing over more sheets of the same size") as refused:
        sheet.position_on_page()
    assert "larger paper" not in str(refused.value)


def test_positioning_needs_a_frame_and_a_known_paper(divider: Netlist, library: SymbolLibrary) -> None:
    with pytest.raises(ValueError, match="frame"):
        Sheet(divider, library).position_on_page()
    sheet = Sheet(divider, library, paper="Letter-ish")
    sheet.frame((0.0, 0.0), (25.4, 25.4), "x")
    with pytest.raises(ValueError, match="Letter-ish"):
        sheet.position_on_page()


def test_notes_are_written_as_a_heading_and_a_body_left_of_the_title_block(
    divider: Netlist, library: SymbolLibrary, tmp_path: Path
) -> None:
    sheet = Sheet(divider, library)
    draw_divider(sheet)
    sheet.notes("Notes", ["R1 and R2 halve VIN.", "C1 filters it."])
    tree = loads(sheet.write(tmp_path / "n.kicad_sch").read_text(encoding="utf-8"))
    texts = {str(t[1]): t for t in _items(tree, "text")}
    assert set(texts) == {"Notes", "R1 and R2 halve VIN.\nC1 filters it."}
    left, top, right, bottom = notes_area("A4")
    for t in texts.values():
        x, y = (float(v) for v in next(i for i in t if head(i) == "at")[1:3])
        assert left < x < right and top < y < bottom


def test_notes_that_do_not_fit_are_refused(divider: Netlist, library: SymbolLibrary) -> None:
    sheet = Sheet(divider, library)
    with pytest.raises(ValueError, match="left of the title block"):
        sheet.notes("Notes", ["x" * 200])
    with pytest.raises(ValueError, match="left of the title block"):
        sheet.notes("Notes", ["line"] * 30)


def test_writing_an_unchanged_sheet_again_leaves_the_file_untouched(
    divider: Netlist, library: SymbolLibrary, tmp_path: Path
) -> None:
    sheet = Sheet(divider, library)
    draw_divider(sheet)
    path = sheet.write(tmp_path / "same.kicad_sch")
    os.utime(path, ns=(1_000_000_000, 1_000_000_000))
    sheet.write(path)
    assert path.stat().st_mtime_ns == 1_000_000_000
    sheet.label("VIN", (38.1, 55.88), rotation=270)  # a second label on the same spot changes the text
    sheet.write(path)
    assert path.stat().st_mtime_ns != 1_000_000_000


def _open_r2(library: SymbolLibrary) -> tuple[Sheet, Any, Any]:
    """R1 and R2 joined at pin 1 as net A; R1.2 is in no net, R2.2 is a single-pin ``unconnected-`` net."""
    netlist = make_netlist(
        {"R1": ("Device:R", "1k"), "R2": ("Device:R", "2k")},
        {"A": {("R1", "1"), ("R2", "1")}, "unconnected-(R2-Pad2)": {("R2", "2")}},
    )
    sheet = Sheet(netlist, library, project="open")
    r1, r2 = sheet.place("R1", (50.8, 50.8)), sheet.place("R2", (63.5, 50.8))
    sheet.wire(r1["1"], (50.8, 43.18), (63.5, 43.18), r2["1"])
    return sheet, r1, r2


def test_no_connect_flags_on_open_pins_are_written(library: SymbolLibrary, tmp_path: Path) -> None:
    sheet, r1, r2 = _open_r2(library)
    sheet.no_connect(r1["2"])
    sheet.no_connect(r2["2"])
    assert sheet.problems() == []
    tree = loads(sheet.write(tmp_path / "nc.kicad_sch").read_text(encoding="utf-8"))
    assert sorted(tuple(map(float, n[1][1:])) for n in _items(tree, "no_connect")) == sorted([r1["2"], r2["2"]])


def test_a_no_connect_on_a_connected_pin_or_on_no_pin_is_a_problem(library: SymbolLibrary) -> None:
    sheet, r1, _ = _open_r2(library)
    sheet.no_connect(r1["1"])
    sheet.no_connect((25.4, 25.4))
    assert sheet.problems() == [
        "no-connect flag on R1.1, which is on net A",
        "no-connect flag at (25.4, 25.4) is on no pin",
    ]


def test_a_no_connect_off_the_grid_is_refused(library: SymbolLibrary) -> None:
    sheet, _, _ = _open_r2(library)
    with pytest.raises(ValueError, match="grid"):
        sheet.no_connect((10.0, 10.0))


def test_a_power_flag_is_written_as_kicads_pwr_flag_and_names_no_net(
    divider: Netlist, library: SymbolLibrary, tmp_path: Path
) -> None:
    sheet = Sheet(divider, library)
    draw_divider(sheet)
    sheet.power_flag((38.1, 55.88), stub=0)
    sheet.power_flag((50.8, 91.44), rotation=180, stub=0)
    assert sheet.problems() == []
    tree = loads(sheet.write(tmp_path / "flags.kicad_sch").read_text(encoding="utf-8"))
    flags = [s for s in _items(tree, "symbol") if _prop(s, "Reference").startswith("#FLG")]
    assert [(_prop(s, "Reference"), _prop(s, "Value"), str(_items(s, "lib_id")[0][1])) for s in flags] == [
        ("#FLG01", "PWR_FLAG", "power:PWR_FLAG"),
        ("#FLG02", "PWR_FLAG", "power:PWR_FLAG"),
    ]
    assert [tuple(map(float, _items(s, "at")[0][1:])) for s in flags] == [(38.1, 55.88, 0.0), (50.8, 91.44, 180.0)]
    assert "power:PWR_FLAG" in [str(s[1]) for s in _items(_items(tree, "lib_symbols")[0], "symbol")]


def test_a_power_flag_that_touches_nothing_or_a_wire_middle_is_a_problem(
    divider: Netlist, library: SymbolLibrary
) -> None:
    sheet = Sheet(divider, library)
    draw_divider(sheet)
    sheet.power_flag((25.4, 25.4), stub=0)
    sheet.power_flag((38.1, 53.34), stub=0)  # the middle of the wire from U1.IN down to the VIN label
    assert sheet.problems() == [
        "power flag at (25.4, 25.4) connects to nothing",
        "power flag at (38.1, 53.34) lies on the middle of a wire",
    ]


def test_a_power_flag_at_a_wire_end_keeps_that_end_from_being_loose(divider: Netlist, library: SymbolLibrary) -> None:
    sheet = Sheet(divider, library)
    draw_divider(sheet)
    sheet.wire((38.1, 55.88), (30.48, 55.88))
    assert sheet.problems() == ["wire end at (30.48, 55.88) is connected to nothing"]
    sheet.power_flag((30.48, 55.88), stub=0)
    assert sheet.problems() == []


def test_a_power_flag_stands_on_a_wire_of_its_own_off_the_line(divider: Netlist, library: SymbolLibrary) -> None:
    sheet = Sheet(divider, library)
    draw_divider(sheet)
    middle = (82.55, 72.39)  # on the wire from R1.2 / R2.1 over to C1
    end = sheet.power_flag(middle)
    assert end == (82.55, 69.85)  # one stub (2.54 mm) up, toward the flag's graphic
    assert (middle, end) in sheet.wire_points()
    assert [(v.at, v.rotation) for v in sheet.geometry().powers if v.flag] == [(end, 0)]
    assert middle in sheet.drawing().junctions  # the stub meets the line in a tee: a dot there
    assert sheet.problems() == []


def test_a_power_flag_on_a_bend_makes_the_bend_a_junction(library: SymbolLibrary) -> None:
    sheet = Sheet(make_netlist({}, {}), library)
    corner = (50.8, 50.8)
    sheet.wire((38.1, 50.8), corner, (50.8, 63.5))
    sheet.power_flag(corner)
    assert sheet.drawing().junctions == [corner]  # three wire ends: the two legs and the flag's wire
    assert [v.at for v in sheet.geometry().powers if v.flag] == [(50.8, 48.26)]


@pytest.mark.parametrize(
    ("rotation", "end"), [(0, (50.8, 48.26)), (90, (48.26, 50.8)), (180, (50.8, 53.34)), (270, (53.34, 50.8))]
)
def test_a_power_flag_s_wire_runs_toward_its_graphic(library: SymbolLibrary, rotation: int, end: Point) -> None:
    sheet = Sheet(make_netlist({}, {}), library)
    assert sheet.power_flag((50.8, 50.8), rotation=rotation) == end
    assert sheet.wire_points() == [((50.8, 50.8), end)]


def _one_resistor(library: SymbolLibrary, *, rotation: int = 0) -> tuple[Sheet, Placed]:
    sheet = Sheet(make_netlist({"R1": ("Device:R", "1k")}, {}), library)
    return sheet, sheet.place("R1", (50.8, 50.8), orient=Orientation(rotation=rotation))


def test_a_power_flag_whose_wire_would_run_into_a_body_is_refused_naming_the_rotation_that_clears_it(
    library: SymbolLibrary,
) -> None:
    sheet, r1 = _one_resistor(library)
    with pytest.raises(
        ValueError,
        match=r"^power flag at \(50\.8, 54\.61\) at rotation 0: its wire would run "
        r"through the body of R1; turn it \(rotation=180\)$",
    ):
        sheet.power_flag(r1["2"])  # R1's lower pin: up runs into the body
    assert (sheet.wire_points(), sheet.content.flags) == ([], [])  # nothing drawn
    assert sheet.power_flag(r1["2"], rotation=180) == (50.8, 57.15)


def test_a_power_flag_whose_wire_would_run_over_a_pin_is_refused(library: SymbolLibrary) -> None:
    sheet, _ = _one_resistor(library, rotation=90)  # lying flat: pin 1's line runs from (46.99, 50.8) to the body
    with pytest.raises(ValueError, match=r"its wire would run over pin R1\.1; turn it \(rotation=180\)$"):
        sheet.power_flag((46.99, 53.34))  # up onto pin 1's tip
    assert sheet.content.flags == []


@pytest.mark.parametrize(
    ("legs", "clears"),
    [
        ([((50.8, 38.1), (50.8, 63.5))], 90),  # a vertical line: up and down run along it, left is clear
        ([((50.8, 38.1), (50.8, 63.5)), ((38.1, 50.8), (50.8, 50.8))], 270),  # and a leg in from the left
    ],
    ids=["line", "tee"],
)
def test_a_power_flag_whose_wire_would_run_along_its_line_is_refused_naming_the_first_clear_turn(
    library: SymbolLibrary, legs: list[tuple[Point, Point]], clears: int
) -> None:
    sheet = Sheet(make_netlist({}, {}), library)
    for a, b in legs:
        sheet.wire(a, b)
    with pytest.raises(
        ValueError,
        match=rf"^power flag at \(50\.8, 50\.8\) at rotation 0: its wire would run along the wire \(50\.8, 38\.1\)-"
        rf"\(50\.8, 63\.5\); turn it \(rotation={clears}\)$",
    ):
        sheet.power_flag((50.8, 50.8))
    assert sheet.power_flag((50.8, 50.8), rotation=clears) != (50.8, 50.8)


def test_a_power_flag_with_no_clear_rotation_is_told_to_draw_its_own_wire(library: SymbolLibrary) -> None:
    sheet = Sheet(make_netlist({}, {}), library)
    sheet.wire((50.8, 38.1), (50.8, 63.5))
    sheet.wire((38.1, 50.8), (63.5, 50.8))
    with pytest.raises(ValueError, match=r"and at every other rotation too; draw its wire yourself and pass stub=0$"):
        sheet.power_flag((50.8, 50.8))


def test_a_flag_whose_wire_meets_nothing_is_named_by_the_flag(library: SymbolLibrary) -> None:
    sheet = Sheet(make_netlist({}, {}), library)
    sheet.power_flag((25.4, 25.4))
    assert sheet.problems() == ["power flag at (25.4, 22.86) connects to nothing: its wire ends loose at (25.4, 25.4)"]


def test_a_loose_wire_off_a_flag_on_a_bend_is_the_wire_s_own_problem(library: SymbolLibrary) -> None:
    sheet, r1 = _one_resistor(library)
    sheet.wire(r1["1"], (50.8, 43.18), (55.88, 43.18))  # R1's pin up to a bend, then on to a loose end
    sheet.power_flag((50.8, 43.18), stub=0)  # on the bend: it reaches R1's net through the wire
    assert sheet.problems() == ["wire end at (55.88, 43.18) is connected to nothing"]


def test_a_power_flag_with_stub_0_stands_on_the_point_and_draws_no_wire(library: SymbolLibrary) -> None:
    sheet = Sheet(make_netlist({}, {}), library)
    assert sheet.power_flag((50.8, 50.8), stub=0) == (50.8, 50.8)
    assert sheet.wire_points() == []
    assert sheet.content.flags == [((50.8, 50.8), 0)]


@pytest.mark.parametrize("stub", [-2.54, 1.0])
def test_a_power_flag_stub_off_the_grid_or_negative_is_refused(library: SymbolLibrary, stub: float) -> None:
    sheet = Sheet(make_netlist({}, {}), library)
    with pytest.raises(ValueError, match=r"^stub "):
        sheet.power_flag((50.8, 50.8), stub=stub)
    assert sheet.wire_points() == []
    assert sheet.content.flags == []


def test_flags_move_with_the_drawing(divider: Netlist, library: SymbolLibrary, tmp_path: Path) -> None:
    sheet = Sheet(divider, library)
    draw_divider(sheet)
    sheet.power_flag((38.1, 55.88), stub=0)
    sheet.frame((25.4, 38.1), (101.6, 96.52), "Power supply")
    sheet.position_on_page()
    dx, dy = sheet.offset
    assert sheet.problems() == []
    tree = loads(sheet.write(tmp_path / "moved.kicad_sch").read_text(encoding="utf-8"))
    flag = next(s for s in _items(tree, "symbol") if _prop(s, "Reference") == "#FLG01")
    assert tuple(map(float, _items(flag, "at")[0][1:3])) == pytest.approx((38.1 + dx, 55.88 + dy))


def test_no_connect_flags_move_with_the_drawing(library: SymbolLibrary, tmp_path: Path) -> None:
    sheet, r1, _ = _open_r2(library)
    sheet.no_connect(r1["2"])
    before = r1["2"]
    sheet.frame((38.1, 38.1), (76.2, 63.5), "Block")
    sheet.position_on_page()
    assert sheet.problems() == []
    tree = loads(sheet.write(tmp_path / "moved.kicad_sch").read_text(encoding="utf-8"))
    dx, dy = sheet.offset
    [nc] = _items(tree, "no_connect")
    assert tuple(map(float, nc[1][1:])) == pytest.approx((before[0] + dx, before[1] + dy))


def test_annotate_names_a_net_without_joining_anything_and_is_written_above_its_point(
    divider: Netlist, library: SymbolLibrary, tmp_path: Path
) -> None:
    sheet = Sheet(divider, library)
    draw_divider(sheet)
    before = sheet.drawing()
    sheet.annotate("VREF", (76.2, 72.39))  # on the R1/R2 joint's wire: a name, not a label
    assert sheet.drawing() == before
    assert sheet.problems() == []
    assert sheet.annotations() == [("VREF", (76.2, 72.39))]
    tree = loads(sheet.write(tmp_path / "t.kicad_sch").read_text(encoding="utf-8"))
    (text,) = (t for t in _items(tree, "text") if t[1] == "VREF")
    assert [float(v) for v in next(i for i in text if head(i) == "at")[1:3]] == pytest.approx([76.2, 72.39])
    effects = next(i for i in text if head(i) == "effects")
    assert next(i for i in effects if head(i) == "justify")[1:] == [Symbol("left"), Symbol("bottom")]
    assert not _items(tree, "label")[2:]  # the two VIN labels of the drawing, no third


def test_annotation_moves_with_the_drawing_and_refuses_a_point_off_the_grid(
    divider: Netlist, library: SymbolLibrary
) -> None:
    sheet = Sheet(divider, library)
    draw_divider(sheet)
    sheet.annotate("VREF", (76.2, 72.39))
    sheet.frame((25.4, 38.1), (101.6, 96.52), "Divider")
    sheet.position_on_page()
    dx, dy = sheet.offset
    ((name, (x, y)),) = sheet.annotations()
    assert name == "VREF" and (x, y) == pytest.approx((76.2 + dx, 72.39 + dy))
    with pytest.raises(ValueError, match=r"off the 1\.27 mm connection grid"):
        sheet.annotate("VREF", (1.0, 0.0))


def _label_in(sheet: Sheet) -> None:
    sheet.label("IN", (38.1, 50.8))


def _hierarchical_in(sheet: Sheet) -> None:
    sheet.hierarchical_label("IN", (38.1, 50.8))


def _power_vcc(sheet: Sheet) -> None:
    sheet.power("VCC", (38.1, 50.8))


@pytest.mark.parametrize(
    ("draw", "named"),
    [
        (_label_in, "the label IN"),
        (_hierarchical_in, "the hierarchical label IN"),
        (_power_vcc, "the power symbol VCC"),
    ],
    ids=["label", "hierarchical-label", "power-symbol"],
)
def test_a_power_flag_whose_wire_would_leave_a_label_or_power_symbol_on_a_junction_is_refused(
    library: SymbolLibrary, draw: Callable[[Sheet], None], named: str
) -> None:
    """The label stands at a wire's free end; the flag's wire there would make it sit where two wires meet."""
    sheet = Sheet(make_netlist({}, {}), library)
    sheet.wire((25.4, 50.8), (38.1, 50.8))
    draw(sheet)
    with pytest.raises(
        ValueError,
        match=rf"^power flag at \(38\.1, 50\.8\): {named} stands there, and the flag's wire would leave it where two "
        r"or more wires meet; put the flag on the line beside it$",
    ):
        sheet.power_flag((38.1, 50.8))
    assert (sheet.wire_points(), sheet.content.flags) == ([((25.4, 50.8), (38.1, 50.8))], [])
    assert sheet.power_flag((38.1, 50.8), stub=0) == (38.1, 50.8)  # a generator that draws the flag's wire itself


def _margin_findings(sheet: Sheet) -> list[str]:
    return [f.message for f in sheet.lint() if f.rule == "frame-margin"]


def test_a_frame_squeezed_against_the_border_and_the_title_block_is_reported_with_both_margins(
    divider: Netlist, library: SymbolLibrary
) -> None:
    # A4's drawing space is 154 mm high; a 149.86 mm frame leaves about 2 mm above and below it
    sheet = Sheet(divider, library)
    sheet.frame((0.0, 0.0), (101.6, 149.86), "Tall")
    sheet.position_on_page()
    found = _margin_findings(sheet)
    assert len(found) == 2, found
    assert any("above" in m and "border" in m for m in found), found
    assert any("below" in m and "title block" in m for m in found), found


def test_a_frame_with_room_above_and_below_is_not_reported(divider: Netlist, library: SymbolLibrary) -> None:
    sheet = Sheet(divider, library)
    sheet.frame((25.4, 38.1), (101.6, 96.52), "Power supply")
    sheet.position_on_page()
    assert _margin_findings(sheet) == []


def test_the_frame_margin_is_judged_against_the_page_the_sheet_is_drawn_on(
    divider: Netlist, library: SymbolLibrary
) -> None:
    # the same 149.86 mm frame fits A3's 233 mm drawing space with room to spare
    sheet = Sheet(divider, library, paper="A3")
    sheet.frame((0.0, 0.0), (101.6, 149.86), "Tall")
    sheet.position_on_page()
    assert _margin_findings(sheet) == []
