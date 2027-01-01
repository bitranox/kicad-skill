"""What the checks and fab export need from a ``.kicad_pcb``: its copper layers and its footprints.

Read with the analysis view (:func:`kicad_skill.domain.sexpr.parse`) of the board text; no KiCad
needed. A board that does not parse whole is refused, because a partial layer list would quietly
leave copper layers out of the Gerbers.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from kicad_skill.domain.schematic.netlist import Netlist, Part, PinRef
from kicad_skill.domain.sexpr import parse

if TYPE_CHECKING:
    from kicad_skill.domain.sexpr import Node

__all__ = [
    "COPPER_TYPES",
    "BoardFileError",
    "board_netlist",
    "copper_layers",
    "copper_order",
    "fab_layers",
    "footprint_references",
    "pad_net",
]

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


def copper_order(name: str) -> int:
    """The place of the copper layer ``name`` in any stack, from the front."""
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
    return tuple(sorted(found, key=copper_order))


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


def pad_net(pad: list[Node]) -> str:
    """The net a pad of the analysis view names, in KiCad 10's ``(net "N")`` or KiCad 9's ``(net 3 "N")`` form.

    Returns ``""`` for a pad on no net.

    Example:
        >>> pad_net(parse('(pad "1" smd (net "VIN"))').tree), pad_net(parse('(pad "1" smd (net 3 "A{slash}B"))').tree)
        ('VIN', 'A/B')
    """
    for node in pad:
        match node:
            case ["net", str(name)]:  # KiCad 10: (net "GND")
                return name
            case ["net", str(), str(name)]:  # KiCad 9 and older: (net 3 "GND")
                return name
            case _:
                pass
    return ""


def _property(footprint: list[Node], name: str) -> str:
    for node in footprint:
        match node:
            case ["property", str(key), str(value), *_] if key == name:
                return value
            case _:
                pass
    return ""


def _board_part(footprint: list[Node], nets: dict[str, set[PinRef]]) -> Part:
    ref = _reference(footprint)
    pins: dict[str, str] = {}
    for pad in _children(footprint, "pad"):
        number = pad[1] if len(pad) > 1 and isinstance(pad[1], str) else ""
        net = pad_net(pad)
        if number and net:
            pins[number] = net
            nets.setdefault(net, set()).add((ref, number))
    fp_id = footprint[1] if len(footprint) > 1 and isinstance(footprint[1], str) else ""
    return Part(ref=ref, value=_property(footprint, "Value"), footprint=fp_id, lib_id="", pins=pins)


def board_netlist(text: str) -> Netlist:
    """The board's own netlist: every footprint with a reference, and the pads each net joins.

    Read from the nets the board file assigns to its pads, which is what KiCad compares with
    the schematic; copper that is drawn but not assigned is DRC's business, not this list's.
    Pads without a number (mounting holes) and pads on no net join nothing.

    Raises:
        BoardFileError: the text is not a whole board.

    Example:
        >>> board = '''(kicad_pcb (footprint "R" (property "Reference" "R1")
        ...   (pad "1" smd (net "VIN")) (pad "2" smd (net 2 "OUT")) (pad "" np_thru_hole)))'''
        >>> sorted(board_netlist(board).nets["OUT"])
        [('R1', '2')]
    """
    parts: dict[str, Part] = {}
    nets: dict[str, set[PinRef]] = {}
    for footprint in _children(_board(text), "footprint"):
        if _reference(footprint):
            part = _board_part(footprint, nets)
            parts[part.ref] = part
    return Netlist(parts=parts, nets={name: frozenset(members) for name, members in nets.items()})
