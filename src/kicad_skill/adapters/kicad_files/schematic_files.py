"""Schematic files: read the board's ``.net``, write a drawn sheet or a design of sheets as ``.kicad_sch`` files.

Each write also sets the label offset ratio in the ``.kicad_pro`` named like the sheet (or the
design's root) beside it, creating a minimal one when there is none: KiCad reads that ratio from
the project of the schematic it opens, and without it draws a hierarchical label's text against
its flag (see ``domain.schematic.project_settings``).

A design's write (:meth:`Schematic.write`) applies a change list when there is one:
the file named by ``KICAD_SKILL_SHEET_CHANGES``, else ``sheet-changes.json`` beside the root
(:mod:`~kicad_skill.adapters.kicad_files.sheet_changes`), and writes ``drag-receipt.json``
(:mod:`~kicad_skill.adapters.kicad_files.drag_receipt`) beside its output. ``KICAD_SKILL_DESIGN_OUT`` sends the
whole write into another folder: a review's judge sets it, so its runs never touch the real sheets.
:meth:`Sheet.write` reads no list and refuses while either variable is set (:class:`SheetWriteInReviewError`).
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from kicad_skill.adapters.kicad_files.drag_receipt import receipt_of, write_receipt
from kicad_skill.adapters.kicad_files.guarded_write import WriteRefusedError, check_write, find_locks
from kicad_skill.adapters.kicad_files.sheet_changes import SHEET_CHANGES, read_sheet_changes
from kicad_skill.adapters.kicad_files.symbol_dirs import SymbolLibrary
from kicad_skill.adapters.kicad_files.text_files import read_text, write_if_changed
from kicad_skill.domain.schematic import hierarchy, sheet
from kicad_skill.domain.schematic.changes import BlockChange, FieldMove, FlagMove, LabelMove, SymbolTurn, apply_changes
from kicad_skill.domain.schematic.netlist import Netlist, parse_netlist
from kicad_skill.domain.schematic.project_settings import project_text
from kicad_skill.domain.sexpr import number

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from kicad_skill.domain.schematic.changes import ChangedDesign, ChangeOutcome, SheetChange
    from kicad_skill.domain.schematic.symbols import SymbolLibrary as AnySymbolLibrary

__all__ = [
    "DESIGN_OUT_VARIABLE",
    "SHEET_CHANGES_VARIABLE",
    "ChangeListError",
    "Schematic",
    "Sheet",
    "SheetWriteInReviewError",
    "read_netlist",
]

#: The environment variable naming a change list to apply instead of the ``sheet-changes.json`` beside the root.
SHEET_CHANGES_VARIABLE = "KICAD_SKILL_SHEET_CHANGES"

#: The environment variable naming an existing folder a design's write goes into instead of the root's own folder.
DESIGN_OUT_VARIABLE = "KICAD_SKILL_DESIGN_OUT"

_LOG = logging.getLogger(__name__)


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
        is written. A single sheet reads no change list: ``sheet-changes.json`` and the
        ``KICAD_SKILL_*`` variables are a design's (:meth:`Schematic.write`), so while either
        variable is set (a schematic review's judge sets both) the write is refused rather than
        put the sheet where the judge never looks, beside the real one.

        Args:
            path: the ``.kicad_sch`` to write.
            force: overwrite a tracked file with uncommitted changes (a ``.bak`` keeps them); a
                KiCad lock on the sheet or its project refuses the write whatever ``force`` says.
                Outside git a ``.bak`` is written first.

        Raises:
            SheetError: ``problems()`` is not empty; nothing is written then.
            SheetWriteInReviewError: ``KICAD_SKILL_DESIGN_OUT`` or ``KICAD_SKILL_SHEET_CHANGES`` is
                set; nothing is written.
            ValueError: the ``.kicad_pro`` beside it is not a KiCad project file; nothing is written.
            WriteRefusedError: the guard refused; nothing was written.
        """
        for variable in (DESIGN_OUT_VARIABLE, SHEET_CHANGES_VARIABLE):
            if variable in os.environ:
                raise SheetWriteInReviewError(path, variable)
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

        A change list is applied first when there is one: the file ``KICAD_SKILL_SHEET_CHANGES``
        names, else ``sheet-changes.json`` beside ``path``. It is applied to a copy, so this
        design never changes and a second write applies it once again, not twice. A stale entry
        (its part or label is not where it says) is skipped and logged as a warning.
        ``drag-receipt.json`` beside the written root lists every entry's outcome and the lint
        before and after. With ``KICAD_SKILL_DESIGN_OUT`` set (an existing folder), every file
        goes there instead of beside ``path``, the ``.kicad_pro`` made from the one beside
        ``path`` (so its settings, ERC included, carry over); a refused entry is put back and
        listed in the receipt, and the rest is written. Without it, a refused entry stops the
        write: the receipt is written beside ``path``, no sheet is, and :class:`ChangeListError`
        names the entry to delete from the list. With neither a list nor the variable, the
        write is exactly as without this feature, and no receipt is written.

        Args:
            path: the root ``.kicad_sch``; the child sheets go into its folder.
            force: overwrite tracked files with uncommitted changes (``.bak`` files keep them).

        Returns:
            The paths of the design's sheet files written, the root first (not the project
            file); in ``KICAD_SKILL_DESIGN_OUT`` when it is set.

        Raises:
            SheetError: ``problems()`` is not empty; nothing is written then.
            ChangeListError: an entry of the list is refused at a real write; only the receipt
                is written.
            InputError: the change list is missing, too large or malformed; nothing is written.
            ValueError: ``path``'s name is malformed or is the file of a child sheet, the
                ``.kicad_pro`` beside it is not a KiCad project file, a ``KICAD_SKILL_*``
                variable is set but empty, or ``KICAD_SKILL_DESIGN_OUT`` is not an existing
                folder; nothing is written then.
            WriteRefusedError: the guard refused a file; nothing was written.
        """
        target = _target(path, os.environ)
        changed = self._with_changes(path, target)
        if changed is not None and changed.refused and target.changes is not None and not target.judged:
            receipt = write_receipt(path.parent, receipt_of(changed, written=()))
            raise ChangeListError(target.changes, changed.refused, receipt)
        design = self if changed is None else changed.design
        sheets = {target.out / name: text for name, text in design.text_files(path.name).items()}
        files = sheets | _project(path, into=target.out)
        _clear(target.out / path.name, _changed(files), force=force)
        for file, text in files.items():
            write_if_changed(file, text, force=force)
        if changed is not None:
            write_receipt(target.out, receipt_of(changed, written=[p.name for p in sheets]))
        return list(sheets)

    def _with_changes(self, path: Path, target: _Target) -> ChangedDesign[Sheet] | None:
        """This design with the change list applied; ``None`` when there is no list and no judge's folder."""
        if target.changes is None and not target.judged:
            return None
        changes = () if target.changes is None else read_sheet_changes(target.changes)
        changed = apply_changes(self, changes, root_file=path.name)
        for outcome in changed.stale:
            _LOG.warning(
                "%s: entry %d (%s) is stale and skipped: %s",
                target.changes,
                outcome.index,
                _named(outcome.change),
                outcome.detail,
            )
        return changed


class SheetWriteInReviewError(ValueError):
    """:meth:`Sheet.write` called while a ``KICAD_SKILL_*`` variable is set: a design's write was asked for.

    A schematic review's judge sets both variables and reads only what :meth:`Schematic.write` writes into its
    folder; a single sheet's write would go to the real file instead.

    Attributes:
        path: the sheet that was not written.
        variable: the variable found set.
    """

    def __init__(self, path: Path, variable: str) -> None:
        self.path = path
        self.variable = variable
        super().__init__(
            f"Sheet.write refuses {path}: {variable} is set, so a change list or a review's folder is asked for, "
            "which only a design's write takes; a schematic review needs a design written with Schematic.write: "
            "draw the sheet as a Schematic's root and write the Schematic"
        )


class ChangeListError(ValueError):
    """A real write stopped by its change list: entries whose move would damage the drawing.

    Attributes:
        changes: the change list.
        refused: the refused entries, in list order.
        receipt: the receipt written beside the root, listing every entry's outcome.
    """

    def __init__(self, changes: Path, refused: Sequence[ChangeOutcome], receipt: Path) -> None:
        self.changes = changes
        self.refused = tuple(refused)
        self.receipt = receipt
        one = len(self.refused) == 1
        named = "; ".join(_refused(o) for o in self.refused)
        super().__init__(
            f"{changes}: {len(self.refused)} {'entry' if one else 'entries'} refused, no sheet written: {named}. "
            f"Remove {'it' if one else 'them'} from {changes} and write again; {receipt} lists every entry"
        )


@dataclass(frozen=True)
class _Target:
    """Where a design's write reads its change list and writes its files.

    Attributes:
        changes: the change list to apply, ``None`` for none.
        out: the folder the files go into.
        judged: ``KICAD_SKILL_DESIGN_OUT`` is set: a judge's write, which puts refused entries back and goes on.
    """

    changes: Path | None
    out: Path
    judged: bool


def _variable(env: Mapping[str, str], name: str) -> str | None:
    """The value of ``name``, ``None`` when unset; refused when set but empty, which would otherwise read as unset.

    Raises:
        ValueError: ``name`` is set to an empty value.
    """
    value = env.get(name)
    if value == "":
        raise ValueError(f"{name} is set but empty; unset it or name a path")
    return value


def _target(root: Path, env: Mapping[str, str]) -> _Target:
    """The change list and the output folder of a design's write to ``root``, from ``env``.

    Raises:
        ValueError: a variable is set but empty, or ``KICAD_SKILL_DESIGN_OUT`` is not an existing folder.
    """
    named = _variable(env, SHEET_CHANGES_VARIABLE)
    beside = root.parent / SHEET_CHANGES
    changes = Path(named) if named is not None else (beside if beside.is_file() else None)
    out = _variable(env, DESIGN_OUT_VARIABLE)
    if out is None:
        return _Target(changes, root.parent, judged=False)
    if not Path(out).is_dir():
        raise ValueError(f"{DESIGN_OUT_VARIABLE} names {out}, which is not an existing folder")
    return _Target(changes, Path(out), judged=True)


def _named(change: SheetChange) -> str:
    if isinstance(change, LabelMove):
        return f"label {change.net} on {change.sheet}"
    if isinstance(change, SymbolTurn):
        return f"turn of {change.ref} unit {change.unit} on {change.sheet}"
    if isinstance(change, BlockChange):
        return f"block {change.name} on {change.sheet}"
    if isinstance(change, FieldMove):
        return f"{change.field.value} text of {change.ref} unit {change.unit} on {change.sheet}"
    if isinstance(change, FlagMove):
        return f"power flag at ({number(change.at[0])}, {number(change.at[1])}) on {change.sheet}"
    return f"move of {change.ref} unit {change.unit} on {change.sheet}"


def _refused(outcome: ChangeOutcome) -> str:
    reason = outcome.refusal.value if outcome.refusal is not None else "refused"
    return f"entry {outcome.index} ({_named(outcome.change)}) {reason}: {outcome.detail}"


def _project(sheet: Path, *, into: Path | None = None) -> dict[Path, str]:
    """The ``.kicad_pro`` named like ``sheet``, in ``into`` (default: beside it), with the text it gets.

    The text is the project beside ``sheet`` (every setting kept) with the label offset ratio set, or a minimal one
    when there is none; a judge's write into another folder so gets the same settings as a real write.
    """
    pro = sheet.with_suffix(".kicad_pro")
    target = pro if into is None else into / pro.name
    return {target: project_text(read_text(pro) if pro.is_file() else None, name=pro.name)}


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
