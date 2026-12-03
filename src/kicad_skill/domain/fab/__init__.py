"""Manufacturing data, without file access: BOM rows, board house rules and JLC assembly files.

Contents:
    * :mod:`.refs` - reference designators in natural order (R2 before R10)
    * :mod:`.bom` - one BOM row per value and footprint
    * :mod:`.rules` - a board house's limits and the KiCad custom rules written from them
    * :mod:`.jlc` - JLC's assembly BOM and placement (CPL) from kicad-cli's BOM and position files

The public API, with kicad-cli wired in, is :mod:`kicad_skill.fab`.
"""

from __future__ import annotations

__all__: list[str] = []
