"""A KiCad footprint (``.kicad_mod``) as an editable s-expression tree.

Coordinates are millimetres in KiCad's footprint frame: x to the right, y DOWN, the origin
where the library author put it (usually pin 1). This module works on footprint text;
``kicad_skill.adapters.kicad_files`` reads and writes ``.kicad_mod`` files.
"""

from __future__ import annotations

import copy
import math
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, TypeVar, cast

from kicad_skill.domain.sexpr import Symbol, dumps, loads

if TYPE_CHECKING:
    from collections.abc import Iterable

__all__ = ["Box", "Footprint", "FootprintError", "Graphic", "Pad", "PadSpec", "Point"]

Point = tuple[float, float]

_SHAPES = frozenset({"fp_line", "fp_rect", "fp_circle", "fp_arc", "fp_poly"})
_UUID_NAMESPACE = uuid.UUID("6f1c3d1e-5a0b-4c2e-9a57-2b8f0c6d4e11")


class FootprintError(ValueError):
    """A footprint is malformed, or an edit names something it does not have."""


@dataclass(frozen=True)
class Box:
    """An axis-aligned rectangle; ``(x0, y0)`` is the top-left corner (KiCad's y points down)."""

    x0: float
    y0: float
    x1: float
    y1: float

    def __post_init__(self) -> None:
        if self.x0 >= self.x1:
            raise ValueError(f"x0 must be below x1, got {self.x0} and {self.x1}")
        if self.y0 >= self.y1:
            raise ValueError(f"y0 must be below y1, got {self.y0} and {self.y1}")

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def height(self) -> float:
        return self.y1 - self.y0

    @property
    def centre(self) -> Point:
        return ((self.x0 + self.x1) / 2, (self.y0 + self.y1) / 2)

    def contains(self, point: Point) -> bool:
        return self.x0 <= point[0] <= self.x1 and self.y0 <= point[1] <= self.y1

    def grown(self, margin: float) -> Box:
        """The box moved outward by ``margin`` on every side (inward when negative)."""
        return Box(self.x0 - margin, self.y0 - margin, self.x1 + margin, self.y1 + margin)


@dataclass(frozen=True)
class PadSpec:
    """What a pad should be: the input of :meth:`Footprint.add_pad` and :meth:`Footprint.replace_pad`."""

    number: str
    kind: str  # thru_hole, np_thru_hole, smd, connect
    shape: str  # circle, rect, oval, roundrect, ...
    at: Point
    size: Point
    drill: float | None = None
    offset: Point = (0.0, 0.0)  # copper centre relative to the hole
    layers: tuple[str, ...] = ("*.Cu", "*.Mask")
    zone_connect: int | None = None  # 0 none, 1 thermal relief, 2 solid; None inherits from the zone


@dataclass(frozen=True)
class Pad(PadSpec):
    """A pad as read from the file; ``node`` is the s-expression it was read from."""

    node: list[Any] = field(default_factory=list[Any], compare=False, repr=False)


@dataclass(frozen=True)
class Graphic:
    """A drawn shape (line, rectangle, circle, arc, polygon) on one layer."""

    kind: str
    layer: str
    start: Point | None
    end: Point | None


def _head(node: Any) -> str | None:
    if isinstance(node, list) and node and isinstance(node[0], Symbol):
        return node[0].value()
    return None


def _items(node: list[Any], key: str) -> list[list[Any]]:
    return [cast("list[Any]", child) for child in node if _head(child) == key]


def _first(node: list[Any], key: str) -> list[Any] | None:
    found = _items(node, key)
    return found[0] if found else None


def _point(node: list[Any] | None) -> Point | None:
    return None if node is None else (float(node[1]), float(node[2]))


def _word(node: Any) -> str:
    return node.value() if isinstance(node, Symbol) else str(node)


def _drill(node: list[Any] | None) -> tuple[float | None, Point]:
    if node is None:
        return None, (0.0, 0.0)
    numbers = [float(x) for x in node[1:] if isinstance(x, (int, float))]
    return (numbers[0] if numbers else None), _point(_first(node, "offset")) or (0.0, 0.0)


def _read_pad(node: list[Any]) -> Pad:
    drill, offset = _drill(_first(node, "drill"))
    layers = _first(node, "layers")
    zone = _first(node, "zone_connect")
    return Pad(
        number=str(node[1]),
        kind=_word(node[2]),
        shape=_word(node[3]),
        at=_point(_first(node, "at")) or (0.0, 0.0),
        size=_point(_first(node, "size")) or (0.0, 0.0),
        drill=drill,
        offset=offset,
        layers=tuple(str(x) for x in layers[1:]) if layers else (),
        zone_connect=int(zone[1]) if zone else None,
        node=node,
    )


def _pad_node(spec: PadSpec) -> list[Any]:
    node: list[Any] = [
        Symbol("pad"),
        spec.number,
        Symbol(spec.kind),
        Symbol(spec.shape),
        [Symbol("at"), *spec.at],
        [Symbol("size"), *spec.size],
    ]
    if spec.drill is not None:
        drill: list[Any] = [Symbol("drill"), spec.drill]
        if spec.offset != (0.0, 0.0):
            drill.append([Symbol("offset"), *spec.offset])
        node.append(drill)
    node.append([Symbol("layers"), *spec.layers])
    if spec.zone_connect is not None:
        node.append([Symbol("zone_connect"), spec.zone_connect])
    return node


def _read_graphic(node: list[Any]) -> Graphic:
    layer = _first(node, "layer")
    return Graphic(
        _head(node) or "", str(layer[1]) if layer else "", _point(_first(node, "start")), _point(_first(node, "end"))
    )


def _walk(node: list[Any], key: str) -> list[list[Any]]:
    found: list[list[Any]] = []
    for child in node:
        if not isinstance(child, list):
            continue
        child_list = cast("list[Any]", child)
        if _head(child_list) == key:
            found.append(child_list)
        else:
            found.extend(_walk(child_list, key))
    return found


_POSITIONS = frozenset({"at", "start", "end", "center", "mid", "xy"})


def _translate(node: list[Any], offset: Point) -> None:
    """Shift every absolute position inside ``node``.

    A drill's ``(offset dx dy)`` is relative to its pad: it is not one of ``_POSITIONS``, so it stays.
    """
    for child in node:
        if not isinstance(child, list):
            continue
        child_list = cast("list[Any]", child)
        if _head(child_list) in _POSITIONS:
            child_list[1] = round(float(child_list[1]) + offset[0], 4)
            child_list[2] = round(float(child_list[2]) + offset[1], 4)
        else:
            _translate(child_list, offset)


def _drill_matches(pad: Pad, drill: float | None) -> bool:
    return drill is None or (pad.drill is not None and math.isclose(pad.drill, drill))


_HEAD_AND_NAME = 2  # (footprint "name" ...)
_FootprintT = TypeVar("_FootprintT", bound="Footprint")


class Footprint:
    """One footprint, edited in place; :meth:`text` writes it back in KiCad's format."""

    def __init__(self, tree: Any) -> None:
        if _head(tree) != "footprint" or len(tree) < _HEAD_AND_NAME:
            raise FootprintError('not a KiCad footprint: the text must start with (footprint "name" ...)')
        self._tree = cast("list[Any]", tree)

    @classmethod
    def parse(cls: type[_FootprintT], text: str) -> _FootprintT:
        """The footprint in ``text`` (the content of a ``.kicad_mod`` file).

        Raises:
            FootprintError: the text is not a footprint.
            SexprError: the text is not a well-formed s-expression.
        """
        return cls(loads(text))

    @property
    def name(self) -> str:
        return str(self._tree[1])

    @property
    def description(self) -> str:
        descr = _first(self._tree, "descr")
        return str(descr[1]) if descr else ""

    def rename(self, name: str, *, description: str | None = None) -> None:
        """Set the footprint name (and its Value text, which KiCad shows on the fab layer)."""
        self._tree[1] = name
        value = self._property_node("Value")
        if value is not None:
            value[2] = name
        if description is None:
            return
        descr = _first(self._tree, "descr")
        if descr is None:
            self._tree.insert(2, [Symbol("descr"), description])
        else:
            descr[1] = description

    def _property_node(self, name: str) -> list[Any] | None:
        return next((p for p in _items(self._tree, "property") if str(p[1]) == name), None)

    def _property(self, name: str) -> list[Any]:
        node = self._property_node(name)
        if node is None:
            raise FootprintError(f"{self.name} has no property {name!r}")
        return node

    def property(self, name: str) -> str:
        return str(self._property(name)[2])

    def property_at(self, name: str) -> Point:
        return _point(_first(self._property(name), "at")) or (0.0, 0.0)

    def move_property(self, name: str, at: Point) -> None:
        """Move a text field (``Reference``, ``Value``), keeping its angle."""
        node = _first(self._property(name), "at")
        if node is None:
            raise FootprintError(f"{self.name}: property {name!r} has no position")
        node[1:3] = list(at)

    def pads(self) -> list[Pad]:
        return [_read_pad(node) for node in _items(self._tree, "pad")]

    def pad(self, number: str, *, kind: str | None = None, drill: float | None = None) -> Pad:
        """The one pad with this number (narrowed by kind and drill); refuses none or several."""
        found = [p for p in self.pads() if p.number == number and kind in (None, p.kind) and _drill_matches(p, drill)]
        if len(found) == 1:
            return found[0]
        what = f"{number!r}" + (f" ({kind})" if kind else "") + (f" with drill {drill}" if drill else "")
        count = f"{len(found)} pads" if found else "no pad"
        raise FootprintError(f"{self.name} has {count} {what}")

    def _insert_after_last(self, kinds: frozenset[str], node: list[Any]) -> None:
        same = [n for n in self._tree if _head(n) in kinds]
        where = self._tree.index(same[-1]) + 1 if same else len(self._tree)
        self._tree.insert(where, node)

    def add_pad(self, spec: PadSpec) -> None:
        """Add a pad after the last pad already in the footprint."""
        self._insert_after_last(frozenset({"pad"}), _pad_node(spec))

    def replace_pad(self, old: Pad, spec: PadSpec) -> None:
        index = next((i for i, node in enumerate(self._tree) if node is old.node), None)
        if index is None:
            raise FootprintError(f"{self.name}: pad {old.number!r} at {old.at} is not part of this footprint")
        self._tree[index] = _pad_node(spec)

    def graphics(self) -> list[Graphic]:
        return [_read_graphic(cast("list[Any]", n)) for n in self._tree if _head(n) in _SHAPES]

    def remove_graphics(self, layers: Iterable[str]) -> int:
        """Remove the drawn shapes on these layers; returns how many went."""
        wanted = set(layers)
        keep = [n for n in self._tree if not (_head(n) in _SHAPES and _read_graphic(n).layer in wanted)]
        removed = len(self._tree) - len(keep)
        self._tree[:] = keep
        return removed

    def add_rect(self, box: Box, *, layer: str, width: float) -> None:
        """Add an unfilled rectangle after the last drawn shape."""
        node: list[Any] = [
            Symbol("fp_rect"),
            [Symbol("start"), box.x0, box.y0],
            [Symbol("end"), box.x1, box.y1],
            [Symbol("stroke"), [Symbol("width"), width], [Symbol("type"), Symbol("solid")]],
            [Symbol("fill"), Symbol("no")],
            [Symbol("layer"), layer],
            [Symbol("uuid"), ""],
        ]
        self._insert_after_last(_SHAPES, node)

    def merge(self, other: Footprint, *, offset: Point) -> None:
        """Add ``other``'s pads and drawn shapes, moved by ``offset``; its properties are not copied.

        Two alternative parts on one footprint (a small or a large potentiometer) share pad
        numbers, so either part's pins connect to the same nets.
        """
        for node in other._tree:
            head = _head(node)
            if head != "pad" and head not in _SHAPES:
                continue
            moved = copy.deepcopy(cast("list[Any]", node))
            _translate(moved, offset)
            self._insert_after_last(frozenset({"pad"}) if head == "pad" else _SHAPES, moved)

    def text(self) -> str:
        """The footprint in KiCad's format, with every UUID derived from the name and its position.

        KiCad gives each drawn item a random UUID on every save, so a regenerated footprint would
        differ from the last one in every UUID line; deriving them makes the output reproducible.
        """
        tree = copy.deepcopy(self._tree)
        for index, node in enumerate(_walk(tree, "uuid")):
            node[1] = str(uuid.uuid5(_UUID_NAMESPACE, f"{self.name}/{index}"))
        return dumps(tree) + "\n"
