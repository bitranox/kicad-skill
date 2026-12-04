"""Symbols from the installed KiCad libraries: pins, body outline, field positions.

A library file holds top-level ``(symbol "Name" ...)`` entries. Graphics and pins sit in
unit sub-symbols named ``Name_<unit>_<style>``: unit 0 is drawn in every unit, style 2
is the De Morgan alternative (ignored here). A derived symbol carries ``(extends
"Parent")`` and only its own properties; it is flattened onto its parent, the way KiCad
stores it inside a schematic.

This module reads library text handed to it by a :class:`SymbolSource`;
``kicad_skill.adapters.kicad_files`` supplies one that reads KiCad's installed libraries.
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol, cast

from kicad_skill.domain.sexpr import head, loads

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    from kicad_skill.domain.schematic.geometry import Point

__all__ = ["LibPin", "LibSymbol", "SymbolLibrary", "SymbolSource"]


@dataclass(frozen=True)
class LibPin:
    """One pin of a library symbol: number, name, unit, connection point, electrical type and inner end.

    Attributes:
        number: the pin number.
        name: the pin name.
        unit: the unit it is drawn in; 0 for every unit.
        at: the connection point, library coordinates (y up).
        kind: KiCad's electrical type (``input``, ``output``, ``power_in``, ``passive``, ...).
        end: the pin line's other end, where it meets the body; ``at`` for a pin of length 0.
    """

    number: str
    name: str
    unit: int
    at: Point
    kind: str = "unspecified"
    end: Point | None = None


@dataclass(frozen=True)
class LibSymbol:
    """A library symbol, flattened: pins, unit count, body outline, field positions, definition."""

    lib_id: str
    pins: tuple[LibPin, ...]
    units: int
    body: tuple[float, float, float, float]  # x0, y0, x1, y1 in library coordinates
    fields: Mapping[str, Point]
    is_power: bool
    definition: list[Any]  # flattened, named lib_id, ready for a schematic's lib_symbols
    outlines: Mapping[int, tuple[float, float, float, float]] = field(default_factory=lambda: {})

    def unit_pins(self, unit: int) -> list[LibPin]:
        """Pins drawn in ``unit``: its own plus the ones common to every unit."""
        return [p for p in self.pins if p.unit in (unit, 0)]

    def unit_outline(self, unit: int) -> tuple[float, float, float, float] | None:
        """x0, y0, x1, y1 of the graphics drawn in ``unit`` (pins left out), library coordinates; None: none drawn."""
        boxes = [box for u, box in self.outlines.items() if u in (unit, 0)]
        if not boxes:
            return None
        return (
            min(b[0] for b in boxes),
            min(b[1] for b in boxes),
            max(b[2] for b in boxes),
            max(b[3] for b in boxes),
        )

    def unit_body(self, unit: int) -> tuple[float, float, float, float]:
        """x0, y0, x1, y1 of what ``unit`` draws, its graphics and its pins, library coordinates.

        ``body`` spans every unit, so a gate of a quad buffer would be measured as tall as the
        unit holding the package's power pins. A one-unit symbol, or one whose unit graphics
        are unknown, is its ``body``.
        """
        graphics = self.unit_outline(unit)
        if self.units == 1 or graphics is None:
            return self.body
        points = [p.at for p in self.unit_pins(unit)] + [(graphics[0], graphics[1]), (graphics[2], graphics[3])]
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        return (min(xs), min(ys), max(xs), max(ys))


class SymbolSource(Protocol):
    """Where a :class:`SymbolLibrary` gets the text of a library file such as ``Device.kicad_sym``."""

    def library_text(self, library: str) -> str:
        """The text of library ``library`` (``"Device"``).

        Raises:
            LookupError: there is no such library; the message says where it was looked for.
        """
        ...


def _child(node: list[Any], name: str) -> Any:
    return next((c for c in node if head(c) == name), None)


def _children(node: list[Any], name: str) -> Iterator[Any]:
    return (c for c in node if head(c) == name)


def _unit_and_style(unit_name: str) -> tuple[int, int]:
    _, unit, style = unit_name.rsplit("_", 2)
    return int(unit), int(style)


def _drawn_units(symbol: list[Any]) -> Iterator[tuple[int, list[Any]]]:
    for sub in _children(symbol, "symbol"):
        unit, style = _unit_and_style(str(sub[1]))
        if style in (0, 1):
            yield unit, sub


def _pin(raw: list[Any], unit: int) -> LibPin:
    name = _child(raw, "name")
    number = _child(raw, "number")
    start, end = _pin_points(raw)
    return LibPin(str(number[1]), str(name[1]), unit, start, kind=str(raw[1]), end=end)


def _pin_points(raw: list[Any]) -> list[Point]:
    at = _child(raw, "at")
    length = float(_child(raw, "length")[1])
    x, y, angle = float(at[1]), float(at[2]), math.radians(float(at[3]))
    return [(x, y), (x + length * math.cos(angle), y + length * math.sin(angle))]


def _xy(node: Any) -> Point:
    return float(node[1]), float(node[2])


def _graphic_points(item: list[Any]) -> list[Point]:
    kind = head(item)
    if kind == "rectangle":
        return [_xy(_child(item, "start")), _xy(_child(item, "end"))]
    if kind in ("polyline", "bezier"):
        return [_xy(p) for p in _children(_child(item, "pts"), "xy")]
    if kind == "arc":
        return [_xy(_child(item, k)) for k in ("start", "mid", "end")]
    if kind == "circle":
        (cx, cy), r = _xy(_child(item, "center")), float(_child(item, "radius")[1])
        return [(cx - r, cy - r), (cx + r, cy + r)]
    if kind == "pin":
        return _pin_points(item)
    return []


def _body(symbol: list[Any]) -> tuple[float, float, float, float]:
    points = [p for _, sub in _drawn_units(symbol) for item in sub for p in _graphic_points(item)]
    if not points:
        return (-1.27, -1.27, 1.27, 1.27)
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return (min(xs), min(ys), max(xs), max(ys))


def _outlines(symbol: list[Any]) -> dict[int, tuple[float, float, float, float]]:
    """Each unit's graphics box without its pins, by unit (0: drawn in every unit)."""
    points: dict[int, list[Point]] = {}
    for unit, sub in _drawn_units(symbol):
        points.setdefault(unit, []).extend(p for item in sub if head(item) != "pin" for p in _graphic_points(item))
    return {
        unit: (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))
        for unit, pts in points.items()
        if pts
    }


def _fields(symbol: list[Any]) -> dict[str, Point]:
    return {str(p[1]): _xy(_child(p, "at")) for p in _children(symbol, "property")}


def _flatten(name: str, index: Mapping[str, list[Any]]) -> list[Any]:
    """The symbol ``name`` with any ``extends`` chain resolved onto its parents."""
    node = index[name]
    parent_ref = _child(node, "extends")
    if parent_ref is None:
        return copy.deepcopy(node)
    parent = _flatten(str(parent_ref[1]), index)
    own = {str(p[1]): p for p in _children(node, "property")}
    flat: list[Any] = [node[0], name]
    for item in parent[2:]:
        if head(item) == "property" and str(item[1]) in own:
            flat.append(copy.deepcopy(own.pop(str(item[1]))))
        elif head(item) == "symbol":
            unit = copy.deepcopy(item)
            unit[1] = name + str(item[1])[len(str(parent[1])) :]
            flat.append(unit)
        else:
            flat.append(copy.deepcopy(item))
    flat.extend(copy.deepcopy(p) for p in own.values())
    return flat


def _build(lib_id: str, flat: list[Any]) -> LibSymbol:
    pins = tuple(_pin(p, unit) for unit, sub in _drawn_units(flat) for p in _children(sub, "pin"))
    units = max((unit for unit, _ in _drawn_units(flat)), default=1) or 1
    definition = [flat[0], lib_id, *flat[2:]]
    is_power = _child(flat, "power") is not None
    return LibSymbol(lib_id, pins, units, _body(flat), _fields(flat), is_power, definition, _outlines(flat))


class SymbolLibrary:
    """Loads symbols by ``Library:Name`` from the libraries ``source`` hands over, parsing each library once."""

    def __init__(self, source: SymbolSource) -> None:
        self.source = source
        self._files: dict[str, dict[str, list[Any]]] = {}
        self._symbols: dict[str, LibSymbol] = {}

    def _index(self, library: str) -> dict[str, list[Any]]:
        if library not in self._files:
            tree = loads(self.source.library_text(library))
            if head(tree) != "kicad_symbol_lib":
                raise LookupError(f"symbol library {library!r} is not a KiCad symbol library")
            self._files[library] = {str(s[1]): s for s in _children(cast("list[Any]", tree), "symbol")}
        return self._files[library]

    def load(self, lib_id: str) -> LibSymbol:
        """The symbol ``lib_id`` (``"Device:R"``).

        Raises:
            LookupError: the library file or the symbol in it does not exist.
        """
        if lib_id not in self._symbols:
            library, _, name = lib_id.partition(":")
            try:
                index = self._index(library)
            except LookupError as err:
                raise LookupError(f"{lib_id}: {err}") from err
            if name not in index:
                raise LookupError(f"{lib_id}: no symbol {name!r} in library {library!r}")
            self._symbols[lib_id] = _build(lib_id, _flatten(name, index))
        return self._symbols[lib_id]
