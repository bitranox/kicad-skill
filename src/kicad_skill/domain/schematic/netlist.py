"""The board's KiCad netlist (.net): which parts exist and which pins each net joins.

This module reads netlist text; ``kicad_skill.adapters.kicad_files`` reads it from a file.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from kicad_skill.domain.sexpr import head, loads

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = ["Netlist", "Part", "PinRef", "parse_netlist"]

PinRef = tuple[str, str]  # (reference, pin number)


@dataclass(frozen=True)
class Part:
    """One part of the board: reference, value, footprint, library symbol and each pin's net."""

    ref: str
    value: str
    footprint: str
    lib_id: str
    pins: Mapping[str, str]  # pin number -> net name


@dataclass(frozen=True)
class Netlist:
    """Every part by reference, and every net with the pins it joins."""

    parts: Mapping[str, Part]
    nets: Mapping[str, frozenset[PinRef]]


def _children(node: Any, name: str) -> list[Any]:
    return [c for c in node if head(c) == name]


def _text(node: Any, name: str) -> str:
    found = _children(node, name)
    return str(found[0][1]) if found and len(found[0]) > 1 else ""


def _part(comp: Any) -> Part:
    source = _children(comp, "libsource")
    lib_id = f"{_text(source[0], 'lib')}:{_text(source[0], 'part')}" if source else ""
    return Part(_text(comp, "ref"), _text(comp, "value"), _text(comp, "footprint"), lib_id, {})


def parse_netlist(text: str) -> Netlist:
    """Parts and nets of a KiCad s-expression netlist (format ``kicadsexpr``)."""
    tree = loads(text)
    parts = {p.ref: p for p in map(_part, _children(_children(tree, "components")[0], "comp"))}
    pins: dict[str, dict[str, str]] = {ref: {} for ref in parts}
    nets: dict[str, frozenset[PinRef]] = {}
    for net in _children(_children(tree, "nets")[0], "net"):
        name = _text(net, "name")
        members = frozenset((_text(n, "ref"), _text(n, "pin")) for n in _children(net, "node"))
        nets[name] = members
        for ref, pin in members:
            pins[ref][pin] = name
    return Netlist({ref: replace(p, pins=pins[ref]) for ref, p in parts.items()}, nets)
