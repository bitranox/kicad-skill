"""Draw readable KiCad schematics from code, checked against the board netlist.

You decide where each symbol goes and how the wires run; :class:`Sheet` writes a ``.kicad_sch``
that KiCad opens and edits like any hand-drawn sheet. Symbols, pins and units come from the
installed KiCad symbol libraries, and every part's reference, value and footprint from the
board's netlist. Before anything is written, the drawn connections are checked against that
netlist: a wire that joins two nets, a net drawn in two pieces, a pin left unconnected or a
label naming the wrong net is refused with its position. The file is written through the write
guard (:mod:`kicad_skill.guard`): a sheet open in KiCad is refused, and uncommitted changes need
``force=True``.

Example::

    from pathlib import Path

    from kicad_skill.schematic import Orientation, Sheet, read_netlist

    sheet = Sheet(read_netlist(Path("board.net")), project="board", title="Power supply")
    r1 = sheet.place("R1", (50.8, 50.8), orient=Orientation(90))
    sheet.wire(r1["1"], (50.8, 40.64))
    sheet.power("+5V", (50.8, 40.64))
    sheet.write(Path("sheets/power.kicad_sch"))  # refused with every problem while the wires disagree
"""

from __future__ import annotations

from kicad_skill.adapters.kicad_files.library_dirs import default_symbol_dirs
from kicad_skill.adapters.kicad_files.schematic_files import Sheet, read_netlist
from kicad_skill.adapters.kicad_files.symbol_dirs import SymbolDirs, SymbolLibrary
from kicad_skill.domain.schematic.connectivity import Drawing, Group, NameTag, PinAt, Wire, check, connect
from kicad_skill.domain.schematic.geometry import GRID, Orientation, Point, inside, key, on_grid, to_sheet
from kicad_skill.domain.schematic.netlist import Netlist, Part, PinRef, parse_netlist
from kicad_skill.domain.schematic.sheet import (
    PAPER,
    Placed,
    SheetError,
    field_spots,
    free_area,
    notes_area,
    stored_field,
)
from kicad_skill.domain.schematic.symbols import LibPin, LibSymbol, SymbolSource

__all__ = [
    "GRID",
    "PAPER",
    "Drawing",
    "Group",
    "LibPin",
    "LibSymbol",
    "NameTag",
    "Netlist",
    "Orientation",
    "Part",
    "PinAt",
    "PinRef",
    "Placed",
    "Point",
    "Sheet",
    "SheetError",
    "SymbolDirs",
    "SymbolLibrary",
    "SymbolSource",
    "Wire",
    "check",
    "connect",
    "default_symbol_dirs",
    "field_spots",
    "free_area",
    "inside",
    "key",
    "notes_area",
    "on_grid",
    "parse_netlist",
    "read_netlist",
    "stored_field",
    "to_sheet",
]
