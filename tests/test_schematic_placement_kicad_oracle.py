"""KiCad reads what the placement helpers draw as the netlist they were given.

The power block (connector, fuse, diode, input shunts, regulator, output capacitors, LED) and a
small MCU block (decoupling, a pull-up, a pull-down, a hierarchical label, a ground pin) are
drawn with the helpers only, from two points: where the chain starts and where the MCU sits.
kicad-cli exports the netlist of each written sheet, and its joined pin groups must equal the
netlist's. ERC on the power block, with power flags placed from the returned rails, must report
no error. The MCU sheet stands alone, so ERC rightly reports its undriven rails and its
hierarchical label without a parent; it is checked by its netlist only.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from kicad_fixtures import kicad_cli, needs_kicad_cli
from placement_fixtures import mcu_block, power_block

from kicad_skill.schematic import Layout, Netlist, PinRef, Sheet, SymbolLibrary, hang, read_netlist

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = needs_kicad_cli


def _groups(netlist: Netlist) -> set[frozenset[PinRef]]:
    return {frozenset(p for p in pins if not p[0].startswith("#")) for pins in netlist.nets.values() if len(pins) > 1}


def _exported(sch: Path) -> Netlist:
    out = sch.with_suffix(".net")
    kicad_cli("sch", "export", "netlist", "--format", "kicadsexpr", "-o", str(out), str(sch))
    return read_netlist(out)


def _erc(sch: Path) -> list[tuple[str, str]]:
    report = sch.with_suffix(".erc.json")
    kicad_cli("sch", "erc", "--format", "json", "--severity-all", "-o", str(report), str(sch))
    data = json.loads(report.read_text(encoding="utf-8"))
    return sorted((v["severity"], v["type"]) for s in data["sheets"] for v in s["violations"])


def draw_power(sheet: Sheet) -> None:
    """The power block from one start point; the flags go where the returned line says the nets are."""
    layout = Layout(sheet)
    line = layout.chain(
        ["J1", "F1", "D1", hang("D2", "C1", "C2"), "U1", hang("C3", "C4", ("R1", "D3"))], start=(0.0, 0.0)
    )
    assert line.ground is not None
    sheet.power_flag((line.parts["D2"]["K"][0], line.rails["VIN"].y))  # VIN enters through J1
    sheet.power_flag((line.ground.x0, line.ground.y), rotation=180)  # so does GND
    layout.frame("Power supply")
    sheet.position_on_page()


def draw_mcu(sheet: Sheet) -> None:
    """The MCU block from one anchor point."""
    layout = Layout(sheet)
    u2 = layout.part("U2", (0.0, 0.0))
    layout.decouple("U2", "VCC", ["C5", "C6"], side="left")
    layout.power_pin("U2", "GND")
    layout.pull("R4", u2["5"])
    layout.pull("R5", u2["1"])
    layout.edge_label("PWM_OUT", u2["6"])
    for pin in layout.pins("U2", "right"):
        if pin not in mcu_block().parts["U2"].pins:
            sheet.no_connect(u2[pin])
    layout.frame("MCU")
    sheet.position_on_page()


def test_kicad_reads_the_power_block_drawn_by_the_helpers_as_its_netlist(
    library: SymbolLibrary, tmp_path: Path
) -> None:
    netlist = power_block()
    sheet = Sheet(netlist, library, project="power")
    draw_power(sheet)
    assert sheet.problems() == []
    sch = sheet.write(tmp_path / "power.kicad_sch")
    assert _groups(_exported(sch)) == _groups(netlist)
    errors = [kind for severity, kind in _erc(sch) if severity == "error"]
    assert errors == []


def test_kicad_erc_finds_every_rail_driven_once_chain_places_the_flags(library: SymbolLibrary, tmp_path: Path) -> None:
    sheet = Sheet(power_block(), library, project="flags")
    layout = Layout(sheet)
    layout.chain(
        ["J1", "F1", "D1", hang("D2", "C1", "C2"), "U1", hang("C3", "C4", ("R1", "D3"))], start=(0.0, 0.0), flags=True
    )
    layout.frame("Power supply")
    sheet.position_on_page()
    sch = sheet.write(tmp_path / "flags.kicad_sch")
    assert [kind for severity, kind in _erc(sch) if severity == "error"] == []


def test_kicad_reads_the_mcu_block_drawn_by_the_helpers_as_its_netlist(library: SymbolLibrary, tmp_path: Path) -> None:
    netlist = mcu_block()
    sheet = Sheet(netlist, library, project="mcu")
    draw_mcu(sheet)
    assert sheet.problems() == []
    sch = sheet.write(tmp_path / "mcu.kicad_sch")
    assert _groups(_exported(sch)) == _groups(netlist)
