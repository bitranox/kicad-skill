"""KiCad itself reads a written sheet the way the connection model does.

kicad-cli exports the netlist of the written file; its pin groups must equal the
board netlist's. The drawing exercises what the model claims about KiCad: turned
symbols, a tee, wires crossing without joining, and a label on the middle of a wire.
"""

from __future__ import annotations

import csv
import re
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from kicad_fixtures import kicad_cli, needs_kicad_cli

from kicad_skill.schematic import (
    Netlist,
    Orientation,
    Part,
    PinRef,
    Sheet,
    SymbolLibrary,
    free_area,
    notes_area,
    read_netlist,
)

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = needs_kicad_cli


def _groups(netlist: Netlist) -> set[frozenset[PinRef]]:
    return {pins for pins in netlist.nets.values() if len(pins) > 1}


def draw_twisted(sheet: Sheet) -> None:
    """The divider with R1 turned 90, R2 turned 270, two crossings, a tee and a mid-wire label."""
    u1 = sheet.place("U1", (50.8, 50.8))
    r1 = sheet.place("R1", (30.48, 63.5), orient=Orientation(90))
    r2 = sheet.place("R2", (45.72, 72.39), orient=Orientation(270))
    c1 = sheet.place("C1", (63.5, 81.28))
    sheet.wire(u1["IN"], (38.1, 50.8), (38.1, 55.88))
    sheet.label("VIN", (38.1, 55.88))
    sheet.wire(r1["1"], (20.32, 63.5), (20.32, 55.88))
    sheet.label("VIN", (20.32, 55.88))
    sheet.wire(r1["2"], (53.34, 63.5), (53.34, 72.39), r2["1"])
    sheet.label("OUT", (43.18, 63.5))
    sheet.wire((53.34, 67.31), (63.5, 67.31), c1["1"])
    for pin in (r2["2"], c1["2"], u1["GND"]):
        sheet.wire(pin, (pin[0], 91.44))
        sheet.power("GND", (pin[0], 91.44))
    sheet.wire(u1["OUT"], (63.5, 50.8), (63.5, 45.72))
    sheet.power("+5V", (63.5, 45.72))


def test_kicad_reads_the_written_connections_as_the_netlist(
    divider: Netlist, library: SymbolLibrary, tmp_path: Path
) -> None:
    sheet = Sheet(divider, library, project="oracle")
    draw_twisted(sheet)
    assert sheet.problems() == []
    sch = sheet.write(tmp_path / "oracle.kicad_sch")
    out = tmp_path / "oracle.net"
    kicad_cli("sch", "export", "netlist", "--format", "kicadsexpr", "-o", str(out), str(sch))
    exported = read_netlist(out)
    assert _groups(exported) == _groups(divider)
    assert {"/VIN", "/OUT", "GND", "+5V"} <= set(exported.nets)  # KiCad prefixes local labels with the sheet path


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_kicad_agrees_where_the_pins_of_a_mirrored_symbol_are(
    divider: Netlist, library: SymbolLibrary, tmp_path: Path, rotation: int
) -> None:
    sheet = Sheet(divider, library, project=f"mirror{rotation}")
    u1 = sheet.place("U1", (50.8, 50.8), orient=Orientation(rotation, mirror=True))
    sheet.label("VIN", u1["IN"])
    sheet.power("GND", u1["GND"])
    sheet.power("+5V", u1["OUT"])
    r1, r2, c1 = sheet.place("R1", (25.4, 76.2)), sheet.place("R2", (38.1, 76.2)), sheet.place("C1", (63.5, 76.2))
    sheet.label("VIN", r1["1"])
    for pin in (r1["2"], r2["1"], c1["1"]):
        sheet.label("OUT", pin)
    for pin in (r2["2"], c1["2"]):
        sheet.power("GND", pin)
    assert sheet.problems() == []
    sch = sheet.write(tmp_path / f"mirror{rotation}.kicad_sch")
    out = tmp_path / f"mirror{rotation}.net"
    kicad_cli("sch", "export", "netlist", "--format", "kicadsexpr", "-o", str(out), str(sch))
    assert _groups(read_netlist(out)) == _groups(divider)


_SVG_TEXT = re.compile(
    r'(?:<g transform="rotate\((?P<rot>[-\d.]+) [-\d.]+ [-\d.]+\)">\s*)?'
    r'<text x="(?P<x>[-\d.]+)" y="[-\d.]+"\s*textLength="[-\d.]+"[^>]*>(?P<text>V\d+)</text>'
)


@pytest.mark.parametrize("side", ["right", "left"])
def test_kicad_shows_reference_and_value_level_and_on_the_chosen_side_however_the_part_is_turned(
    library: SymbolLibrary, tmp_path: Path, side: str
) -> None:
    """kicad-cli's SVG keeps each field as a hidden <text>: its rotation and its middle show where KiCad put it."""
    turns = [(r, m) for r in (0, 90, 180, 270) for m in (False, True)]
    parts = {f"R{i}": Part(f"R{i}", f"V{i}", "", "Device:R", {}) for i in range(len(turns))}
    sheet = Sheet(Netlist(parts, {}), library, project=f"fields{side}")
    centres: dict[str, float] = {}
    for i, (rotation, mirror) in enumerate(turns):
        x = 25.4 + 25.4 * i
        sheet.place(f"R{i}", (x, 50.8), orient=Orientation(rotation, mirror), fields=side)
        centres[f"V{i}"] = x
    sch = sheet.write(tmp_path / f"fields{side}.kicad_sch")
    kicad_cli("sch", "export", "svg", "-o", str(tmp_path), str(sch))
    seen = {m["text"]: m for m in _SVG_TEXT.finditer((tmp_path / f"fields{side}.svg").read_text(encoding="utf-8"))}
    assert sorted(seen) == sorted(centres)
    wrong: list[tuple[tuple[int, bool], str, float]] = []
    for text, m in sorted(seen.items()):
        level = float(m["rot"] or 0) % 180 == 0
        on_side = float(m["x"]) > centres[text] if side == "right" else float(m["x"]) < centres[text]
        if not (level and on_side):
            wrong.append((turns[int(text[1:])], "level" if level else "upright", float(m["x"]) - centres[text]))
    assert wrong == []


def test_a_bom_kicad_takes_from_the_written_sheet_keeps_the_netlists_lcsc_field(
    divider: Netlist, library: SymbolLibrary, tmp_path: Path
) -> None:
    parts = dict(divider.parts)
    parts["R1"] = replace(parts["R1"], fields={"LCSC": "C25804", "MPN": "0603WAF1002T5E"})
    sheet = Sheet(Netlist(parts, divider.nets), library, project="bom")
    draw_twisted(sheet)
    sch = sheet.write(tmp_path / "bom.kicad_sch")
    bom = tmp_path / "bom.csv"
    kicad_cli(
        "sch", "export", "bom", "--fields", "Reference,LCSC,MPN", "--labels", "Ref,LCSC,MPN", "-o", str(bom), str(sch)
    )
    rows = list(csv.reader(bom.read_text(encoding="utf-8").splitlines()))
    assert ["R1", "C25804", "0603WAF1002T5E"] in rows
    assert ["R2", "", ""] in rows


@pytest.mark.parametrize("paper", ["A4", "A3"])
def test_the_free_area_ends_where_kicad_draws_the_border_and_the_title_block(
    library: SymbolLibrary, tmp_path: Path, paper: str
) -> None:
    sheet = Sheet(Netlist({}, {}), library, paper=paper, project=f"page{paper}")
    sch = sheet.write(tmp_path / f"page{paper}.kicad_sch")
    kicad_cli("sch", "export", "svg", "-o", str(tmp_path), str(sch))
    svg = (tmp_path / f"page{paper}.svg").read_text(encoding="utf-8")
    lines = {
        tuple(round(float(v), 1) for v in m.groups())
        for m in re.finditer(r"M([\d.]+) ([\d.]+)\s*L([\d.]+) ([\d.]+)", svg)
    }
    left, top, right, bottom = free_area(paper)
    title_left = right - 108.0  # the default title block is 108 mm wide
    assert (left, top, right, top) in lines  # inner border, top edge
    assert (title_left, bottom, right, bottom) in lines  # top edge of the title block


def test_kicad_draws_the_longest_notes_that_fit_inside_the_space_left_of_the_title_block(
    library: SymbolLibrary, tmp_path: Path
) -> None:
    left, top, right, bottom = notes_area("A4")
    sheet = Sheet(Netlist({}, {}), library, project="notes")
    lines = [f"W{i}" + "W" * 120 for i in range(40)]
    while lines:
        try:
            sheet.notes("NOTESHEAD", lines)
            break
        except ValueError:
            lines = [line[:-1] for line in lines[:-1]] if len(lines[0]) > 20 else lines[:-1]
    assert lines, "no notes fit at all"
    sch = sheet.write(tmp_path / "notes.kicad_sch")
    kicad_cli("sch", "export", "svg", "-o", str(tmp_path), str(sch))
    svg = (tmp_path / "notes.svg").read_text(encoding="utf-8")
    found = re.findall(
        r'<text x="([\d.]+)" y="([\d.]+)"\s*textLength="([\d.]+)"[^>]*text-anchor="(\w+)"[^>]*>'
        r"(NOTESHEAD|W\d+W*)</text>",
        svg,
    )
    assert len(found) == len(lines) + 1
    for x, y, length, anchor, _ in found:
        start = {"start": float(x), "middle": float(x) - float(length) / 2, "end": float(x) - float(length)}[anchor]
        assert left < start and start + float(length) < right and top < float(y) < bottom
