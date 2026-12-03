"""Manufacturing files for a board: Gerbers and drill files, BOM, positions, renders, JLC assembly.

Everything KiCad writes comes from ``kicad-cli`` (found on ``PATH`` or through ``KICAD_CLI``). The
Gerber layers are read from the board file, inner copper layers included. :data:`JLCPCB` holds
the board house's limits and :func:`dru_text` writes the KiCad custom rules for them.

Example::

    from pathlib import Path

    from kicad_skill.fab import FabOptions, export_fab, export_jlc_assembly

    board = Path("board.kicad_pcb")
    done = export_fab(board, netlist=Path("board.net"), options=FabOptions(positions=True))
    print(done.gerber_zip, done.bom_rows)
    jlc = export_jlc_assembly(board)  # needs an LCSC field on the symbols
    print(jlc.assembly.no_lcsc, jlc.assembly.missing_position)
"""

from __future__ import annotations

from kicad_skill.adapters.kicad_cli.fab_export import (
    VIEWS,
    FabExport,
    FabExportError,
    FabOptions,
    RenderQuality,
    RenderView,
    export_fab,
    export_gerbers,
    export_positions,
    export_schematic_pdf,
    render_views,
    write_bom,
    zip_files,
)
from kicad_skill.adapters.kicad_cli.jlc_files import JlcExport, export_jlc_assembly
from kicad_skill.domain.board import fab_layers
from kicad_skill.domain.fab.bom import BomRow, bom_csv, bom_rows
from kicad_skill.domain.fab.jlc import (
    JlcAssembly,
    JlcBomLine,
    JlcInputError,
    JlcPlacement,
    jlc_assembly,
    jlc_bom_csv,
    jlc_cpl_csv,
)
from kicad_skill.domain.fab.refs import natural_key
from kicad_skill.domain.fab.rules import JLCPCB, PRESETS, FabRules, dru_text

__all__ = [
    "JLCPCB",
    "PRESETS",
    "VIEWS",
    "BomRow",
    "FabExport",
    "FabExportError",
    "FabOptions",
    "FabRules",
    "JlcAssembly",
    "JlcBomLine",
    "JlcExport",
    "JlcInputError",
    "JlcPlacement",
    "RenderQuality",
    "RenderView",
    "bom_csv",
    "bom_rows",
    "dru_text",
    "export_fab",
    "export_gerbers",
    "export_jlc_assembly",
    "export_positions",
    "export_schematic_pdf",
    "fab_layers",
    "jlc_assembly",
    "jlc_bom_csv",
    "jlc_cpl_csv",
    "natural_key",
    "render_views",
    "write_bom",
    "zip_files",
]
