"""The receipt ``drag-receipt.json``: what a design's write did with its change list.

``Schematic.write`` writes it beside its output whenever it read a change list, and on every write into
``KICAD_SKILL_DESIGN_OUT``: which entries were applied, which were stale (their part or label is not where they
say) and which were refused (the move would damage the drawing, with the reason), the lint counted before and
after the list, and the sheet files written. The judge of a schematic review reads it from the generator's output
folder: the generator runs in its own process, so the lint key and the outcome of each entry reach the judge only
through this file, and ``protocol`` tells it the generator's kicad_skill speaks the same receipt.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import BaseModel, Field

from kicad_skill import __init__conf__
from kicad_skill.adapters.input_files import capped_json, validated
from kicad_skill.adapters.kicad_files.sheet_changes import MAX_SHEET_CHANGES, SheetChangeEntry, SheetFile, entry_of
from kicad_skill.domain.schematic.changes import Refusal

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from kicad_skill.domain.schematic.changes import ChangedDesign, ChangeOutcome, LintKey

__all__ = [
    "MAX_DETAIL",
    "MAX_RECEIPT_BYTES",
    "MAX_WRITTEN",
    "RECEIPT",
    "RECEIPT_PROTOCOL",
    "DragReceipt",
    "LintKeyData",
    "ReceiptEntry",
    "read_receipt",
    "receipt_of",
    "write_receipt",
]

#: The receipt's file name beside the written root.
RECEIPT = "drag-receipt.json"

#: The receipt's format; a judge refuses a receipt of another.
RECEIPT_PROTOCOL = 1

#: The most characters of an entry's ``detail`` kept: a few names and positions, cut past this.
MAX_DETAIL = 2048

#: The most sheet files a receipt names.
MAX_WRITTEN = 1024

#: The largest receipt read, in bytes: 8 MiB. Each of at most 256 entries holds an entry of the list and a detail
#: of at most 2048 characters (8 KB as UTF-8, 4 bytes for the widest character), 2 MB for 256. The entries come
#: from a list read within ``MAX_SHEET_CHANGES_BYTES`` (2 MiB), and this module writes none longer than the list
#: holds it but for its indent: a block entry of 64 references at their longest takes about 65 KB, and 31 of them
#: fill a list. The written files' names add at most 1024 x 1 KB; about 5.7 MB in all
#: (``test_the_receipt_of_the_fullest_list_reads_back_under_its_cap``). The receipt is written by the generator's
#: process, which the reader does not trust more than any file a caller passes.
MAX_RECEIPT_BYTES = 8 << 20

_Count = Annotated[int, Field(strict=True, ge=0)]


class LintKeyData(BaseModel, frozen=True, extra="forbid"):
    """The readability lint of a whole design, counted.

    Attributes:
        errors: findings of severity error.
        warnings: findings of severity warning.
        crossings: ``crossings`` findings (wires crossing without a junction).
    """

    errors: _Count
    warnings: _Count
    crossings: _Count


class ReceiptEntry(BaseModel, frozen=True, extra="forbid"):
    """One entry of the list and what became of it.

    Attributes:
        index: its place in the list, 0 for the first.
        entry: the entry as the list holds it.
        reason: why it was refused; ``None`` when it was applied or stale.
        detail: what was found, one line; empty when applied.
    """

    index: Annotated[int, Field(strict=True, ge=0, lt=MAX_SHEET_CHANGES)]
    entry: SheetChangeEntry
    reason: Refusal | None
    detail: Annotated[str, Field(max_length=MAX_DETAIL)]


class DragReceipt(BaseModel, frozen=True, extra="forbid"):
    """What a design's write did with its change list.

    Attributes:
        protocol: the receipt's format, :data:`RECEIPT_PROTOCOL`.
        kicad_skill: the version of the kicad_skill that wrote it (the generator's, not the judge's).
        applied: the entries drawn, in list order.
        stale: the entries whose sheet, part or label is not where they say, in list order; skipped.
        refused: the entries whose move would damage the drawing, in list order; put back.
        lint_before: the lint of the design as the generator drew it.
        lint_after: the lint of the design with the applied entries.
        written: the sheet files written, the root first; none when a refused entry stopped a real write.
    """

    protocol: Literal[1]
    kicad_skill: Annotated[str, Field(min_length=1, max_length=64)]
    applied: tuple[ReceiptEntry, ...] = Field(max_length=MAX_SHEET_CHANGES)
    stale: tuple[ReceiptEntry, ...] = Field(max_length=MAX_SHEET_CHANGES)
    refused: tuple[ReceiptEntry, ...] = Field(max_length=MAX_SHEET_CHANGES)
    lint_before: LintKeyData
    lint_after: LintKeyData
    written: tuple[SheetFile, ...] = Field(max_length=MAX_WRITTEN)


def _lint(key: LintKey) -> LintKeyData:
    return LintKeyData(errors=key.errors, warnings=key.warnings, crossings=key.crossings)


def _entry(outcome: ChangeOutcome) -> ReceiptEntry:
    detail = outcome.detail if len(outcome.detail) <= MAX_DETAIL else outcome.detail[: MAX_DETAIL - 3] + "..."
    return ReceiptEntry(index=outcome.index, entry=entry_of(outcome.change), reason=outcome.refusal, detail=detail)


def receipt_of(changed: ChangedDesign[Any], *, written: Sequence[str]) -> DragReceipt:
    """The receipt of ``changed``, the files ``written`` named (bare names, the root first)."""
    return DragReceipt(
        protocol=RECEIPT_PROTOCOL,
        kicad_skill=__init__conf__.version,
        applied=tuple(_entry(o) for o in changed.applied),
        stale=tuple(_entry(o) for o in changed.stale),
        refused=tuple(_entry(o) for o in changed.refused),
        lint_before=_lint(changed.lint_before),
        lint_after=_lint(changed.lint_after),
        written=tuple(written),
    )


def write_receipt(folder: Path, receipt: DragReceipt) -> Path:
    """Write ``receipt`` as ``drag-receipt.json`` into ``folder`` (UTF-8, indented) and return its path.

    The receipt is a record of the write, not a design file, so it is written plainly rather than through the write
    guard: an earlier receipt there is replaced.
    """
    path = folder / RECEIPT
    path.write_bytes(receipt.model_dump_json(indent=2).encode("utf-8") + b"\n")
    return path


def read_receipt(path: str | Path) -> DragReceipt:
    """The receipt at ``path``.

    Raises:
        InputError: the file is missing or not a ``.json``, larger than :data:`MAX_RECEIPT_BYTES`, not JSON within
            the shared caps, or not a receipt of protocol 1 (one ``field: reason`` per problem).
    """
    source, held = capped_json(path, role="drag receipt", max_bytes=MAX_RECEIPT_BYTES)
    return validated(DragReceipt, held, source=source)
