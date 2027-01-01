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

:func:`unfilled_holes` reads the other way: which holes of the pours' outlines no zone fills, such as one left behind
when the zone it was cut for was deleted.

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
from itertools import pairwise, product
from math import ceil, floor, hypot
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.frame import finite_numbers
from kicad_skill.domain.pcb.polygon import Box, Point, Polygon, point_segment_distance
from kicad_skill.domain.sexpr import quoted, spans, unescape_string
from kicad_skill.domain.text_splice import TextEdit, splice

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry, ZoneView
    from kicad_skill.domain.sexpr import Span

__all__ = [
    "COPPER_LAYERS",
    "NAME_PREFIX",
    "TRACED_POUR_PRIORITY",
    "Connection",
    "PourRules",
    "ZoneError",
    "ZoneHole",
    "ZoneShape",
    "cut_items",
    "filled_areas",
    "grow",
    "insert_items",
    "item_cut",
    "joined_fill_areas",
    "keepout_item",
    "named_areas",
    "net_fills",
    "pieces_abut",
    "pour_shapes",
    "remove_named",
    "unfilled_holes",
    "with_islands_kept",
    "without_fills",
    "without_zones",
    "zone_item",
    "zone_layers",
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
        f"(net {quoted(net)}) (net_name {quoted(net)}) (layer {quoted(layer)}) (name {quoted(NAME_PREFIX + name)})"
        f" (hatch edge 0.5) (priority {priority}) (connect_pads {pads}(clearance {_mm(chosen.clearance)}))"
        f" (min_thickness {_mm(chosen.min_thickness)}) (filled_areas_thickness no)"
        f" (fill yes (thermal_gap {_mm(chosen.thermal_gap)}) (thermal_bridge_width {_mm(chosen.spoke_width)})"
        " (island_removal_mode 0))"
        f" {' '.join(_pts(p) for p in (shape.outline, *shape.holes))}"
    )
    return f"\t(zone {body} (uuid {quoted(_uuid(body))}))\n"


def keepout_item(
    outline: Polygon, layers: Sequence[str], *, name: str, tracks: bool = False, vias: bool = False
) -> str:
    """A keep-out rule area over ``outline`` on ``layers``: no tracks or vias unless allowed; pours and pads may."""
    allowed = {True: "allowed", False: "not_allowed"}
    body = (
        f"(layers {' '.join(quoted(layer) for layer in layers)}) (name {quoted(NAME_PREFIX + name)})"
        " (hatch edge 0.5) (connect_pads (clearance 0)) (min_thickness 0.25)"
        f" (keepout (tracks {allowed[tracks]}) (vias {allowed[vias]}) (pads allowed) (copperpour allowed)"
        " (footprints allowed))"
        " (fill (thermal_gap 0.5) (thermal_bridge_width 0.5))"
        f" {_pts(outline)}"
    )
    return f"\t(zone {body} (uuid {quoted(_uuid(body))}))\n"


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


def named_areas(text: str, prefix: str) -> dict[str, tuple[str, Polygon]]:
    """The net and the outline of each board-level zone named ``kicad_skill:<prefix><rest>``, by ``<rest>``; one each.

    Example:
        >>> zone = '(zone (net "GND") (name "kicad_skill:cooling U1") (polygon (pts (xy 0 0) (xy 2 0) (xy 2 1))))'
        >>> areas = named_areas(f"(kicad_pcb {zone})", "cooling ")
        >>> {name: (net, len(outline.points)) for name, (net, outline) in areas.items()}
        {'U1': ('GND', 3)}
    """
    start = NAME_PREFIX + prefix
    zones = (i for i in spans(text).items if i.is_list and i.head == "zone" and _name(i).startswith(start))
    outlines = ((z, i) for z in zones for i in z.items if i.is_list and i.head == "polygon")
    return {_name(z)[len(start) :]: (_zone_net(z), piece) for z, i in outlines for piece in _filled_pieces(i)}


def zone_layers(text: str, name: str) -> tuple[str, ...]:
    """The outer copper layers of the board-level zones named exactly ``kicad_skill:<name>``; none without one.

    Example:
        >>> zone_layers('(kicad_pcb (zone (layers "F&B.Cu") (name "kicad_skill:a")))', "a")
        ('F.Cu', 'B.Cu')
    """
    zones = (z for z in spans(text).items if z.is_list and z.head == "zone" and _name(z) == NAME_PREFIX + name)
    lists = (i for z in zones for i in z.items if i.is_list and i.head in ("layer", "layers"))
    named = {layer.text.strip('"') for found in lists for layer in found.items[1:]}
    if named & {"*.Cu", "F&B.Cu"}:
        return COPPER_LAYERS
    return tuple(layer for layer in COPPER_LAYERS if layer in named)


def without_zones(text: str, names: Collection[str]) -> str:
    """The board text without the board-level zones named exactly ``kicad_skill:<name>``."""
    wanted = {NAME_PREFIX + name for name in names}
    return cut_items(text, [item for item in spans(text).items if item.head == "zone" and _name(item) in wanted])


def without_fills(text: str) -> str:
    """The board text with every zone unfilled, for a board KiCad fills anew.

    When KiCad loads a board it gives a via or track that lies on filled copper and reaches no pad the net of that
    copper. A fill made before the via was there would take it, so it has to go first.

    Example:
        >>> without_fills('(kicad_pcb (zone (net "GND") (filled_polygon (layer "F.Cu"))) (via))')
        '(kicad_pcb (zone (net "GND")) (via))'
    """
    zones = (item for item in spans(text).items if item.is_list and item.head == "zone")
    return cut_items(text, [i for zone in zones for i in zone.items if i.is_list and i.head == "filled_polygon"])


def cut_items(text: str, items: Iterable[Span]) -> str:
    r"""``text`` without ``items`` (spans of it), each with the blanks before it and its line end.

    The text is cut into slices once and joined once, so the cost grows in step with the text however many items go;
    the cuts of two items that touch (or one item named twice) are joined into one.

    Example:
        >>> board = '(kicad_pcb\n\t(gr_line (layer "User.1"))\n\t(via)\n)\n'
        >>> cut_items(board, [i for i in spans(board).items if i.head == "gr_line"])
        '(kicad_pcb\n\t(via)\n)\n'
    """
    return splice(text, (item_cut(text, item) for item in items))


def item_cut(text: str, item: Span) -> TextEdit:
    r"""The edit that takes ``item`` (a span of ``text``) away with the blanks before it and its line end.

    Example:
        >>> board = '(kicad_pcb\n\t(via)\n)\n'
        >>> item_cut(board, spans(board).items[1])
        TextEdit(start=11, end=18, put='')
    """
    end = item.end
    while end < len(text) and text[end] in " \t":
        end += 1
    if end < len(text) and text[end] == "\n":
        end += 1
    start = item.start
    while start > 0 and text[start - 1] in " \t":
        start -= 1
    return TextEdit(start, end)


def _filled_pieces(fill: Span) -> list[Polygon]:
    pts = next((i for i in fill.items if i.is_list and i.head == "pts"), None)
    if pts is None:
        return []
    places = (finite_numbers("xy", (one.text for one in xy.items[1:3])) for xy in pts.items if xy.head == "xy")
    corners = [Point(x, y) for x, y in places]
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
    """A zone's net as KiCad shows it: KiCad 9 writes a number and ``net_name``, KiCad 10 the name alone."""
    return unescape_string(_child_text(item, "net_name") or _child_text(item, "net"))


def net_fills(text: str, net: str) -> list[tuple[int, str, Polygon]]:
    """Each fill piece of ``net``'s board-level zones: its zone's index among the zones, its layer, the piece.

    ``net`` is the name KiCad shows (``PWR/GND``), which the file may write ``PWR{slash}GND``.
    """
    out: list[tuple[int, str, Polygon]] = []
    zones = (item for item in spans(text).items if item.head == "zone")
    for index, item in enumerate(zones):
        if _zone_net(item) != net:
            continue
        for fill in (i for i in item.items if i.is_list and i.head == "filled_polygon"):
            layer = _child_text(fill, "layer")
            out.extend((index, layer, piece) for piece in _filled_pieces(fill))
    return out


def with_islands_kept(text: str, nets: Collection[str]) -> str:
    """The board ``text`` whose board-level pours of ``nets`` keep every piece of fill, joined to their net or not.

    KiCad takes such pieces away by default, so a filled board does not show where a via would bring one back.
    """
    zones = (item for item in spans(text).items if item.head == "zone" and _zone_net(item) in nets)
    fills = (item for zone in zones for item in zone.items if item.is_list and item.head == "fill")
    edits: list[TextEdit] = []
    for fill in fills:
        told = next((item for item in fill.items if item.is_list and item.head == "island_removal_mode"), None)
        edits.append(
            TextEdit(fill.end - 1, fill.end - 1, " (island_removal_mode 1)")
            if told is None
            else TextEdit(told.start, told.end, "(island_removal_mode 1)")
        )
    return splice(text, edits)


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


# --- holes nothing fills

#: A hole smaller than this is not told, mm2.
_LEAST_HOLE = 1.0
#: A hole is measured in rows no higher than this, mm: exact on upright and level edges, within hundredths of a mm2 on
#: slanted ones. A hole higher than ``_MOST_ROWS`` of them gets higher rows, so an absurd outline still ends.
_ROW = 0.1
_MOST_ROWS = 2000
#: What is narrower than this is a rounding step between two outlines, mm.
_SLIVER = 0.01

_Spans = list[tuple[float, float]]


@dataclass(frozen=True)
class ZoneHole:
    """A hole in the outline of a pour that nothing fills.

    Attributes:
        net: the net of the pour; ``""`` for one without a net.
        layer: the copper layer.
        box: around the part nothing fills. Two pieces left of one hole are one entry with one box.
        area: of that part, mm2.
    """

    net: str
    layer: str
    box: Box
    area: float


@dataclass(frozen=True)
class _Cover:
    """What fills or explains a hole: the outline of a pour or keep-out, grown by the split gap, and its own holes."""

    outline: Polygon
    holes: tuple[Polygon, ...]

    @classmethod
    def of(cls, zone: ZoneView) -> _Cover:
        return cls(grow(zone.polygons[0], PourRules().split_gap), zone.polygons[1:])


def _spans_at(polygon: Polygon, y: float) -> _Spans:
    """Where the level line at ``y`` runs inside the polygon, left to right."""
    met = sorted(a.x + (y - a.y) * (b.x - a.x) / (b.y - a.y) for a, b in polygon.edges() if (a.y > y) != (b.y > y))
    return list(zip(met[::2], met[1::2], strict=True))


def _shared(first: _Spans, second: _Spans) -> _Spans:
    pairs = ((max(a, c), min(b, d)) for a, b in first for c, d in second)
    return [(a, b) for a, b in pairs if a < b]


def _without(spans_left: _Spans, taken: _Spans) -> _Spans:
    for c, d in taken:
        halves = (half for a, b in spans_left for half in ((a, min(b, c)), (max(a, d), b)))
        spans_left = [(a, b) for a, b in halves if a < b]
    return spans_left


def _rows(box: Box, polygons: Iterable[Polygon]) -> Iterator[tuple[float, float]]:
    """The height of ``box`` cut at every corner of ``polygons`` and into rows no higher than :data:`_ROW`."""
    corners = sorted({p.y for polygon in polygons for p in polygon.points if box.y0 < p.y < box.y1})
    borders = [box.y0]
    for y in (*corners, box.y1):
        if y - borders[-1] > _SLIVER:
            borders.append(y)
    borders[-1] = box.y1
    height = max(_ROW, box.height / _MOST_ROWS)
    for top, bottom in pairwise(borders):
        count = ceil((bottom - top) / height)
        step = (bottom - top) / count
        yield from ((top + index * step, top + (index + 1) * step) for index in range(count))


def _left_open(
    hole: Polygon, outline: Polygon, earlier: Sequence[Polygon], covers: Sequence[_Cover]
) -> tuple[Box, float] | None:
    """The part of ``hole`` inside ``outline`` that no ``earlier`` hole holds and no cover takes: its box and area."""
    near = [cover for cover in covers if cover.outline.box.overlaps(hole.box)]
    drawn = (hole, outline, *earlier, *(p for cover in near for p in (cover.outline, *cover.holes)))
    corners: list[Point] = []
    area = 0.0
    for top, bottom in _rows(hole.box, drawn):
        y = (top + bottom) / 2
        left = _shared(_spans_at(hole, y), _spans_at(outline, y))
        for one in earlier:
            left = _without(left, _spans_at(one, y))
        for cover in near:
            taken = _spans_at(cover.outline, y)
            for one in cover.holes:
                taken = _without(taken, _spans_at(one, y))
            left = _without(left, taken)
        for a, b in left:
            if b - a > _SLIVER:
                area += (b - a) * (bottom - top)
                corners += (Point(a, top), Point(b, bottom))
    # a sum of many rows is a rounding step off: 1 mm2 has to come out as 1
    return (Box.around(corners), round(area, 6)) if corners else None


def _copper_of(zone: ZoneView, stack: Sequence[str]) -> tuple[str, ...]:
    """Those of the copper layers ``stack`` the zone is on, the names that stand for several of them read."""
    named = {*zone.layers, *(COPPER_LAYERS if "F&B.Cu" in zone.layers else ())}
    return tuple(layer for layer in stack if "*.Cu" in named or layer in named)


def unfilled_holes(board: BoardGeometry) -> tuple[ZoneHole, ...]:
    """The holes in the outlines of the board's pours that nothing fills, by net, layer and place.

    A hole is an inner polygon of a pour's outline, on each copper layer of the pour, as far as it lies inside the
    outline. No fill comes there but from another pour, of whatever net. Left out is what such a pour on the layer
    covers and what a keep-out for pours forbids, the footprints' zones included, each with the 0.5 mm beside it that
    :func:`pour_shapes` leaves open between two pours. Under 1 mm2 a hole is not told. A hole drawn twice in one
    outline is told once. An inner layer no zone names is not known here, so a zone on ``*.Cu`` is not told for it.

    Example:
        >>> from kicad_skill.domain.pcb.geometry import read_board
        >>> hole = Box(2, 2, 5, 6).polygon()
        >>> pour = zone_item("GND", "F.Cu", ZoneShape(Box(0, 0, 9, 9).polygon(), (hole,)), name="pour GND")
        >>> [(one.net, one.layer, one.box, one.area) for one in unfilled_holes(read_board(f"(kicad_pcb {pour})"))]
        [('GND', 'F.Cu', Box(x0=2.0, y0=2.0, x1=5.0, y1=6.0), 12.0)]
        >>> filled = zone_item("VCC", "F.Cu", ZoneShape(hole), name="pour VCC")
        >>> unfilled_holes(read_board(f"(kicad_pcb {pour} {filled})"))
        ()
    """
    zones = [z for z in (*board.zones, *(z for fp in board.footprints for z in fp.zones)) if z.polygons]
    named = {layer for zone in zones for layer in zone.layers if layer.endswith(".Cu")}
    stack = (*COPPER_LAYERS, *sorted(named - {*COPPER_LAYERS, "*.Cu", "F&B.Cu"}))
    # a pour is among its own covers: it leaves its own holes open, so it fills none of them
    covers = [(_Cover.of(z), _copper_of(z, stack)) for z in zones if z.is_pour or "copperpour" in z.keepout]
    found: list[ZoneHole] = []
    for pour in (zone for zone in zones if zone.is_pour):
        outline, *holes = pour.polygons
        for layer, (index, hole) in product(_copper_of(pour, stack), enumerate(holes)):
            others = [cover for cover, layers in covers if layer in layers]
            left = _left_open(hole, outline, holes[:index], others)
            if left is not None and left[1] >= _LEAST_HOLE:
                found.append(ZoneHole(pour.net, layer, *left))
    return tuple(sorted(found, key=lambda h: (h.net, h.layer, h.box.x0, h.box.y0, h.box.x1, h.box.y1, h.area)))
