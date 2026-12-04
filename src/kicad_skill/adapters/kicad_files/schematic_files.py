"""Schematic files: read the board's ``.net``, write a drawn sheet or a design of sheets as ``.kicad_sch`` files."""

from __future__ import annotations

from typing import TYPE_CHECKING

from kicad_skill.adapters.kicad_files.guarded_write import WriteRefusedError, check_write, find_locks
from kicad_skill.adapters.kicad_files.symbol_dirs import SymbolLibrary
from kicad_skill.adapters.kicad_files.text_files import read_text, write_if_changed
from kicad_skill.domain.schematic import hierarchy, sheet
from kicad_skill.domain.schematic.netlist import Netlist, parse_netlist

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.domain.schematic.symbols import SymbolLibrary as AnySymbolLibrary

__all__ = ["Schematic", "Sheet", "read_netlist"]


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


class Schematic(hierarchy.SchematicBase[Sheet]):
    """A design of a root sheet and the child sheets drawn on it, written as one ``.kicad_sch`` per sheet.

    Args:
        netlist: the board netlist every part comes from.
        library: where symbols come from; by default KiCad's installed libraries.
        project: the KiCad project name the design's instances belong to.
        title: the root sheet's title block title.
        paper: the root sheet's paper, ``A5`` to ``A1``.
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

    def _blank(self, *, title: str, paper: str) -> Sheet:
        return Sheet(self.netlist, self.library, project=self.project, title=title, paper=paper)

    def write(self, path: Path, *, force: bool = False) -> list[Path]:
        """Write the root sheet to ``path`` and each child sheet beside it, through the write guard.

        Every file that would change is cleared with the guard before any is written, so a
        refusal leaves all of them as they were. A lock on the root file (KiCad has the design
        open) refuses a change to any file; unchanged files are left untouched.

        Args:
            path: the root ``.kicad_sch``; the child sheets go into its folder.
            force: overwrite tracked files with uncommitted changes (``.bak`` files keep them).

        Returns:
            The paths of all files of the design, the root first.

        Raises:
            SheetError: ``problems()`` is not empty; nothing is written then.
            ValueError: ``path``'s name is malformed or is the file of a child sheet.
            WriteRefusedError: the guard refused a file; nothing was written.
        """
        files = {path.parent / name: text for name, text in self.text_files(path.name).items()}
        changed = [p for p, text in files.items() if not (p.is_file() and p.read_bytes() == text.encode("utf-8"))]
        _clear(path, changed, force=force)
        return [write_if_changed(p, text, force=force) for p, text in files.items()]


def _clear(root: Path, changed: list[Path], *, force: bool) -> None:
    """Raise the guard's refusal for the first of ``changed`` it refuses; a locked root refuses them all."""
    if changed and find_locks(root):
        raise WriteRefusedError(check_write(root, force=force))
    for target in changed:
        decision = check_write(target, force=force)
        if not decision.allowed:
            raise WriteRefusedError(decision)
