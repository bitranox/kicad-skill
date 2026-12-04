"""Derive KiCad footprints from KiCad's stock library in code.

:class:`Footprint` reads a stock ``.kicad_mod``, edits it (rename, replace or add pads, swap
outlines, merge a second footprint) and writes reproducible text: every item UUID is derived from
the footprint's name and the item's position, so building the same footprint twice gives the same
bytes. :func:`heatsink_pad` turns a part's screw hole into a plated heatsink pad with a grid of
thermal vias. :func:`write_footprint` and :func:`write_fp_lib_table` write through the write
guard (:mod:`kicad_skill.guard`); uncommitted changes need ``force=True``.

Example::

    from pathlib import Path

    from kicad_skill.footprint import Box, Footprint, Heatsink, ViaGrid, heatsink_pad, write_footprint

    stock = Path("/usr/share/kicad/footprints/Package_TO_SOT_THT.pretty")
    fp = Footprint.load(stock / "TO-220-3_Horizontal_TabDown.kicad_mod")
    fp.rename("TO-220-3_Horizontal_TabDown_Heatsink", description="TO-220 flat on a GND heatsink pad")
    copper = Box(-5.46, -22.46, 10.54, -3.81)  # 3 mm past the tab, away from the leads
    heatsink_pad(
        fp,
        hole=fp.pad("", kind="np_thru_hole"),
        heatsink=Heatsink(number="2", copper=copper, vias=ViaGrid(drill=0.3, pad=0.6, pitch=1.5, keep_clear=2.5)),
    )
    write_footprint(fp, Path("blocks/my_project.pretty"))
"""

from __future__ import annotations

from kicad_skill.adapters.kicad_files.footprint_files import Footprint, write_footprint, write_fp_lib_table
from kicad_skill.adapters.kicad_files.library_dirs import default_footprint_dirs
from kicad_skill.domain.footprint.footprint import Box, FootprintError, Graphic, Pad, PadSpec, Point
from kicad_skill.domain.footprint.heatsink import Heatsink, ViaGrid, heatsink_pad
from kicad_skill.domain.footprint.library import fp_lib_table

__all__ = [
    "Box",
    "Footprint",
    "FootprintError",
    "Graphic",
    "Heatsink",
    "Pad",
    "PadSpec",
    "Point",
    "ViaGrid",
    "default_footprint_dirs",
    "fp_lib_table",
    "heatsink_pad",
    "write_footprint",
    "write_fp_lib_table",
]
