"""KiCad files on disk: the installed symbol libraries, netlists, schematic sheets and footprints.

Contents:
    * :mod:`.text_files` - writing a file only when its text changes
    * :mod:`.symbol_dirs` - KiCad's symbol library directories and a library that reads them
    * :mod:`.schematic_files` - reading a ``.net``, writing a ``.kicad_sch``
    * :mod:`.footprint_files` - reading and writing ``.kicad_mod`` files and the ``fp-lib-table``
"""

from __future__ import annotations

__all__: list[str] = []
