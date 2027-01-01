"""Footprints of one board that share a reference, as mounting holes placed by hand do (``REF**``).

KiCad allows it. A tool told to hold ``REF**`` holds the first of them only, so what is to stand is locked in the board
itself, footprint by footprint.

Example:
    >>> board = '(kicad_pcb (footprint "A:B" (layer "F.Cu") (at 1 1) (property "Reference" "H" (at 0 0))))'
    >>> lock_footprints(board, ["H"])[11:44]
    '(footprint "A:B" (locked yes) (la'
"""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.sexpr import spans
from kicad_skill.domain.text_splice import TextEdit, splice

if TYPE_CHECKING:
    from collections.abc import Collection

    from kicad_skill.domain.pcb.geometry import BoardGeometry, FootprintView

__all__ = ["lock_footprints", "shared_references"]


def shared_references(board: BoardGeometry) -> dict[str, tuple[FootprintView, ...]]:
    """Each reference more than one footprint of ``board`` has, with those footprints in file order."""
    named: dict[str, list[FootprintView]] = defaultdict(list)
    for fp in board.footprints:
        named[fp.reference].append(fp)
    return {ref: tuple(twins) for ref, twins in named.items() if len(twins) > 1}


def lock_footprints(text: str, references: Collection[str]) -> str:
    """The board ``text`` with every footprint whose reference is in ``references`` locked, as KiCad writes it.

    A locked one stays as it is written. Without a footprint to lock the text comes back unchanged.
    """
    items = (item for item in spans(text).items if item.head == "footprint")
    names = read_board(text).footprints  # one for each of the items, in the same order
    return splice(
        text,
        (
            TextEdit(item.items[1].end, item.items[1].end, " (locked yes)")
            for item, fp in zip(items, names, strict=True)
            if fp.reference in references and not fp.locked
        ),
    )
