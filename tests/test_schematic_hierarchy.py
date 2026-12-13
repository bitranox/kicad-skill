"""A design of several sheets: hierarchical labels, the sheet symbols on the root, and the whole-design check."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any, Literal, cast

import pytest
from kicad_fixtures import needs_library

from kicad_skill.domain.sexpr import head, loads
from kicad_skill.guard import Verdict, WriteRefusedError
from kicad_skill.schematic import (
    Netlist,
    Schematic,
    Sheet,
    SheetError,
    SheetLayout,
    SheetPin,
    SheetSymbol,
    SymbolLibrary,
    name_problems,
)

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = needs_library

Link = Literal["wire", "split", "cross"]


def draw_regulator(sheet: Sheet) -> None:
    """U1 with its input brought in as the hierarchical label VIN; flags tell ERC VIN and GND are fed."""
    u1 = sheet.place("U1", (50.8, 50.8))
    sheet.wire(u1["IN"], (38.1, 50.8))
    sheet.hierarchical_label("VIN", (38.1, 50.8), shape="input", rotation=180)
    sheet.power_flag((40.64, 50.8))  # on the line beside VIN, so the label stays at its wire's free end
    sheet.power("+5V", u1["OUT"])
    sheet.power("GND", u1["GND"])
    sheet.power_flag(u1["GND"], stub=0)  # on the pin, beside GND: a wire up would run over the pin into U1


def draw_divider_sheet(sheet: Sheet, *, by_name: bool = False) -> None:
    """R1 and R2 between VIN (an input) and GND; their middle leaves the sheet as the output OUT.

    With ``by_name`` no wire joins R1.2 and R2.1: a local label OUT sits on R1.2 and the
    hierarchical label OUT on R2.1, so only the shared name joins them.
    """
    r1, r2 = sheet.place("R1", (76.2, 63.5)), sheet.place("R2", (76.2, 81.28))
    sheet.wire(r1["1"], (76.2, 55.88))
    sheet.hierarchical_label("VIN", (76.2, 55.88), rotation=90)
    if by_name:
        sheet.label("OUT", r1["2"])
        sheet.hierarchical_label("OUT", r2["1"], shape="output")
    else:
        sheet.wire(r1["2"], r2["1"])
        sheet.wire((76.2, 72.39), (88.9, 72.39))
        sheet.hierarchical_label("OUT", (88.9, 72.39), shape="output")
    sheet.power("GND", r2["2"])


def draw_design(design: Schematic, *, link: Link = "wire", by_name: bool = False) -> tuple[SheetSymbol, SheetSymbol]:
    """The divider netlist on three sheets: U1 on ``regulator``, R1 and R2 on ``divider``, C1 on the root.

    ``link`` says how the root joins the VIN pins of the two sheet symbols: ``wire`` correctly,
    ``split`` through two labels of different names (each sheet is fine, the design is not), and
    ``cross`` by wiring the regulator's VIN to the divider's OUT. ``by_name`` is passed to
    ``draw_divider_sheet``.
    """
    regulator, divider = design.new_sheet(title="Regulator"), design.new_sheet(title="Divider")
    draw_regulator(regulator)
    draw_divider_sheet(divider, by_name=by_name)
    reg = design.add_sheet(regulator, name="regulator", file="regulator.kicad_sch", at=(25.4, 25.4))
    div = design.add_sheet(divider, name="divider", file="divider.kicad_sch", at=(76.2, 25.4))
    root = design.root
    c1 = root.place("C1", (127.0, 50.8))
    root.wire(div["OUT"], (127.0, div["OUT"][1]), c1["1"])
    root.power("GND", c1["2"])
    y = reg["VIN"][1]
    if link == "wire":
        root.wire(reg["VIN"], (20.32, y), (20.32, 45.72), (71.12, 45.72), (71.12, y), div["VIN"])
    elif link == "split":
        root.wire(reg["VIN"], (20.32, y))
        root.label("VIN_A", (20.32, y), rotation=180)
        root.wire(div["VIN"], (71.12, y))
        root.label("VIN_B", (71.12, y), rotation=180)
    else:
        root.wire(reg["VIN"], (20.32, y), (20.32, 20.32), (106.68, 20.32), (106.68, y))
        root.wire(div["VIN"], (71.12, y))
        root.label("VIN", (71.12, y), rotation=180)
    return reg, div


def _items(tree: Any, name: str) -> list[Any]:
    return [x for x in tree if head(x) == name]


def _prop(node: Any, name: str) -> str:
    return next(str(p[2]) for p in _items(node, "property") if p[1] == name)


def _uuids(tree: Any) -> list[str]:
    if not isinstance(tree, list):
        return []
    node = cast("list[Any]", tree)
    found = [str(node[1])] if head(node) == "uuid" else []
    return found + [u for child in node for u in _uuids(child)]


# -- hierarchical labels on a sheet --------------------------------------------------------------


def test_a_hierarchical_label_off_the_grid_or_of_an_unknown_shape_is_refused(
    divider: Netlist, library: SymbolLibrary
) -> None:
    sheet = Sheet(divider, library)
    with pytest.raises(ValueError, match="grid"):
        sheet.hierarchical_label("VIN", (10.0, 10.0))
    with pytest.raises(ValueError, match=r"shape 'in' is not one of input, output, bidirectional, tri_state, passive"):
        sheet.hierarchical_label("VIN", (10.16, 10.16), shape=cast("Any", "in"))


def test_a_hierarchical_label_is_the_off_sheet_link_a_net_continuing_elsewhere_needs(
    divider: Netlist, library: SymbolLibrary
) -> None:
    sheet = Sheet(divider, library)
    u1 = sheet.place("U1", (50.8, 50.8))
    sheet.wire(u1["IN"], (38.1, 50.8))
    sheet.power("+5V", u1["OUT"])
    sheet.power("GND", u1["GND"])
    assert sheet.problems() == [
        "wire end at (38.1, 50.8) is connected to nothing",
        "net VIN continues off this sheet but carries no label here",
    ]
    sheet.hierarchical_label("VIN", (38.1, 50.8), rotation=180)
    assert sheet.problems() == []


def test_hierarchical_labels_are_listed_once_per_name_with_the_first_shape(
    divider: Netlist, library: SymbolLibrary
) -> None:
    sheet = Sheet(divider, library)
    sheet.hierarchical_label("VIN", (10.16, 10.16))
    sheet.hierarchical_label("OUT", (20.32, 10.16), shape="output")
    sheet.hierarchical_label("VIN", (30.48, 10.16), shape="bidirectional")
    assert sheet.hierarchical_labels() == {"VIN": "input", "OUT": "output"}


def test_a_hierarchical_label_is_written_with_its_shape(
    divider: Netlist, library: SymbolLibrary, tmp_path: Path
) -> None:
    sheet = Sheet(divider, library, project="hl")
    draw_divider_sheet(sheet)
    text = sheet.text()
    tree = loads(text)
    labels = {str(h[1]): h for h in _items(tree, "hierarchical_label")}
    assert sorted(labels) == ["OUT", "VIN"]
    assert [str(x) for x in _items(labels["OUT"], "shape")[0]] == ["shape", "output"]
    assert [float(v) for v in _items(labels["VIN"], "at")[0][1:]] == [76.2, 55.88, 90.0]
    assert _items(tree, "label") == []
    assert len(set(_uuids(tree))) == len(_uuids(tree))


# -- sheet symbols on the root -------------------------------------------------------------------


def test_sheet_pins_come_from_the_hierarchical_labels_inputs_left_outputs_right_on_the_grid(
    divider: Netlist, library: SymbolLibrary
) -> None:
    design = Schematic(divider, library, project="pins")
    child = design.new_sheet()
    draw_divider_sheet(child)
    child.hierarchical_label("SENSE", (101.6, 101.6), shape="passive")
    child.hierarchical_label("EN", (101.6, 104.14), shape="bidirectional")
    box = design.add_sheet(child, name="divider", file="divider.kicad_sch", at=(76.2, 25.4))
    assert box.pins == [
        SheetPin("VIN", "input", "left", (76.2, 27.94)),
        SheetPin("OUT", "output", "right", (101.6, 27.94)),
        SheetPin("SENSE", "passive", "left", (76.2, 30.48)),
        SheetPin("EN", "bidirectional", "right", (101.6, 30.48)),
    ]
    assert box.size == (25.4, 10.16)
    assert box["OUT"] == (101.6, 27.94)
    with pytest.raises(KeyError, match="divider has no sheet pin 'GND'; it has: VIN, OUT, SENSE, EN"):
        box["GND"]


def test_a_sheet_pin_can_be_put_on_the_other_side_and_a_long_list_makes_the_box_taller(
    divider: Netlist, library: SymbolLibrary
) -> None:
    design = Schematic(divider, library, project="sides")
    child = design.new_sheet()
    for i in range(5):
        child.hierarchical_label(f"IN{i}", (10.16, 10.16 + 2.54 * i))
    box = design.add_sheet(
        child, name="c", file="c.kicad_sch", at=(25.4, 25.4), layout=SheetLayout(sides={"IN4": "right"})
    )
    assert [(p.name, p.side, p.at) for p in box.pins] == [
        ("IN0", "left", (25.4, 27.94)),
        ("IN1", "left", (25.4, 30.48)),
        ("IN2", "left", (25.4, 33.02)),
        ("IN3", "left", (25.4, 35.56)),
        ("IN4", "right", (50.8, 27.94)),
    ]
    assert box.size == (25.4, 12.7)


def test_a_sheet_symbol_off_the_grid_too_small_or_naming_an_unknown_pin_is_refused(
    divider: Netlist, library: SymbolLibrary
) -> None:
    design = Schematic(divider, library, project="refuse")
    child = design.new_sheet()
    child.hierarchical_label("A", (10.16, 10.16))
    child.hierarchical_label("B", (10.16, 12.7))
    with pytest.raises(ValueError, match="grid"):
        design.add_sheet(child, name="c", file="c.kicad_sch", at=(25.0, 25.4))
    with pytest.raises(ValueError, match=r"needs at least 7.62 mm of height for 2 pins on one side"):
        design.add_sheet(child, name="c", file="c.kicad_sch", at=(25.4, 25.4), layout=SheetLayout(size=(25.4, 5.08)))
    with pytest.raises(ValueError, match="grid"):
        design.add_sheet(child, name="c", file="c.kicad_sch", at=(25.4, 25.4), layout=SheetLayout(size=(25.0, 10.16)))
    with pytest.raises(ValueError, match="sides name C, which the sheet has no hierarchical label for"):
        design.add_sheet(child, name="c", file="c.kicad_sch", at=(25.4, 25.4), layout=SheetLayout(sides={"C": "left"}))


def test_a_child_from_another_project_or_netlist_and_clashing_names_or_files_are_refused(
    divider: Netlist, library: SymbolLibrary
) -> None:
    design = Schematic(divider, library, project="refuse")
    with pytest.raises(ValueError, match="project 'other'"):
        design.add_sheet(Sheet(divider, library, project="other"), name="a", file="a.kicad_sch", at=(0.0, 0.0))
    with pytest.raises(ValueError, match="netlist"):
        design.add_sheet(Sheet(Netlist({}, {}), library, project="refuse"), name="a", file="a.kicad_sch", at=(0, 0))
    first = design.new_sheet()
    design.add_sheet(first, name="a", file="a.kicad_sch", at=(0.0, 0.0))
    for again in (first, design.root):
        with pytest.raises(ValueError, match="already part of the design"):
            design.add_sheet(again, name="z", file="z.kicad_sch", at=(50.8, 0.0))
    with pytest.raises(ValueError, match="a sheet named 'a'"):
        design.add_sheet(design.new_sheet(), name="a", file="b.kicad_sch", at=(25.4, 0.0))
    with pytest.raises(ValueError, match=r"a\.kicad_sch"):
        design.add_sheet(design.new_sheet(), name="b", file="a.kicad_sch", at=(25.4, 0.0))
    for bad in ("sub/b.kicad_sch", "b.sch", ".kicad_sch"):
        with pytest.raises(ValueError, match="file"):
            design.add_sheet(design.new_sheet(), name="b", file=bad, at=(25.4, 0.0))
    for bad in ("", "x/y"):
        with pytest.raises(ValueError, match="name"):
            design.add_sheet(design.new_sheet(), name=bad, file="b.kicad_sch", at=(25.4, 0.0))


def test_positioning_the_root_moves_the_sheet_symbols_and_their_pins(divider: Netlist, library: SymbolLibrary) -> None:
    design = Schematic(divider, library, project="move")
    reg, div = draw_design(design)
    before = div["OUT"]
    design.root.frame((12.7, 12.7), (139.7, 63.5), "Top level")
    design.root.position_on_page()
    dx, dy = design.root.offset
    assert div["OUT"] == pytest.approx((before[0] + dx, before[1] + dy))
    assert reg.at == pytest.approx((25.4 + dx, 25.4 + dy))
    assert design.problems() == []


# -- the design's checks -------------------------------------------------------------------------


@pytest.mark.parametrize("by_name", [False, True])
def test_a_correct_design_has_no_problems(divider: Netlist, library: SymbolLibrary, by_name: bool) -> None:
    design = Schematic(divider, library, project="ok")
    draw_design(design, by_name=by_name)
    assert design.problems() == []


def test_an_unwired_sheet_pin_is_a_problem_of_the_root(divider: Netlist, library: SymbolLibrary) -> None:
    design = Schematic(divider, library, project="unwired")
    regulator, divider_sheet = design.new_sheet(), design.new_sheet()
    draw_regulator(regulator)
    draw_divider_sheet(divider_sheet)
    design.add_sheet(regulator, name="regulator", file="regulator.kicad_sch", at=(25.4, 25.4))
    design.add_sheet(divider_sheet, name="divider", file="divider.kicad_sch", at=(76.2, 25.4))
    problems = design.problems()
    assert "root sheet: sheet pin regulator/VIN at (25.4, 27.94) is not wired" in problems
    assert "root sheet: sheet pin divider/OUT at (101.6, 27.94) is not wired" in problems


def test_a_sheet_pin_on_the_wrong_net_is_a_problem_of_the_root(divider: Netlist, library: SymbolLibrary) -> None:
    design = Schematic(divider, library, project="cross")
    draw_design(design, link="cross")
    assert "root sheet: sheet pin regulator/VIN sits on net OUT (C1.1)" in design.problems()


def test_a_missing_link_between_sheets_is_found_by_the_whole_design_check(
    divider: Netlist, library: SymbolLibrary
) -> None:
    design = Schematic(divider, library, project="split")
    draw_design(design, link="split")
    assert design.problems() == ["design: the netlist joins R1.1, U1.1 (net VIN); the sheets do not"]


def test_a_wrong_link_between_sheets_is_found_by_the_whole_design_check(
    divider: Netlist, library: SymbolLibrary
) -> None:
    design = Schematic(divider, library, project="cross")
    draw_design(design, link="cross")
    problems = design.problems()
    assert "design: the sheets join C1.1, R1.2, R2.1, U1.1 (nets OUT and VIN); the netlist does not" in problems
    assert "design: the netlist joins C1.1, R1.2, R2.1 (net OUT); the sheets do not" in problems
    assert "design: the netlist joins R1.1, U1.1 (net VIN); the sheets do not" in problems


def test_a_hierarchical_label_without_a_sheet_pin_is_a_problem(divider: Netlist, library: SymbolLibrary) -> None:
    design = Schematic(divider, library, project="late")
    _, div = draw_design(design)
    child = next(sheet for symbol, sheet in design.children if symbol is div)
    child.hierarchical_label("SPARE", (101.6, 101.6))
    assert "sheet divider: hierarchical label SPARE has no sheet pin on the root" in design.problems()


def test_names_are_compared_in_both_directions() -> None:
    pins = [SheetPin("VIN", "input", "left", (0.0, 2.54)), SheetPin("EN", "input", "left", (0.0, 5.08))]
    assert name_problems("ctl", pins, {"VIN": "input", "SPARE": "output"}) == [
        "sheet ctl: hierarchical label SPARE has no sheet pin on the root",
        "root sheet: sheet pin ctl/EN has no hierarchical label on sheet ctl",
    ]


def test_a_part_on_two_sheets_or_on_none_is_a_problem(divider: Netlist, library: SymbolLibrary) -> None:
    design = Schematic(divider, library, project="parts")
    draw_design(design)
    design.root.place("R1", (152.4, 101.6))
    problems = design.problems()
    assert "design: R1 unit 1 is placed on sheets root and divider" in problems
    design = Schematic(divider, library, project="none")
    regulator = design.new_sheet()
    draw_regulator(regulator)
    design.add_sheet(regulator, name="regulator", file="regulator.kicad_sch", at=(25.4, 25.4))
    assert {"design: C1 is on no sheet", "design: R1 is on no sheet", "design: R2 is on no sheet"} <= set(
        design.problems()
    )


def test_a_problem_on_a_child_sheet_names_the_sheet(divider: Netlist, library: SymbolLibrary) -> None:
    design = Schematic(divider, library, project="child")
    _, div = draw_design(design)
    child = next(sheet for symbol, sheet in design.children if symbol is div)
    child.wire((25.4, 25.4), (30.48, 25.4))
    assert "sheet divider: wire end at (25.4, 25.4) is connected to nothing" in design.problems()


# -- writing ---------------------------------------------------------------------------------------


def _written(design: Schematic, folder: Path) -> dict[str, Any]:
    paths = design.write(folder / "top.kicad_sch")
    return {p.name: loads(p.read_text(encoding="utf-8")) for p in paths}


def test_the_design_is_written_as_a_root_file_and_one_file_per_sheet(
    divider: Netlist, library: SymbolLibrary, tmp_path: Path
) -> None:
    design = Schematic(divider, library, project="demo", title="Divider")
    draw_design(design)
    trees = _written(design, tmp_path)
    assert sorted(trees) == ["divider.kicad_sch", "regulator.kicad_sch", "top.kicad_sch"]
    root = trees["top.kicad_sch"]
    root_uuid = str(_items(root, "uuid")[0][1])
    sheets = {_prop(s, "Sheetname"): s for s in _items(root, "sheet")}
    assert {name: _prop(s, "Sheetfile") for name, s in sheets.items()} == {
        "regulator": "regulator.kicad_sch",
        "divider": "divider.kicad_sch",
    }
    pins = [
        (str(p[1]), str(p[2]), [float(v) for v in _items(p, "at")[0][1:]]) for p in _items(sheets["divider"], "pin")
    ]
    assert pins == [("VIN", "input", [76.2, 27.94, 180.0]), ("OUT", "output", [101.6, 27.94, 0.0])]
    pages = [_items(s, "instances")[0][1][2] for s in sheets.values()]
    assert [(str(p[1]), str(p[2][1])) for p in pages] == [(f"/{root_uuid}", "2"), (f"/{root_uuid}", "3")]
    assert [str(x) for x in _items(root, "sheet_instances")[0][1][:2]] == ["path", "/"]
    for name, sheet in sheets.items():
        child = trees[f"{name}.kicad_sch"]
        sheet_uuid = str(_items(sheet, "uuid")[0][1])
        paths = {str(_items(s, "instances")[0][1][2][1]) for s in _items(child, "symbol")}
        assert paths == {f"/{root_uuid}/{sheet_uuid}"}
        assert _items(child, "sheet_instances") == []
        assert str(_items(child, "uuid")[0][1]) not in (root_uuid, sheet_uuid)


def test_uuids_and_power_references_are_unique_across_the_design(
    divider: Netlist, library: SymbolLibrary, tmp_path: Path
) -> None:
    design = Schematic(divider, library, project="unique")
    draw_design(design)
    trees = _written(design, tmp_path)
    uuids = [u for tree in trees.values() for u in _uuids(tree)]
    assert len(uuids) == len(set(uuids))
    refs = [_prop(s, "Reference") for tree in trees.values() for s in _items(tree, "symbol")]
    hidden = sorted(r for r in refs if r.startswith("#"))
    assert hidden == ["#FLG01", "#FLG02", "#PWR01", "#PWR02", "#PWR03", "#PWR04"]


def test_a_design_with_problems_writes_nothing(divider: Netlist, library: SymbolLibrary, tmp_path: Path) -> None:
    design = Schematic(divider, library, project="bad")
    draw_design(design, link="split")
    with pytest.raises(SheetError, match=r"the netlist joins R1\.1, U1\.1"):
        design.write(tmp_path / "top.kicad_sch")
    assert list(tmp_path.iterdir()) == []


def test_a_root_file_name_used_by_a_sheet_is_refused(divider: Netlist, library: SymbolLibrary, tmp_path: Path) -> None:
    design = Schematic(divider, library, project="clash")
    draw_design(design)
    with pytest.raises(ValueError, match=r"divider\.kicad_sch"):
        design.write(tmp_path / "divider.kicad_sch")


def test_a_lock_on_any_file_of_the_design_refuses_every_write(
    divider: Netlist, library: SymbolLibrary, tmp_path: Path
) -> None:
    design = Schematic(divider, library, project="locked")
    draw_design(design)
    (tmp_path / "~divider.kicad_sch.lck").write_text('{"hostname":"lab","username":"ann"}', encoding="utf-8")
    with pytest.raises(WriteRefusedError) as refused:
        design.write(tmp_path / "top.kicad_sch")
    assert refused.value.decision.verdict is Verdict.REFUSE_LOCKED
    assert sorted(p.name for p in tmp_path.iterdir()) == ["~divider.kicad_sch.lck"]


def test_a_lock_on_the_root_refuses_a_change_to_a_sheet_alone(
    divider: Netlist, library: SymbolLibrary, tmp_path: Path
) -> None:
    design = Schematic(divider, library, project="rootlock")
    _, div = draw_design(design)
    root = design.write(tmp_path / "top.kicad_sch")[0]
    (tmp_path / "~top.kicad_sch.lck").write_text('{"hostname":"lab","username":"ann"}', encoding="utf-8")
    child = next(sheet for symbol, sheet in design.children if symbol is div)
    child.frame((63.5, 50.8), (101.6, 91.44), "Divider")  # only divider.kicad_sch changes
    before = (tmp_path / "divider.kicad_sch").read_bytes()
    with pytest.raises(WriteRefusedError):
        design.write(root)
    assert (tmp_path / "divider.kicad_sch").read_bytes() == before


def test_writing_an_unchanged_design_again_leaves_every_file_untouched(
    divider: Netlist, library: SymbolLibrary, tmp_path: Path
) -> None:
    design = Schematic(divider, library, project="same")
    draw_design(design)
    paths = design.write(tmp_path / "top.kicad_sch")
    for path in paths:
        os.utime(path, ns=(1_000_000_000, 1_000_000_000))
    assert design.write(tmp_path / "top.kicad_sch") == paths
    assert {p.stat().st_mtime_ns for p in paths} == {1_000_000_000}
