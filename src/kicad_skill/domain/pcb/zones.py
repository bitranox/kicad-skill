"""Copper pours and keep-out areas written into a board's text: the file-level zone writer (plan 5d).

A **pour** is one net's copper over an outline, written as one zone per copper layer. Its outline
is either given, or the rest of the board: the board outline with every given pour's outline, grown
by ``split_gap`` (mitred corners), cut out as a hole, so two grounds meet only where a part (a net
tie) joins them. KiCad reads every ``(polygon ...)`` of a zone after the first as a hole of the first;
a hole is clipped to the board outline first when the outline is convex, so it never reaches past it.
Pads join a pour through thermal-relief spokes, or solidly (no spokes: a heat path into the copper).

A **fence** is a keep-out rule area: no tracks (and, unless allowed, no vias) of any net over its
outline, pours and pads still allowed. A routing pass that must stay out of another pour's area runs
with that area fenced, and the fence is taken away afterwards.

Every item this module writes carries a ``(name "kicad_skill:<kind> <what>")``, so a later pass finds
and removes exactly the items it wrote (:func:`remove_named`), and a UUID derived from its content, so
the same board and request write the same text. Nothing is filled here: KiCad's own filler does that
(``kicad-cli pcb drc --refill-zones --save-board``), which :func:`filled_areas` then reads back.

Example:
    >>> from kicad_skill.domain.pcb.polygon import Box
    >>> square = Box(0, 0, 10, 10).polygon()
    >>> text = zone_item("GND", "F.Cu", ZoneShape(square), name="pour GND")
    >>> text.startswith('\\t(zone (net "GND") (net_name "GND") (layer "F.Cu")')
    True
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from enum import Enum
from itertools import product
from math import floor, hypot
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.polygon import Point, Polygon, point_segment_distance
from kicad_skill.domain.sexpr import spans

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping, Sequence

    from kicad_skill.domain.sexpr import Span

__all__ = [
    "COPPER_LAYERS",
    "NAME_PREFIX",
    "TRACED_POUR_PRIORITY",
    "Connection",
    "PourRules",
    "ZoneError",
    "ZoneShape",
    "cut_items",
    "filled_areas",
    "grow",
    "insert_items",
    "joined_fill_areas",
    "keepout_item",
    "net_fills",
    "pieces_abut",
    "pour_shapes",
    "remove_named",
    "zone_item",
]

#: The two outer copper layers a two-layer board pours on.
COPPER_LAYERS = ("F.Cu", "B.Cu")

#: Every item this module writes is named with this prefix.
NAME_PREFIX = "kicad_skill:"

#: A traced ground pour lies above the pour of the other ground (priority 0): where two zones of equal priority meet,
#: KiCad decides which one gets the copper by their ids, so the fill moved with every new set of zone ids.
TRACED_POUR_PRIORITY = 1

_UUIDS = uuid.UUID("6f1c2a52-9d1e-4f5c-8b0e-5d2d7c1a0b5e")
_EPSILON = 1e-9
_MIN_CORNERS = 3


class ZoneError(ValueError):
    """A pour request the writer cannot carry out (two pours left to cover the rest of the board)."""


class Connection(str, Enum):
    """How a pour joins the pads of its net."""

    THERMAL = "thermal"
    SOLID = "solid"


@dataclass(frozen=True)
class PourRules:
    """A pour's settings, mm: its clearance to other copper, its narrowest fill, the relief spokes, the split gap."""

    clearance: float = 0.3
    min_thickness: float = 0.25
    thermal_gap: float = 0.4
    spoke_width: float = 0.5
    split_gap: float = 0.5


@dataclass(frozen=True)
class ZoneShape:
    """A zone's outline and the holes cut out of it."""

    outline: Polygon
    holes: tuple[Polygon, ...] = ()


def _signed_area(polygon: Polygon) -> float:
    return sum(a.x * b.y - b.x * a.y for a, b in polygon.edges()) / 2


def _line_cross(p: Point, d: Point, q: Point, e: Point) -> Point:
    """Where line p + t*d meets line q + s*e; ``p`` itself when they are parallel."""
    det = d.x * e.y - d.y * e.x
    if abs(det) < _EPSILON:
        return p
    t = ((q.x - p.x) * e.y - (q.y - p.y) * e.x) / det
    return Point(p.x + t * d.x, p.y + t * d.y)


def grow(polygon: Polygon, by: float) -> Polygon:
    """The polygon grown outwards by ``by`` mm, every edge moved out and the corners mitred.

    Meant for the simple outlines a pour is given (rectangles, L and U shapes): an edge shorter than
    the growth on a sharp inner corner can fold over.

    Example:
        >>> from kicad_skill.domain.pcb.polygon import Box
        >>> grow(Box(0, 0, 2, 2).polygon(), 0.5).box
        Box(x0=-0.5, y0=-0.5, x1=2.5, y1=2.5)
    """
    points = list(polygon.points)
    if _signed_area(polygon) < 0:
        points.reverse()
    count = len(points)
    shifted: list[tuple[Point, Point]] = []
    for index in range(count):
        a, b = points[index], points[(index + 1) % count]
        length = hypot(b.x - a.x, b.y - a.y) or 1.0
        normal = Point((b.y - a.y) / length, -(b.x - a.x) / length)  # outward for a counter-clockwise polygon
        shifted.append((Point(a.x + normal.x * by, a.y + normal.y * by), Point(b.x - a.x, b.y - a.y)))
    corners = [_line_cross(*shifted[index - 1], *shifted[index]) for index in range(count)]
    return Polygon(tuple(corners))


def _edge_cross(p: Point, q: Point, a: Point, b: Point) -> Point:
    """Where segment p-q meets the line through a and b."""
    return _line_cross(p, Point(q.x - p.x, q.y - p.y), a, Point(b.x - a.x, b.y - a.y))


def _convex(polygon: Polygon) -> bool:
    signs: set[bool] = set()
    count = len(polygon.points)
    for index in range(count):
        a, b, c = polygon.points[index], polygon.points[(index + 1) % count], polygon.points[(index + 2) % count]
        cross = (b.x - a.x) * (c.y - b.y) - (b.y - a.y) * (c.x - b.x)
        if abs(cross) > _EPSILON:
            signs.add(cross > 0)
    return len(signs) <= 1


def _clip(subject: Polygon, window: Polygon) -> Polygon | None:
    """``subject`` clipped to the convex ``window`` (Sutherland-Hodgman); ``None`` when nothing is left."""
    points = list(window.points)
    if _signed_area(window) < 0:
        points.reverse()
    out: list[Point] = list(subject.points)
    for index in range(len(points)):
        a, b = points[index], points[(index + 1) % len(points)]

        def inside(p: Point, a: Point = a, b: Point = b) -> bool:
            return (b.x - a.x) * (p.y - a.y) - (b.y - a.y) * (p.x - a.x) >= -_EPSILON

        given: list[Point] = out
        out = []
        for k, current in enumerate(given):
            previous = given[k - 1]
            if inside(current):
                if not inside(previous):
                    out.append(_edge_cross(previous, current, a, b))
                out.append(current)
            elif inside(previous):
                out.append(_edge_cross(previous, current, a, b))
        if not out:
            return None
    return Polygon(tuple(out)) if len(out) >= _MIN_CORNERS else None


def pour_shapes(pours: Mapping[str, Polygon | None], board: Polygon, *, split_gap: float) -> dict[str, ZoneShape]:
    """Each pour's shape: a given outline as it is, the rest of the board for the one given none.

    Args:
        pours: each pour's net and its outline; ``None`` for the pour that covers the rest of the board.
        board: the board outline.
        split_gap: mm of bare board between a given outline and the rest pour.

    Raises:
        ZoneError: more than one pour has no outline.
    """
    rest = [net for net, outline in pours.items() if outline is None]
    if len(rest) > 1:
        raise ZoneError(
            f"only one pour may cover the rest of the board, got {', '.join(rest)}; give the others outlines"
        )
    shapes: dict[str, ZoneShape] = {}
    for net, outline in pours.items():
        if outline is not None:
            shapes[net] = ZoneShape(outline)
            continue
        holes: list[Polygon] = []
        for other in pours.values():
            if other is None:
                continue
            hole = grow(other, split_gap)
            clipped = _clip(hole, board) if _convex(board) else hole
            if clipped is not None:
                holes.append(clipped)
        shapes[net] = ZoneShape(board, tuple(holes))
    return shapes


def _uuid(text: str) -> str:
    return str(uuid.uuid5(_UUIDS, text))


def _pts(polygon: Polygon) -> str:
    return "(polygon (pts " + " ".join(f"(xy {_mm(p.x)} {_mm(p.y)})" for p in polygon.points) + "))"


def _mm(value: float) -> str:
    return f"{round(value, 6):g}"


def _quote(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def zone_item(  # noqa: PLR0913 - a zone has this many independent settings; each is keyword-only
    net: str,
    layer: str,
    shape: ZoneShape,
    *,
    name: str,
    rules: PourRules | None = None,
    connection: Connection = Connection.THERMAL,
    priority: int = 0,
) -> str:
    """One filled zone of ``net`` on ``layer`` over ``shape``, as a board item line (not yet filled)."""
    chosen = rules or PourRules()
    pads = "yes " if connection is Connection.SOLID else ""
    body = (
        f"(net {_quote(net)}) (net_name {_quote(net)}) (layer {_quote(layer)}) (name {_quote(NAME_PREFIX + name)})"
        f" (hatch edge 0.5) (priority {priority}) (connect_pads {pads}(clearance {_mm(chosen.clearance)}))"
        f" (min_thickness {_mm(chosen.min_thickness)}) (filled_areas_thickness no)"
        f" (fill yes (thermal_gap {_mm(chosen.thermal_gap)}) (thermal_bridge_width {_mm(chosen.spoke_width)})"
        " (island_removal_mode 0))"
        f" {' '.join(_pts(p) for p in (shape.outline, *shape.holes))}"
    )
    return f"\t(zone {body} (uuid {_quote(_uuid(body))}))\n"


def keepout_item(
    outline: Polygon, layers: Sequence[str], *, name: str, tracks: bool = False, vias: bool = False
) -> str:
    """A keep-out rule area over ``outline`` on ``layers``: no tracks or vias unless allowed; pours and pads may."""
    allowed = {True: "allowed", False: "not_allowed"}
    body = (
        f"(layers {' '.join(_quote(layer) for layer in layers)}) (name {_quote(NAME_PREFIX + name)})"
        " (hatch edge 0.5) (connect_pads (clearance 0)) (min_thickness 0.25)"
        f" (keepout (tracks {allowed[tracks]}) (vias {allowed[vias]}) (pads allowed) (copperpour allowed)"
        " (footprints allowed))"
        " (fill (thermal_gap 0.5) (thermal_bridge_width 0.5))"
        f" {_pts(outline)}"
    )
    return f"\t(zone {body} (uuid {_quote(_uuid(body))}))\n"


def insert_items(text: str, items: Iterable[str]) -> str:
    """The board text with ``items`` (board item lines) added before its closing parenthesis.

    Raises:
        ZoneError: the text does not end with the board's closing parenthesis.
    """
    body = text.rstrip()
    if not body.endswith(")"):
        raise ZoneError("the board text does not end with ')'")
    return body[:-1].rstrip("\n") + "\n" + "".join(items) + ")\n"


def _name(item: Span) -> str:
    named = next((i for i in item.items if i.is_list and i.head == "name"), None)
    return named.items[1].text.strip('"') if named is not None and len(named.items) > 1 else ""


def remove_named(text: str, prefixes: Collection[str]) -> str:
    """The board text without the board-level zones whose name starts with ``kicad_skill:<prefix>``."""
    wanted = tuple(NAME_PREFIX + prefix for prefix in prefixes)
    return cut_items(
        text, [item for item in spans(text).items if item.head == "zone" and _name(item).startswith(wanted)]
    )


def cut_items(text: str, items: Iterable[Span]) -> str:
    r"""``text`` without ``items`` (spans of it), each with the blanks before it and its line end.

    Example:
        >>> board = '(kicad_pcb\n\t(gr_line (layer "User.1"))\n\t(via)\n)\n'
        >>> cut_items(board, [i for i in spans(board).items if i.head == "gr_line"])
        '(kicad_pcb\n\t(via)\n)\n'
    """
    for item in sorted(items, key=lambda i: i.start, reverse=True):
        end = item.end
        while end < len(text) and text[end] in " \t":
            end += 1
        if end < len(text) and text[end] == "\n":
            end += 1
        start = item.start
        while start > 0 and text[start - 1] in " \t":
            start -= 1
        text = text[:start] + text[end:]
    return text


def _filled_pieces(fill: Span) -> list[Polygon]:
    pts = next((i for i in fill.items if i.is_list and i.head == "pts"), None)
    if pts is None:
        return []
    corners = [Point(float(xy.items[1].text), float(xy.items[2].text)) for xy in pts.items if xy.head == "xy"]
    return [Polygon(tuple(corners))] if len(corners) >= _MIN_CORNERS else []


def _filled(item: Span) -> list[Polygon]:
    fills = (i for i in item.items if i.is_list and i.head == "filled_polygon")
    return [piece for fill in fills for piece in _filled_pieces(fill)]


#: Abutting fills share their boundary up to KiCad's rounding, mm.
_TOUCH = 0.01
#: The cell of the grid that finds a corner's nearby edges, mm.
_CELL = 1.0
_AROUND = tuple(product((-1, 0, 1), repeat=2))


def _child_text(item: Span, head: str) -> str:
    child = next((i for i in item.items if i.is_list and i.head == head), None)
    return child.items[1].text.strip('"') if child is not None and len(child.items) > 1 else ""


def _zone_net(item: Span) -> str:
    """A zone's net: KiCad 9 writes a number and ``net_name``, KiCad 10 the name alone."""
    return _child_text(item, "net_name") or _child_text(item, "net")


def net_fills(text: str, net: str) -> list[tuple[int, str, Polygon]]:
    """Each fill piece of ``net``'s board-level zones: its zone's index among the zones, its layer, the piece."""
    out: list[tuple[int, str, Polygon]] = []
    zones = (item for item in spans(text).items if item.head == "zone")
    for index, item in enumerate(zones):
        if _zone_net(item) != net:
            continue
        for fill in (i for i in item.items if i.is_list and i.head == "filled_polygon"):
            layer = _child_text(fill, "layer")
            out.extend((index, layer, piece) for piece in _filled_pieces(fill))
    return out


def _cell(point: Point) -> tuple[int, int]:
    return floor(point.x / _CELL), floor(point.y / _CELL)


def _edge_grid(polygon: Polygon) -> dict[tuple[int, int], list[tuple[Point, Point]]]:
    grid: dict[tuple[int, int], list[tuple[Point, Point]]] = {}
    for a, b in polygon.edges():
        (x0, y0), (x1, y1) = _cell(Point(min(a.x, b.x), min(a.y, b.y))), _cell(Point(max(a.x, b.x), max(a.y, b.y)))
        for key in product(range(x0, x1 + 1), range(y0, y1 + 1)):
            grid.setdefault(key, []).append((a, b))
    return grid


def _corner_on_edge(corners: Polygon, edges: Polygon) -> bool:
    """A corner of ``corners`` lies on an edge of ``edges``, within :data:`_TOUCH`."""
    grid = _edge_grid(edges)
    for point in corners.points:
        x, y = _cell(point)
        near = (edge for dx, dy in _AROUND for edge in grid.get((x + dx, y + dy), ()))
        if any(point_segment_distance(point, a, b) <= _TOUCH for a, b in near):
            return True
    return False


def pieces_abut(first: Polygon, second: Polygon) -> bool:
    """The two pieces share boundary or overlap.

    Where two pieces share a stretch of boundary, each end of that stretch is a corner of one of them lying on
    the other's edge, so testing the corners of each against the other's edges finds it, through a grid of the
    edges in linear time rather than every edge pair (a pour's piece has thousands). One piece lying inside the
    other is caught by a corner test; two pieces crossing like a plus sign with no corner inside the other are
    not, which two fills of one net never do (the lower zone stops at the higher one).
    """
    a, b = first.box, second.box
    # the boxes are compared with the same tolerance as the corners: pieces a rounding step apart abut
    if a.x0 - _TOUCH > b.x1 or b.x0 - _TOUCH > a.x1 or a.y0 - _TOUCH > b.y1 or b.y0 - _TOUCH > a.y1:
        return False
    if _corner_on_edge(first, second) or _corner_on_edge(second, first):
        return True
    return first.contains(second.points[0]) or second.contains(first.points[0])


def joined_fill_areas(text: str, net: str, at: Point) -> dict[str, float]:
    """mm2 per layer of ``net``'s filled copper joined to the point ``at``, such as a heat part's tab pad centre.

    A piece of fill is joined when it holds ``at``, or abuts a joined piece of another zone of the net on its
    layer: KiCad fills a lower-priority zone up to a same-net zone above it, so the two are one piece of copper.
    The pieces of one zone's fill are islands of their own and are never compared with each other.

    Args:
        text: the board's ``.kicad_pcb`` text, its zones filled.
        net: the copper's net.
        at: where the copper must reach.

    Returns:
        The joined fill per layer; a layer with none is left out.

    Example:
        >>> def zone(name, x0, x1):
        ...     fill = f'(filled_polygon (layer "F.Cu") (pts (xy {x0} 0) (xy {x1} 0) (xy {x1} 2) (xy {x0} 2)))'
        ...     return f'(zone (net "GND") (name "{name}") {fill})'
        >>> board = "(kicad_pcb " + zone("cooling U1", 0, 2) + " " + zone("pour GND", 2, 6) + ")"
        >>> joined_fill_areas(board, "GND", Point(1, 1))
        {'F.Cu': 12.0}
    """
    pieces = net_fills(text, net)
    joined = {index for index, (_zone, _layer, piece) in enumerate(pieces) if piece.contains(at)}
    queue = sorted(joined)
    while queue:
        zone, layer, piece = pieces[queue.pop()]
        for index, (other_zone, other_layer, other) in enumerate(pieces):
            if index in joined or other_zone == zone or other_layer != layer or not pieces_abut(piece, other):
                continue
            joined.add(index)
            queue.append(index)
    areas: dict[str, float] = {}
    for index in sorted(joined):
        _zone, layer, piece = pieces[index]
        areas[layer] = areas.get(layer, 0.0) + piece.area
    return areas


def filled_areas(text: str, prefix: str) -> dict[str, float]:
    """mm2 of fill per layer of the board-level zones whose name starts with ``kicad_skill:<prefix>``."""
    areas: dict[str, float] = {}
    for item in spans(text).items:
        if item.head != "zone" or not _name(item).startswith(NAME_PREFIX + prefix):
            continue
        layer = next((i.items[1].text.strip('"') for i in item.items if i.is_list and i.head == "layer"), "")
        areas[layer] = areas.get(layer, 0.0) + sum(p.area for p in _filled(item))
    return areas
