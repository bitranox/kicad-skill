"""Bill of materials from a netlist: one row per value and footprint."""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kicad_skill.domain.fab.refs import natural_key

if TYPE_CHECKING:
    from collections.abc import Iterable

    from kicad_skill.domain.schematic.netlist import Part

__all__ = ["BOM_HEADER", "NOT_PARTS", "BomRow", "bom_csv", "bom_rows"]

#: Footprint libraries that are board features, not parts anyone orders.
NOT_PARTS = ("MountingHole:",)

BOM_HEADER = ("Qty", "References", "Value", "Footprint")


@dataclass(frozen=True)
class BomRow:
    """Identical parts: their references in natural order, the shared value and footprint."""

    refs: tuple[str, ...]
    value: str
    footprint: str

    @property
    def qty(self) -> int:
        """How many parts the row stands for."""
        return len(self.refs)


def bom_rows(parts: Iterable[Part]) -> list[BomRow]:
    """Group ``parts`` by value and footprint, skipping board features such as mounting holes.

    Args:
        parts: the board's parts, such as ``read_netlist(...).parts.values()``.

    Returns:
        One row per value and footprint, references in natural order (R2 before R10), rows
        ordered by their first reference.
    """
    groups: dict[tuple[str, str], list[str]] = {}
    for part in parts:
        if part.footprint.startswith(NOT_PARTS):
            continue
        groups.setdefault((part.value, part.footprint), []).append(part.ref)
    rows = [
        BomRow(refs=tuple(sorted(refs, key=natural_key)), value=value, footprint=footprint)
        for (value, footprint), refs in groups.items()
    ]
    return sorted(rows, key=lambda row: natural_key(row.refs[0]))


def bom_csv(rows: Iterable[BomRow]) -> str:
    """The BOM as CSV text: ``Qty, References, Value, Footprint``, references space-separated.

    Lines end in CRLF, as the csv module and RFC 4180 have it; write the text with ``newline=""``.

    Example:
        >>> print(bom_csv([BomRow(refs=("R1", "R2"), value="10k", footprint="R:R_0603")]), end="")
        Qty,References,Value,Footprint
        2,R1 R2,10k,R:R_0603
    """
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(BOM_HEADER)
    for row in rows:
        writer.writerow([row.qty, " ".join(row.refs), row.value, row.footprint])
    return out.getvalue()
