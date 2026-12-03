"""kicad-cli: KiCad's own checks and exports, run through one runner.

Contents:
    * :mod:`.runner` - finding and running kicad-cli, the only place that starts it
    * :mod:`.checks` - ERC, DRC, the schematic's netlist, courtyard overlaps
    * :mod:`.fab_export` - Gerbers, drill files, BOM, positions, schematic PDF, 3D renders, the zip
    * :mod:`.jlc_files` - JLCPCB's assembly BOM and CPL
"""

from __future__ import annotations

__all__: list[str] = []
