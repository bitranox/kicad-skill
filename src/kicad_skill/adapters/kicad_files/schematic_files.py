"""Schematic files: read the board's ``.net``, write a drawn sheet as a ``.kicad_sch``."""

from __future__ import annotations

from typing import TYPE_CHECKING

from kicad_skill.adapters.kicad_files.symbol_dirs import SymbolLibrary
from kicad_skill.adapters.kicad_files.text_files import read_text, write_if_changed
from kicad_skill.domain.schematic import sheet
from kicad_skill.domain.schematic.netlist import Netlist, parse_netlist

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.domain.schematic.symbols import SymbolLibrary as AnySymbolLibrary

__all__ = ["Sheet", "read_netlist"]


def read_netlist(path: Path) -> Netlist:
    """Parts and nets of the KiCad netlist file ``path`` (format ``kicadsexpr``)."""
    return parse_netlist(read_text(path))


class Sheet(sheet.Sheet):
    """One schematic sheet for the parts of ``netlist``, written to a ``.kicad_sch`` file.

    Args:
        netlist: the board netlist every part comes from.
        library: where symbols come from; by default KiCad's installed libraries.
        project: the KiCad project name the sheet's instances belong to.
        title: the title block's title.
        paper: ``A5`` to ``A1``, landscape.
    """

    def __init__(
        self,
        netlist: Netlist,
        library: AnySymbolLibrary | None = None,
        *,
        project: str = "schematic",
        title: str = "",
        paper: str = "A4",
    ) -> None:
        super().__init__(
            netlist, library if library is not None else SymbolLibrary(), project=project, title=title, paper=paper
        )

    def write(self, path: Path, *, force: bool = False) -> Path:
        """Write the sheet to ``path`` (a ``.kicad_sch``) through the write guard; an unchanged file is left untouched.

        Args:
            path: the ``.kicad_sch`` to write.
            force: overwrite a tracked file with uncommitted changes (a ``.bak`` keeps them); a
                KiCad lock on the sheet or its project refuses the write whatever ``force`` says.
                Outside git a ``.bak`` is written first.

        Raises:
            SheetError: ``problems()`` is not empty; nothing is written then.
            WriteRefusedError: the guard refused; nothing was written.
        """
        return write_if_changed(path, self.text(), force=force)
