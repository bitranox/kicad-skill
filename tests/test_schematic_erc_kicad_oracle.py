"""KiCad's ERC on a written sheet: power flags drive a net, no-connect flags mark a pin meant to stay open.

Each test runs ERC on the same drawing without and with the flags: the run without them must
report the violation (so the check can fail), the run with them must not. Violations are
compared by their type, never by their text, which KiCad prints in the user's language.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from kicad_fixtures import kicad_cli, make_netlist, needs_kicad_cli
from test_schematic_kicad_oracle import draw_twisted

from kicad_skill.schematic import Netlist, Sheet, SymbolLibrary, read_netlist

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = needs_kicad_cli


def _erc_types(sch: Path) -> list[str]:
    report = sch.with_suffix(".erc.json")
    kicad_cli("sch", "erc", "--format", "json", "-o", str(report), str(sch))
    data = json.loads(report.read_text(encoding="utf-8"))
    return sorted(v["type"] for s in data["sheets"] for v in s["violations"])


def _twisted(divider: Netlist, library: SymbolLibrary, *, flags: bool) -> Sheet:
    sheet = Sheet(divider, library, project="flags" if flags else "noflags")
    draw_twisted(sheet)
    if flags:
        # stub=0: each flag on the point itself, so the drawing ERC judges is the one without flags plus the flags
        sheet.power_flag((20.32, 55.88), stub=0)  # on VIN, at the end of R1's wire, where its label sits
        sheet.power_flag((63.5, 91.44), stub=0)  # on GND, at C1's power symbol
    return sheet


def test_power_flags_on_the_undriven_nets_clear_power_pin_not_driven(
    divider: Netlist, library: SymbolLibrary, tmp_path: Path
) -> None:
    bare = _twisted(divider, library, flags=False).write(tmp_path / "bare.kicad_sch")
    assert _erc_types(bare).count("power_pin_not_driven") == 2  # VIN at U1.IN and GND at a power symbol

    flagged = _twisted(divider, library, flags=True)
    assert flagged.problems() == []
    sch = flagged.write(tmp_path / "flagged.kicad_sch")
    assert "power_pin_not_driven" not in _erc_types(sch)


def test_a_power_flag_joins_its_net_and_names_no_net(divider: Netlist, library: SymbolLibrary, tmp_path: Path) -> None:
    sch = _twisted(divider, library, flags=True).write(tmp_path / "flagged.kicad_sch")
    out = tmp_path / "flagged.net"
    kicad_cli("sch", "export", "netlist", "--format", "kicadsexpr", "-o", str(out), str(sch))
    exported = read_netlist(out)
    groups = {frozenset(p for p in pins if not p[0].startswith("#")) for pins in exported.nets.values()}
    assert {pins for pins in divider.nets.values() if len(pins) > 1} <= groups
    assert not [name for name in exported.nets if "PWR_FLAG" in name]


def _open_pins(library: SymbolLibrary, *, no_connects: bool) -> Sheet:
    """R1.1 and R2.1 joined as net A; R1.2 is in no net, R2.2 is KiCad's single-pin ``unconnected-`` net."""
    netlist = make_netlist(
        {"R1": ("Device:R", "1k"), "R2": ("Device:R", "2k")},
        {"A": {("R1", "1"), ("R2", "1")}, "unconnected-(R2-Pad2)": {("R2", "2")}},
    )
    sheet = Sheet(netlist, library, project="nc" if no_connects else "open")
    r1, r2 = sheet.place("R1", (50.8, 50.8)), sheet.place("R2", (63.5, 50.8))
    sheet.wire(r1["1"], (50.8, 43.18), (63.5, 43.18), r2["1"])
    if no_connects:
        sheet.no_connect(r1["2"])
        sheet.no_connect(r2["2"])
    return sheet


def test_no_connect_flags_on_the_open_pins_clear_pin_not_connected(library: SymbolLibrary, tmp_path: Path) -> None:
    bare = _open_pins(library, no_connects=False).write(tmp_path / "open.kicad_sch")
    assert _erc_types(bare).count("pin_not_connected") == 2

    flagged = _open_pins(library, no_connects=True)
    assert flagged.problems() == []
    sch = flagged.write(tmp_path / "nc.kicad_sch")
    assert [t for t in _erc_types(sch) if t.startswith(("pin_not", "no_connect"))] == []
