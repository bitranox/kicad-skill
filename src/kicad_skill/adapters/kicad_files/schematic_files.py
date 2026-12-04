"""Schematic files: read the board's ``.net``, write a drawn sheet or a design of sheets as ``.kicad_sch`` files.

Each write also sets the label offset ratio in the ``.kicad_pro`` named like the sheet (or the
design's root) beside it, creating a minimal one when there is none: KiCad reads that ratio from
the project of the schematic it opens, and without it draws a hierarchical label's text against
its flag (see ``domain.schematic.project_settings``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kicad_skill.adapters.kicad_files.guarded_write import WriteRefusedError, check_write, find_locks
from kicad_skill.adapters.kicad_files.symbol_dirs import SymbolLibrary
from kicad_skill.adapters.kicad_files.text_files import read_text, write_if_changed
from kicad_skill.domain.schematic import hierarchy, sheet
from kicad_skill.domain.schematic.netlist import Netlist, parse_netlist
from kicad_skill.domain.schematic.project_settings import project_text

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

        The ``.kicad_pro`` of the same name beside it gets the label offset ratio (created when
        missing, every other setting kept); both files are cleared with the guard before either
        is written.

        Args:
            path: the ``.kicad_sch`` to write.
            force: overwrite a tracked file with uncommitted changes (a ``.bak`` keeps them); a
                KiCad lock on the sheet or its project refuses the write whatever ``force`` says.
                Outside git a ``.bak`` is written first.

        Raises:
            SheetError: ``problems()`` is not empty; nothing is written then.
            ValueError: the ``.kicad_pro`` beside it is not a KiCad project file; nothing is written.
            WriteRefusedError: the guard refused; nothing was written.
        """
        files = {path: self.text(), **_project(path)}
        _clear(path, _changed(files), force=force)
        for target, text in files.items():
            write_if_changed(target, text, force=force)
        return path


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
        open) refuses a change to any file; unchanged files are left untouched. The ``.kicad_pro``
        named like the root gets the label offset ratio (created when missing, every other
        setting kept), cleared and written with the sheets.

        Args:
            path: the root ``.kicad_sch``; the child sheets go into its folder.
            force: overwrite tracked files with uncommitted changes (``.bak`` files keep them).

        Returns:
            The paths of the design's sheet files, the root first (not the project file).

        Raises:
            SheetError: ``problems()`` is not empty; nothing is written then.
            ValueError: ``path``'s name is malformed or is the file of a child sheet, or the
                ``.kicad_pro`` beside it is not a KiCad project file; nothing is written then.
            WriteRefusedError: the guard refused a file; nothing was written.
        """
        sheets = {path.parent / name: text for name, text in self.text_files(path.name).items()}
        files = sheets | _project(path)
        _clear(path, _changed(files), force=force)
        for target, text in files.items():
            write_if_changed(target, text, force=force)
        return list(sheets)


def _project(sheet: Path) -> dict[Path, str]:
    """The ``.kicad_pro`` named like ``sheet`` beside it, with the text it gets: the label offset ratio set."""
    pro = sheet.with_suffix(".kicad_pro")
    return {pro: project_text(read_text(pro) if pro.is_file() else None, name=pro.name)}


def _changed(files: dict[Path, str]) -> list[Path]:
    """The files of ``files`` whose text on disk differs from theirs, missing ones included."""
    return [p for p, text in files.items() if not (p.is_file() and p.read_bytes() == text.encode("utf-8"))]


def _clear(root: Path, changed: list[Path], *, force: bool) -> None:
    """Raise the guard's refusal for the first of ``changed`` it refuses; a locked root refuses them all."""
    if changed and find_locks(root):
        raise WriteRefusedError(check_write(root, force=force))
    for target in changed:
        decision = check_write(target, force=force)
        if not decision.allowed:
            raise WriteRefusedError(decision)
