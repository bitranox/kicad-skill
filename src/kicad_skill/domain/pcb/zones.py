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
from math import hypot
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.polygon import Point, Polygon
from kicad_skill.domain.sexpr import spans

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping, Sequence

    from kicad_skill.domain.sexpr import Span

__all__ = [
    "COPPER_LAYERS",
    "NAME_PREFIX",
    "Connection",
    "PourRules",
    "ZoneError",
    "ZoneShape",
    "filled_areas",
    "grow",
    "insert_items",
    "keepout_item",
    "pour_shapes",
    "remove_named",
    "zone_item",
]

#: The two outer copper layers a two-layer board pours on.
COPPER_LAYERS = ("F.Cu", "B.Cu")

#: Every item this module writes is named with this prefix.
NAME_PREFIX = "kicad_skill:"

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
    doomed = [item for item in spans(text).items if item.head == "zone" and _name(item).startswith(wanted)]
    for item in sorted(doomed, key=lambda i: i.start, reverse=True):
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


def _filled(item: Span) -> list[Polygon]:
    polygons: list[Polygon] = []
    for fill in (i for i in item.items if i.is_list and i.head == "filled_polygon"):
        pts = next((i for i in fill.items if i.is_list and i.head == "pts"), None)
        if pts is None:
            continue
        corners = [Point(float(xy.items[1].text), float(xy.items[2].text)) for xy in pts.items if xy.head == "xy"]
        if len(corners) >= _MIN_CORNERS:
            polygons.append(Polygon(tuple(corners)))
    return polygons


def filled_areas(text: str, prefix: str) -> dict[str, float]:
    """mm2 of fill per layer of the board-level zones whose name starts with ``kicad_skill:<prefix>``."""
    areas: dict[str, float] = {}
    for item in spans(text).items:
        if item.head != "zone" or not _name(item).startswith(NAME_PREFIX + prefix):
            continue
        layer = next((i.items[1].text.strip('"') for i in item.items if i.is_list and i.head == "layer"), "")
        areas[layer] = areas.get(layer, 0.0) + sum(p.area for p in _filled(item))
    return areas
