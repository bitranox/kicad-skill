"""Draw readable KiCad schematics from code, checked against the board netlist.

You decide where each symbol goes and how the wires run; :class:`Sheet` writes a ``.kicad_sch``
that KiCad opens and edits like any hand-drawn sheet. Symbols, pins and units come from the
installed KiCad symbol libraries, and every part's reference, value and footprint from the
board's netlist. Before anything is written, the drawn connections are checked against that
netlist: a wire that joins two nets, a net drawn in two pieces, a pin left unconnected or a
label naming the wrong net is refused with its position. The file is written through the write
guard (:mod:`kicad_skill.guard`): a sheet open in KiCad is refused, and uncommitted changes need
``force=True``.

``lint()`` says whether a person can read the sheet: four-way junctions, wires through a body or
a pin, overlapping text, turned power symbols, vertical labels, labels on a wire's middle,
decoupling capacitors far from their supply pin or a bulk one nearer it than a smaller one,
crossings, signals flowing right to left, and
net names that differ only by case. Each :class:`Finding` names its rule (one of :data:`RULES`)
and a severity; findings never block ``write()``.

A design of several sheets is a :class:`Schematic`: draw each child :class:`Sheet` with
``hierarchical_label`` where a net leaves it, put it on the root with ``add_sheet`` (its sheet
pins come from those labels), and wire the sheet pins on ``design.root``. ``write`` checks every
sheet, the sheet pins against the labels, and the connections of all sheets together against
the netlist, then writes the root file and one file per sheet.

A design's ``write`` also applies the change list a person or a schematic review keeps beside the root,
``sheet-changes.json`` (:data:`SHEET_CHANGES`): moves of symbols (:class:`SymbolMove`) and labels
(:class:`LabelMove`), turns of symbols (:class:`SymbolTurn`, their wires routed again) and moves or turns of whole
blocks (:class:`BlockChange`) on top of what the generator draws, applied to a copy of the design, each entry
checked so a change that would change a connection or damage the drawing is refused, and an entry whose part the
generator now puts elsewhere is skipped with a warning. ``drag-receipt.json`` (:data:`RECEIPT`,
:class:`DragReceipt`) beside the written root lists what became of each entry and the lint before and after. A
refused entry stops the write with :class:`ChangeListError`, which names it: delete it from the list. Two
environment variables are a review judge's: ``KICAD_SKILL_SHEET_CHANGES`` (:data:`SHEET_CHANGES_VARIABLE`) names
another list to apply, and ``KICAD_SKILL_DESIGN_OUT`` (:data:`DESIGN_OUT_VARIABLE`) an existing folder every file
goes into instead, where a refused entry is put back and listed rather than stopping the write. A single
:class:`Sheet` reads no list. ``kicad-skill schematic review ROOT GENERATOR...`` lets Claude Code propose such a list
for a generator's drawing, and ``kicad-skill schematic apply-review`` merges it into the list beside the root.

Example::

    from pathlib import Path

    from kicad_skill.schematic import Orientation, Schematic, Sheet, read_netlist

    sheet = Sheet(read_netlist(Path("board.net")), project="board", title="Power supply")
    r1 = sheet.place("R1", (50.8, 50.8), orient=Orientation(90))
    sheet.wire(r1["1"], (50.8, 40.64))
    sheet.power("+5V", (50.8, 40.64))
    for finding in sheet.lint():  # readability: never blocks the write
        print(finding.rule, finding.severity, finding.message)
    sheet.write(Path("sheets/power.kicad_sch"))  # refused with every problem while the wires disagree

    design = Schematic(read_netlist(Path("board.net")), project="board")
    supply = design.new_sheet(title="Power supply")
    u1 = supply.place("U1", (50.8, 50.8))
    supply.hierarchical_label("VIN", u1["IN"], rotation=180)
    box = design.add_sheet(supply, name="supply", file="supply.kicad_sch", at=(25.4, 25.4))
    design.root.wire(box["VIN"], (12.7, 27.94))  # and on to where VIN comes from
    design.write(Path("sheets/board.kicad_sch"))  # the root, and supply.kicad_sch beside it
"""

from __future__ import annotations

from kicad_skill.adapters.kicad_files.drag_receipt import RECEIPT, DragReceipt, read_receipt
from kicad_skill.adapters.kicad_files.library_dirs import default_symbol_dirs
from kicad_skill.adapters.kicad_files.schematic_files import (
    DESIGN_OUT_VARIABLE,
    SHEET_CHANGES_VARIABLE,
    ChangeListError,
    Schematic,
    Sheet,
    SheetWriteInReviewError,
    read_netlist,
)
from kicad_skill.adapters.kicad_files.sheet_changes import SHEET_CHANGES, encode_sheet_changes, read_sheet_changes
from kicad_skill.adapters.kicad_files.symbol_dirs import SymbolDirs, SymbolLibrary
from kicad_skill.domain.schematic.changes import (
    BlockChange,
    FieldMove,
    FieldName,
    FlagMove,
    LabelMove,
    SymbolMove,
    SymbolTurn,
)
from kicad_skill.domain.schematic.connectivity import Drawing, Group, NameTag, PinAt, Port, Wire, check, connect
from kicad_skill.domain.schematic.geometry import GRID, Orientation, Point, inside, key, on_grid, to_sheet
from kicad_skill.domain.schematic.lint import (
    DECOUPLING_DISTANCE,
    RULES,
    Finding,
    PinLine,
    Severity,
    SheetGeometry,
    lint_design,
    lint_sheet,
    text_width,
)
from kicad_skill.domain.schematic.netlist import Netlist, Part, PinRef, parse_netlist
from kicad_skill.domain.schematic.placement import ByPin, Facing, Fit, Hang, Layout, Line, OverlapError, Rail, hang
from kicad_skill.domain.schematic.placement_shapes import Box
from kicad_skill.domain.schematic.project_settings import LABEL_OFFSET_RATIO
from kicad_skill.domain.schematic.sheet import (
    FLAG_STUB,
    PAPER,
    FieldRoom,
    FieldSpots,
    Placed,
    SheetError,
    field_room,
    free_area,
    notes_area,
    place_fields,
    stored_field,
)
from kicad_skill.domain.schematic.sheet_symbol import (
    SHAPES,
    LabelShape,
    SheetLayout,
    SheetPin,
    SheetSymbol,
    Side,
    name_problems,
)
from kicad_skill.domain.schematic.symbols import LibPin, LibSymbol, SymbolSource

__all__ = [
    "DECOUPLING_DISTANCE",
    "DESIGN_OUT_VARIABLE",
    "FLAG_STUB",
    "GRID",
    "LABEL_OFFSET_RATIO",
    "PAPER",
    "RECEIPT",
    "RULES",
    "SHAPES",
    "SHEET_CHANGES",
    "SHEET_CHANGES_VARIABLE",
    "BlockChange",
    "Box",
    "ByPin",
    "ChangeListError",
    "DragReceipt",
    "Drawing",
    "Facing",
    "FieldMove",
    "FieldName",
    "FieldRoom",
    "FieldSpots",
    "Finding",
    "Fit",
    "FlagMove",
    "Group",
    "Hang",
    "LabelMove",
    "LabelShape",
    "Layout",
    "LibPin",
    "LibSymbol",
    "Line",
    "NameTag",
    "Netlist",
    "Orientation",
    "OverlapError",
    "Part",
    "PinAt",
    "PinLine",
    "PinRef",
    "Placed",
    "Point",
    "Port",
    "Rail",
    "Schematic",
    "Severity",
    "Sheet",
    "SheetError",
    "SheetGeometry",
    "SheetLayout",
    "SheetPin",
    "SheetSymbol",
    "SheetWriteInReviewError",
    "Side",
    "SymbolDirs",
    "SymbolLibrary",
    "SymbolMove",
    "SymbolSource",
    "SymbolTurn",
    "Wire",
    "check",
    "connect",
    "default_symbol_dirs",
    "encode_sheet_changes",
    "field_room",
    "free_area",
    "hang",
    "inside",
    "key",
    "lint_design",
    "lint_sheet",
    "name_problems",
    "notes_area",
    "on_grid",
    "parse_netlist",
    "place_fields",
    "read_netlist",
    "read_receipt",
    "read_sheet_changes",
    "stored_field",
    "text_width",
    "to_sheet",
]
