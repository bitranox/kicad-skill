"""The routed copper of each net (tracks, arcs, vias), read from a ``.kicad_pcb``, and which nets changed.

A router run is judged by what it changed: :func:`changed_nets` compares two readings of the same
board net by net. Copper is compared by geometry (layer, end points, width; via position, size,
drill and layers), never by UUID, which KiCad and routers draw afresh; a segment drawn the other
way round is the same segment. Zone fills are not tracks and are not compared.

Example:
    >>> before = '(kicad_pcb (segment (start 0 0) (end 5 0) (width 0.25) (layer "F.Cu") (net "A")))'
    >>> after = before.replace("0.25", "0.5")
    >>> changed_nets(net_copper(before), net_copper(after)), net_copper(after)["A"].widths
    (('A',), (0.5,))
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from kicad_skill.domain.board import BoardFileError
from kicad_skill.domain.sexpr import Span, parse, spans, unescape_string
from kicad_skill.domain.text_splice import TextEdit, splice

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    from kicad_skill.domain.sexpr import Node

__all__ = [
    "NetCopper",
    "StrippedCopper",
    "board_span",
    "changed_nets",
    "item_net",
    "item_uuid",
    "net_copper",
    "net_numbers",
    "without_copper",
]

_Point = tuple[float, float]

#: Items in a KiCad 9 net table entry, ``(net <n> "<name>")``.
_NUMBERED_NET = 3
#: Below this, three arc points are taken as a straight line (mm squared, far below KiCad's 1 nm grid).
_COLLINEAR = 1e-12


@dataclass(frozen=True)
class NetCopper:
    """One net's routed copper.

    Attributes:
        tracks: segments and arcs.
        vias: vias.
        widths: the distinct track widths in mm, ascending.
        length_mm: the summed track length (arcs along the arc).
        shapes: every track and via as a comparable key, counted; equal for equal copper.
    """

    tracks: int = 0
    vias: int = 0
    widths: tuple[float, ...] = ()
    length_mm: float = 0.0
    shapes: Counter[tuple[object, ...]] = field(default_factory=Counter[tuple[object, ...]], compare=False)


def _fields(item: list[Node]) -> dict[str, list[Node]]:
    found: dict[str, list[Node]] = {}
    for child in item[1:]:
        if isinstance(child, list) and child and isinstance(child[0], str):
            found.setdefault(child[0], child)
    return found


def _mm(text: str) -> float:
    try:
        found = float(text)
    except ValueError:
        found = math.nan
    if not math.isfinite(found):
        raise BoardFileError(f"the board holds {text!r} where a number belongs")
    return round(found, 6)


def _point(node: list[Node] | None) -> _Point:
    match node:
        case [_, str(x), str(y), *_]:
            return (_mm(x), _mm(y))
        case _:
            return (0.0, 0.0)


def _value(node: list[Node] | None) -> float:
    match node:
        case [_, str(value), *_]:
            return _mm(value)
        case _:
            return 0.0


def _net_name(node: list[Node] | None, numbered: Mapping[str, str]) -> str:
    match node:
        case [_, str(value)]:  # KiCad 10: (net "GND"); KiCad 9 and older: (net 3), a number in the net table
            return numbered.get(value, value)
        case [_, str(), str(name), *_]:  # KiCad 9 and older, named too: (net 3 "GND")
            return name
        case _:
            return ""


def _net_table(items: list[Node]) -> dict[str, str]:
    """KiCad 9 and older number their nets in ``(net <n> "<name>")`` entries at the top of the board."""
    table: dict[str, str] = {}
    for item in items:
        match item:
            case ["net", str(number), str(name)]:
                table[number] = name
            case _:
                pass
    return table


def _arc_length(start: _Point, mid: _Point, end: _Point) -> float:
    """The length along the circle through three points; a straight line when they are collinear."""
    (ax, ay), (bx, by), (cx, cy) = start, mid, end
    d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(d) < _COLLINEAR:
        return math.dist(start, end)
    ux = ((ax**2 + ay**2) * (by - cy) + (bx**2 + by**2) * (cy - ay) + (cx**2 + cy**2) * (ay - by)) / d
    uy = ((ax**2 + ay**2) * (cx - bx) + (bx**2 + by**2) * (ax - cx) + (cx**2 + cy**2) * (bx - ax)) / d
    radius = math.dist((ux, uy), start)
    chord_angle = 2 * math.asin(min(1.0, math.dist(start, mid) / (2 * radius)))
    other = 2 * math.asin(min(1.0, math.dist(mid, end) / (2 * radius)))
    return radius * (chord_angle + other)


@dataclass
class _Tally:
    tracks: int = 0
    vias: int = 0
    widths: set[float] = field(default_factory=set[float])
    length: float = 0.0
    shapes: Counter[tuple[object, ...]] = field(default_factory=Counter[tuple[object, ...]])

    def done(self) -> NetCopper:
        return NetCopper(self.tracks, self.vias, tuple(sorted(self.widths)), self.length, self.shapes)


def _add_track(tally: _Tally, kind: str, fields: dict[str, list[Node]]) -> None:
    start, end, width = _point(fields.get("start")), _point(fields.get("end")), _value(fields.get("width"))
    layer = str(fields["layer"][1]) if "layer" in fields and len(fields["layer"]) > 1 else ""
    ends = tuple(sorted((start, end)))
    if kind == "arc":
        mid = _point(fields.get("mid"))
        tally.length += _arc_length(start, mid, end)
        tally.shapes[(kind, layer, ends, mid, width)] += 1
    else:
        tally.length += math.dist(start, end)
        tally.shapes[(kind, layer, ends, width)] += 1
    tally.tracks += 1
    tally.widths.add(width)


def _add_via(tally: _Tally, fields: dict[str, list[Node]]) -> None:
    layers = tuple(str(layer) for layer in fields.get("layers", ["layers"])[1:])
    key = ("via", _point(fields.get("at")), _value(fields.get("size")), _value(fields.get("drill")), layers)
    tally.shapes[key] += 1
    tally.vias += 1


def _board_items(text: str) -> list[Node]:
    result = parse(text)
    tree = result.tree
    if result.problems:
        raise BoardFileError(f"the board file does not parse whole: {'; '.join(result.problems)}")
    if not (isinstance(tree, list) and tree and tree[0] == "kicad_pcb"):
        raise BoardFileError("not a KiCad board: the file does not start with (kicad_pcb")
    return tree


def net_copper(text: str) -> dict[str, NetCopper]:
    """Each net's tracks, arcs and vias on the board ``text``; copper on no net is listed under ``""``.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    items = _board_items(text)
    numbered = _net_table(items)
    tallies: dict[str, _Tally] = {}
    for item in items:
        if not (isinstance(item, list) and item and item[0] in ("segment", "arc", "via")):
            continue
        fields = _fields(item)
        tally = tallies.setdefault(_net_name(fields.get("net"), numbered), _Tally())
        if item[0] == "via":
            _add_via(tally, fields)
        else:
            _add_track(tally, str(item[0]), fields)
    return {net: tally.done() for net, tally in tallies.items()}


def changed_nets(before: Mapping[str, NetCopper], after: Mapping[str, NetCopper]) -> tuple[str, ...]:
    """The nets whose copper differs between ``before`` and ``after``, sorted; a net that appears or
    disappears is a change."""
    empty = Counter[tuple[object, ...]]()
    names = set(before) | set(after)
    return tuple(
        sorted(
            n
            for n in names
            if (before[n].shapes if n in before else empty) != (after[n].shapes if n in after else empty)
        )
    )


@dataclass(frozen=True)
class StrippedCopper:
    """A board with some of its routed copper taken out.

    Attributes:
        text: the board without it.
        tracks: tracks and arcs taken out.
        vias: vias taken out.
    """

    text: str
    tracks: int
    vias: int


def item_net(item: Span, numbered: Mapping[str, str]) -> str:
    """The net of a board item (track, via, zone, pad) as written in its ``(net ...)``; ``""`` for none.

    ``numbered`` is the board's :func:`net_numbers`, for KiCad 9 and older, which name a net by number.
    """
    net = next((child for child in item.items if child.is_list and child.head == "net"), None)
    match net.items if net is not None else ():
        case (_, value):  # KiCad 10: (net "GND"); KiCad 9 and older: (net 3), a number in the net table
            return value.text if value.quoted else numbered.get(value.text, value.text)
        case (_, _, name, *_):  # KiCad 9 and older, named too: (net 3 "GND")
            return name.text
        case _:
            return ""


def board_span(text: str) -> Span:
    """The ``(kicad_pcb ...)`` list of the board ``text``, its items as spans.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    _board_items(text)
    root = spans(text)
    return root if root.head == "kicad_pcb" else root.items[0]


def net_numbers(board: Span) -> dict[str, str]:
    """KiCad 9 and older number their nets in ``(net <n> "<name>")`` entries at the top of the board."""
    return {
        item.items[1].text: item.items[2].text
        for item in board.items
        if item.is_list and item.head == "net" and len(item.items) == _NUMBERED_NET
    }


def item_uuid(item: Span) -> str:
    """The UUID of a board item, ``""`` when it has none."""
    found = next((child for child in item.items if child.is_list and child.head == "uuid"), None)
    return found.items[1].text if found is not None and len(found.items) > 1 else ""


def _pad_net_cuts(board: Span, pads: Collection[str]) -> list[TextEdit]:
    """The ``(net ...)`` of each pad whose UUID is in ``pads``, cut away."""
    cuts: list[TextEdit] = []
    for footprint in (item for item in board.items if item.is_list and item.head == "footprint"):
        for pad in (c for c in footprint.items if c.is_list and c.head == "pad" and item_uuid(c) in pads):
            cuts.extend(TextEdit(c.start, c.end) for c in pad.items if c.is_list and c.head == "net")
    return cuts


def without_copper(
    text: str, *, nets: Collection[str], vias: Collection[str] = (), pads: Collection[str] = ()
) -> StrippedCopper:
    """The board ``text`` without the tracks and arcs of ``nets``, the vias whose UUID is in ``vias``, and the net
    of each pad whose UUID is in ``pads``; ``nets`` are named as KiCad shows them (``A/B``, not ``A{slash}B``).

    Everything else stays byte for byte: pads, zones and their fill, the other nets' copper and the
    named nets' vias, unless named by UUID. Removing a net's tracks while its vias stay shows which of
    its copper the pours, pads and vias alone hold together; a pad taken off its net drops out of that
    question (a pad reached by a track on purpose).

    Raises:
        BoardFileError: the text is not a whole board.

    Example:
        >>> board = '(kicad_pcb (segment (start 0 0) (end 5 0) (width 0.25) (layer "F.Cu") (net "A")))'
        >>> without_copper(board, nets={"A"})
        StrippedCopper(text='(kicad_pcb )', tracks=1, vias=0)
    """
    board = board_span(text)
    numbered = net_numbers(board)
    cuts: list[TextEdit] = []
    tracks = taken_vias = 0
    for item in board.items:
        if item.is_list and item.head in ("segment", "arc") and unescape_string(item_net(item, numbered)) in nets:
            cuts.append(TextEdit(item.start, item.end))
            tracks += 1
        elif item.is_list and item.head == "via" and item_uuid(item) in vias:
            cuts.append(TextEdit(item.start, item.end))
            taken_vias += 1
    cuts.extend(_pad_net_cuts(board, pads))
    return StrippedCopper(splice(text, cuts), tracks, taken_vias)
