"""kicad-cli: KiCad's own checks and exports, run through one runner.

Contents:
    * :mod:`.runner` - finding and running kicad-cli, the only place that starts it
    * :mod:`.checks` - ERC, DRC, the schematic's netlist
"""

from __future__ import annotations

__all__: list[str] = []
