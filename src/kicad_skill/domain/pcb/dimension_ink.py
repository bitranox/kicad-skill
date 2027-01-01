"""The lines KiCad draws for a ``(dimension ...)`` of a board: its bars, extension lines, arrows and leader.

A dimension stores its two points and a style; KiCad works the lines out when it draws. The five types it has are
worked out here the same way (measured on kicad-cli 10.0.8's SVG export): ``aligned``, ``orthogonal``, ``leader``,
``center`` and ``radial``. The bar runs whole under its text, where KiCad leaves a gap, and a leader runs to the text's
middle, where KiCad stops at its edge: no label belongs there. The text itself is an item inside the dimension, which
:mod:`kicad_skill.domain.pcb.board_ink` reads as any other text.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.frame import child, floats, xy
from kicad_skill.domain.pcb.polygon import Point

if TYPE_CHECKING:
    from collections.abc import Callable

    from kicad_skill.domain.sexpr import Span

__all__ = ["Line", "dimension_lines", "dimension_pen"]

#: A straight line between two points.
Line = tuple[Point, Point]

_ARROW_ANGLE = 27.5  # degrees between an arrow's barb and its line
_INWARD_TAIL = 2  # an inward arrow stands outside, on a tail this many arrow lengths long
_DEFAULT_PEN, _DEFAULT_ARROW = 0.1, 1.27  # mm, where the style names none
_POINTS = 2


@dataclass(frozen=True)
class _Dimension:
    """What a dimension's lines follow from: its two points and its style, mm."""

    first: Point
    second: Point
    arrow: float
    offset: float
    rise: float
    inward: bool


def _style(item: Span, name: str, default: float) -> float:
    style = child(item, "style")
    found = floats(child(style, name)) if style is not None else []
    return found[0] if found else default


def _number(item: Span, name: str) -> float:
    found = floats(child(item, name))
    return found[0] if found else 0.0


def dimension_pen(item: Span) -> float:
    """The stroke width of a dimension's lines, mm."""
    return _style(item, "thickness", _DEFAULT_PEN)


def _toward(start: Point, end: Point) -> Point | None:
    """The direction from ``start`` to ``end``, one long; ``None`` when they are one point."""
    length = math.hypot(end.x - start.x, end.y - start.y)
    return Point((end.x - start.x) / length, (end.y - start.y) / length) if length > 0 else None


def _along(start: Point, way: Point, by: float) -> Point:
    return Point(start.x + way.x * by, start.y + way.y * by)


def _arrow(tip: Point, back: Point, length: float) -> list[Line]:
    """The two barbs of an arrow at ``tip`` whose line runs ``back`` from it."""
    lines: list[Line] = []
    for angle in (math.radians(_ARROW_ANGLE), -math.radians(_ARROW_ANGLE)):
        barb = Point(
            back.x * math.cos(angle) - back.y * math.sin(angle), back.x * math.sin(angle) + back.y * math.cos(angle)
        )
        lines.append((tip, _along(tip, barb, length)))
    return lines


def _measured(dim: _Dimension, bar: Line) -> list[Line]:
    """The bar between two extension lines, an arrow at each end."""
    lines: list[Line] = [bar]
    for point, end in zip((dim.first, dim.second), bar, strict=True):
        if (out := _toward(point, end)) is not None:
            lines.append((_along(point, out, dim.offset), _along(end, out, dim.rise)))
    for tip, other in (bar, bar[::-1]):
        inside = _toward(tip, other)
        if inside is None:
            continue
        if dim.inward:
            outside = Point(-inside.x, -inside.y)
            lines += [(tip, _along(tip, outside, _INWARD_TAIL * dim.arrow)), *_arrow(tip, outside, dim.arrow)]
        else:
            lines += _arrow(tip, inside, dim.arrow)
    return lines


def _aligned(item: Span, dim: _Dimension, _text: Point | None) -> list[Line]:
    way = _toward(dim.first, dim.second)
    if way is None:
        return []
    across, height = Point(-way.y, way.x), _number(item, "height")
    return _measured(dim, (_along(dim.first, across, height), _along(dim.second, across, height)))


def _orthogonal(item: Span, dim: _Dimension, _text: Point | None) -> list[Line]:
    height = _number(item, "height")
    if _number(item, "orientation") == 0:
        y = dim.first.y + height
        return _measured(dim, (Point(dim.first.x, y), Point(dim.second.x, y)))
    x = dim.first.x + height
    return _measured(dim, (Point(x, dim.first.y), Point(x, dim.second.y)))


def _leader(_item: Span, dim: _Dimension, text: Point | None) -> list[Line]:
    way = _toward(dim.first, dim.second)
    if way is None:
        return []
    tip = _along(dim.first, way, dim.offset)
    return [(tip, dim.second), *_arrow(tip, way, dim.arrow), *([(dim.second, text)] if text else [])]


def _cross(centre: Point, arm: Point) -> list[Line]:
    side = Point(-arm.y, arm.x)
    return [(_along(centre, way, -1), _along(centre, way, 1)) for way in (arm, side)]


def _center(_item: Span, dim: _Dimension, _text: Point | None) -> list[Line]:
    return _cross(dim.first, Point(dim.second.x - dim.first.x, dim.second.y - dim.first.y))


def _radial(item: Span, dim: _Dimension, text: Point | None) -> list[Line]:
    way = _toward(dim.first, dim.second)
    if way is None:
        return []
    knee = _along(dim.second, way, _number(item, "leader_length"))
    lines = [*_cross(dim.first, Point(dim.arrow, 0.0)), (dim.second, knee), *_arrow(dim.second, way, dim.arrow)]
    return [*lines, *([(knee, text)] if text else [])]


_TYPES: dict[str, Callable[[Span, _Dimension, Point | None], list[Line]]] = {
    "aligned": _aligned,
    "orthogonal": _orthogonal,
    "leader": _leader,
    "center": _center,
    "radial": _radial,
}


def dimension_lines(item: Span) -> list[Line] | None:
    """The lines of the dimension ``item``, or ``None`` for one whose type or points are not known.

    Raises:
        FrameError: a number of the dimension is not a number.

    Example:
        >>> from kicad_skill.domain.sexpr import spans
        >>> flat = "(dimension (type orthogonal) (pts (xy 0 0) (xy 8 0)) (height 3) (orientation 0))"
        >>> bar = dimension_lines(spans(flat))[0]
        >>> [(p.x, p.y) for p in bar]
        [(0.0, 3.0), (8.0, 3.0)]
        >>> dimension_lines(spans("(dimension (type spiral) (pts (xy 0 0) (xy 8 0)))")) is None
        True
    """
    kind, pts, style = child(item, "type"), child(item, "pts"), child(item, "style")
    lines_of = _TYPES.get(kind.items[1].text) if kind is not None and len(kind.items) > 1 else None
    points = [Point(*p) for i in (pts.items if pts is not None else ()) if i.head == "xy" and (p := xy(i))]
    if lines_of is None or len(points) != _POINTS:
        return None
    way = child(style, "arrow_direction") if style is not None else None
    dim = _Dimension(
        *points,
        arrow=_style(item, "arrow_length", _DEFAULT_ARROW),
        offset=_style(item, "extension_offset", 0.0),
        rise=_style(item, "extension_height", 0.0),
        inward=way is not None and [i.text for i in way.items[1:]] == ["inward"],
    )
    words = child(item, "gr_text")
    where = xy(child(words, "at")) if words is not None else None
    return lines_of(item, dim, Point(*where) if where else None)
