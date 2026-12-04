"""KiCad itself reads a written design of three sheets the way the whole-design check does.

kicad-cli exports the netlist of the root file, following the sheet symbols into the sheet files;
its pin groups must equal the board netlist's. ERC on the root must report no violation beyond
the two the test setup causes on any sheet: the footprints name a library (``FP``) no table
lists, and the test session gives KiCad no symbol library table. The PDF export must hold one
page per sheet.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

import pytest
from kicad_fixtures import kicad_cli, needs_kicad_cli
from test_schematic_hierarchy import draw_design

from kicad_skill.schematic import Netlist, PinRef, Schematic, SymbolLibrary, read_netlist

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = needs_kicad_cli

#: Raised for every symbol whatever the drawing: the footprints are ``FP:<ref>``, a library no
#: table lists, and the test session runs KiCad without a symbol library table.
_EXPECTED = {"footprint_link_issues", "lib_symbol_issues"}


def _groups(netlist: Netlist) -> set[frozenset[PinRef]]:
    return {pins for pins in netlist.nets.values() if len(pins) > 1}


def _write(divider: Netlist, library: SymbolLibrary, folder: Path, *, by_name: bool = False) -> Path:
    design = Schematic(divider, library, project="hier")
    draw_design(design, by_name=by_name)
    assert design.problems() == []
    return design.write(folder / "hier.kicad_sch")[0]


@pytest.mark.parametrize("by_name", [False, True], ids=["wired", "label-and-hierarchical-label-by-name"])
def test_kicad_reads_the_connections_of_all_sheets_as_the_netlist(
    divider: Netlist, library: SymbolLibrary, tmp_path: Path, by_name: bool
) -> None:
    """With ``by_name``, KiCad must join a local label and a hierarchical label of one name, as the model does."""
    root = _write(divider, library, tmp_path, by_name=by_name)
    out = tmp_path / "hier.net"
    kicad_cli("sch", "export", "netlist", "--format", "kicadsexpr", "-o", str(out), str(root))
    exported = read_netlist(out)
    groups = {frozenset(p for p in pins if not p[0].startswith("#")) for pins in exported.nets.values()}
    assert {g for g in groups if len(g) > 1} == _groups(divider)


def test_kicad_erc_finds_no_sheet_pin_or_hierarchical_label_fault(
    divider: Netlist, library: SymbolLibrary, tmp_path: Path
) -> None:
    root = _write(divider, library, tmp_path)
    report = tmp_path / "hier.erc.json"
    kicad_cli("sch", "erc", "--format", "json", "-o", str(report), str(root))
    data = json.loads(report.read_text(encoding="utf-8"))
    found = {(s["path"], v["type"]) for s in data["sheets"] for v in s["violations"]}
    assert {path for path, _ in found} <= {"/", "/regulator/", "/divider/"}
    assert {kind for _, kind in found} <= _EXPECTED, sorted(found)
    assert len(data["sheets"]) == 3


def test_kicad_exports_the_design_as_a_pdf_with_a_page_per_sheet(
    divider: Netlist, library: SymbolLibrary, tmp_path: Path
) -> None:
    root = _write(divider, library, tmp_path)
    pdf = tmp_path / "hier.pdf"
    kicad_cli("sch", "export", "pdf", "-o", str(pdf), str(root))
    data = pdf.read_bytes()
    assert data.startswith(b"%PDF")
    assert len(re.findall(rb"/Type\s*/Page\b", data)) == 3
