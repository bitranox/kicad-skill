"""The board's KiCad netlist (.net): which parts exist and which pins each net joins.

This module reads netlist text; ``kicad_skill.adapters.kicad_files`` reads it from a file.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from kicad_skill.domain.sexpr import head, loads

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = ["Netlist", "Part", "PinRef", "parse_netlist"]

PinRef = tuple[str, str]  # (reference, pin number)


@dataclass(frozen=True)
class Part:
    """One part of the board: reference, value, footprint, library symbol, each pin's net, its fields and sheet.

    ``fields`` holds the netlist's ``(fields ...)`` of the part by name (``LCSC``, ``MPN``,
    ``Datasheet``, ...), as the netlist writes them; empty for a part built without them.
    ``sheetpath`` is the sheet path the netlist puts the part on (``(sheetpath (names "/power1/"))``):
    SKiDL writes each ``Group`` there, KiCad each hierarchical sheet, so a drawing script can pick
    a block's parts by it; ``""`` when the netlist gives none.
    ``pin_types`` holds each pin's electrical type as the netlist writes it (``POWER-IN`` from
    SKiDL and KiCad 10, ``passive`` from older writers), only for pins whose node names one.
    """

    ref: str
    value: str
    footprint: str
    lib_id: str
    pins: Mapping[str, str]  # pin number -> net name
    fields: Mapping[str, str] = field(default_factory=lambda: {})
    sheetpath: str = ""
    pin_types: Mapping[str, str] = field(default_factory=lambda: {})  # pin number -> electrical type


@dataclass(frozen=True)
class Netlist:
    """Every part by reference, every net with the pins it joins, and the tool that wrote it.

    ``tool`` is the ``(design (tool ...))`` text (``SKiDL (3.0.0)``, ``Eeschema 10.0.8``), ``""`` when
    the netlist gives none: what tells a reader whose naming rules the sheet paths follow.
    """

    parts: Mapping[str, Part]
    nets: Mapping[str, frozenset[PinRef]]
    tool: str = ""


def _children(node: Any, name: str) -> list[Any]:
    return [c for c in node if head(c) == name]


def _text(node: Any, name: str) -> str:
    found = _children(node, name)
    return str(found[0][1]) if found and len(found[0]) > 1 else ""


def _fields(comp: Any) -> dict[str, str]:
    """``(fields (field (name "LCSC") "C25804") ...)`` as ``{"LCSC": "C25804"}``; a field without a value is ``""``."""
    found: dict[str, str] = {}
    for block in _children(comp, "fields"):
        for item in _children(block, "field"):
            name = _text(item, "name")
            values = [str(v) for v in item[1:] if not isinstance(v, list)]
            found[name] = values[0] if values else ""
    return found


def _part(comp: Any) -> Part:
    source = _children(comp, "libsource")
    lib_id = f"{_text(source[0], 'lib')}:{_text(source[0], 'part')}" if source else ""
    path = _children(comp, "sheetpath")
    sheetpath = _text(path[0], "names") if path else ""
    return Part(
        _text(comp, "ref"), _text(comp, "value"), _text(comp, "footprint"), lib_id, {}, _fields(comp), sheetpath
    )


def parse_netlist(text: str) -> Netlist:
    """Parts and nets of a KiCad s-expression netlist (format ``kicadsexpr``)."""
    tree = loads(text)
    parts = {p.ref: p for p in map(_part, _children(_children(tree, "components")[0], "comp"))}
    pins: dict[str, dict[str, str]] = {ref: {} for ref in parts}
    types: dict[str, dict[str, str]] = {ref: {} for ref in parts}
    nets: dict[str, frozenset[PinRef]] = {}
    for net in _children(_children(tree, "nets")[0], "net"):
        name = _text(net, "name")
        nodes = _children(net, "node")
        nets[name] = frozenset((_text(n, "ref"), _text(n, "pin")) for n in nodes)
        for node in nodes:
            ref, pin, kind = _text(node, "ref"), _text(node, "pin"), _text(node, "pintype")
            pins[ref][pin] = name
            if kind:
                types[ref][pin] = kind
    design = _children(tree, "design")
    tool = _text(design[0], "tool") if design else ""
    built = {ref: replace(p, pins=pins[ref], pin_types=types[ref]) for ref, p in parts.items()}
    return Netlist(built, nets, tool)
