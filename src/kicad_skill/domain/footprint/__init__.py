"""KiCad footprints derived in code from the stock library, without file access.

Contents:
    * :mod:`.footprint` - a ``.kicad_mod`` as an editable tree: pads, shapes, reproducible text
    * :mod:`.heatsink` - a screw hole turned into a plated heatsink pad with thermal vias
    * :mod:`.library` - the ``fp-lib-table`` text

The public API, with file access wired in, is :mod:`kicad_skill.footprint`.
"""

from __future__ import annotations

__all__: list[str] = []
