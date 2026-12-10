"""KiCad files on disk: the installed symbol libraries, netlists, schematic sheets and footprints.

Contents:
    * :mod:`.text_files` - writing a file only when its text changes
    * :mod:`.library_dirs` - where KiCad's installed symbol and footprint libraries are
    * :mod:`.symbol_dirs` - a symbol library reading the installed ``.kicad_sym`` files
    * :mod:`.schematic_files` - reading a ``.net``, writing a ``.kicad_sch``
    * :mod:`.sheet_changes` - the change list ``sheet-changes.json`` a design's write applies
    * :mod:`.footprint_files` - reading and writing ``.kicad_mod`` files and the ``fp-lib-table``
"""

from __future__ import annotations

__all__: list[str] = []
