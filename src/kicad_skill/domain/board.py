"""What the checks and fab export need from a ``.kicad_pcb``: its copper layers and its footprints.

Read with the analysis view (:func:`kicad_skill.domain.sexpr.parse`) of the board text; no KiCad
needed. A board that does not parse whole is refused, because a partial layer list would quietly
leave copper layers out of the Gerbers.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from kicad_skill.domain.sexpr import parse

if TYPE_CHECKING:
    from kicad_skill.domain.sexpr import Node

__all__ = ["COPPER_TYPES", "BoardFileError", "copper_layers", "fab_layers", "footprint_references"]

#: Layer types KiCad gives copper layers; ``user`` layers are never copper.
COPPER_TYPES = frozenset({"signal", "power", "mixed", "jumper"})

#: Every non-copper layer a board house needs, by KiCad's untranslated layer names.
FAB_NON_COPPER = ("F.Mask", "B.Mask", "F.SilkS", "B.SilkS", "F.Paste", "B.Paste", "Edge.Cuts")

_INNER = re.compile(r"In(\d+)\.Cu")


class BoardFileError(ValueError):
    """The text is not a whole ``.kicad_pcb``; the message says why."""


def _board(text: str) -> list[Node]:
    result = parse(text)
    tree = result.tree
    if result.problems:
        raise BoardFileError(f"the board file does not parse whole: {'; '.join(result.problems)}")
    if not (isinstance(tree, list) and tree and tree[0] == "kicad_pcb"):
        raise BoardFileError("not a KiCad board: the file does not start with (kicad_pcb")
    return tree


def _children(node: list[Node], name: str) -> list[list[Node]]:
    return [c for c in node if isinstance(c, list) and c and c[0] == name]


def _copper_order(name: str) -> int:
    if name == "F.Cu":
        return 0
    inner = _INNER.fullmatch(name)
    return int(inner[1]) if inner else 1_000_000  # B.Cu, always the bottom of the stack


def copper_layers(text: str) -> tuple[str, ...]:
    """The board's copper layers, top to bottom (``F.Cu``, ``In1.Cu`` ..., ``B.Cu``).

    Raises:
        BoardFileError: the text is not a whole board, or it declares no copper layer.

    Example:
        >>> board = '(kicad_pcb (layers (0 "F.Cu" signal) (4 "In1.Cu" power) (2 "B.Cu" signal) (5 "F.SilkS" user)))'
        >>> copper_layers(board)
        ('F.Cu', 'In1.Cu', 'B.Cu')
    """
    found: list[str] = []
    for layers in _children(_board(text), "layers"):
        for layer in layers[1:]:
            match layer:  # (ordinal "name" type ["user name"])
                case [str(), str(name), str(kind), *_] if kind in COPPER_TYPES:
                    found.append(name)
                case _:
                    pass
    if not found:
        raise BoardFileError("the board declares no copper layer")
    return tuple(sorted(found, key=_copper_order))


def fab_layers(copper: tuple[str, ...]) -> tuple[str, ...]:
    """The layers a board house needs for a board with ``copper``: copper, mask, silk, paste, outline.

    Example:
        >>> fab_layers(("F.Cu", "B.Cu"))[:3]
        ('F.Cu', 'B.Cu', 'F.Mask')
    """
    return (*copper, *FAB_NON_COPPER)


def _first_atom(node: list[Node], name: str) -> str:
    found = _children(node, name)
    return str(found[0][1]) if found and len(found[0]) > 1 else ""


def _reference(footprint: list[Node]) -> str:
    for node in footprint:
        match node:
            case ["property", "Reference", str(ref), *_]:
                return ref
            case ["fp_text", "reference", str(ref), *_]:  # KiCad 7 and older
                return ref
            case _:
                pass
    return ""


def footprint_references(text: str) -> dict[str, str]:
    """Each footprint's UUID mapped to its reference designator.

    DRC reports name a footprint by this UUID (``tstamp`` in boards older than KiCad 8), so this
    map turns a report item into ``R1`` without reading its translated description.

    Raises:
        BoardFileError: the text is not a whole board.

    Example:
        >>> board = '(kicad_pcb (footprint "R" (uuid "u-1") (property "Reference" "R1")))'
        >>> footprint_references(board)
        {'u-1': 'R1'}
    """
    refs: dict[str, str] = {}
    for footprint in _children(_board(text), "footprint"):
        uuid = _first_atom(footprint, "uuid") or _first_atom(footprint, "tstamp")
        if uuid:
            refs[uuid] = _reference(footprint)
    return refs
