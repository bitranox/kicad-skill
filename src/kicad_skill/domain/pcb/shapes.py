"""Drawings of a ``.kicad_pcb`` as polylines on the board, and lines chained into closed outlines.

A drawing (``gr_*`` on the board, ``fp_*`` in a footprint, ``gr_*`` primitives of a custom pad)
becomes a :class:`Piece`: a rectangle, circle or polygon is closed by itself; a line, arc or curve
is open and closes only together with the pieces that share its ends, which is how KiCad draws a
board outline or a courtyard out of separate lines. Arcs and circles are flattened to within
:data:`kicad_skill.domain.pcb.polygon.MAX_SAGITTA`.

Each drawing is flattened in its own frame and then placed, which is exact because a footprint's
turn and shift keep every distance: a turned circle is the same circle.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.frame import child, xy
from kicad_skill.domain.pcb.polygon import Point, Polygon, flatten_arc, flatten_circle

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from kicad_skill.domain.pcb.frame import XY
    from kicad_skill.domain.sexpr import Span

__all__ = ["COURTYARD_JOIN", "OUTLINE_JOIN", "Chained", "Piece", "chain", "drawing_piece", "pts_corners"]

#: How far apart (mm, straight-line distance) two courtyard line ends may be and still join, as KiCad 10.0.8
#: joins them: a 0.020 mm gap closes, 0.022 is ``malformed_courtyard`` (kicad-cli DRC, one board per gap).
COURTYARD_JOIN = 0.02
#: The same for ``Edge.Cuts``: KiCad 10.0.8 closes a 0.010 mm gap in the board outline, 0.012 is ``invalid_outline``.
OUTLINE_JOIN = 0.01
#: The longest chord (mm) a Bezier curve is cut into; curves are rare on outlines and courtyards.
_CURVE_CHORD = 0.25
_MIN_CURVE_STEPS = 8
_BEZIER_POINTS = 4
_MIN_CORNERS = 3


@dataclass(frozen=True)
class Piece:
    """One drawing as board points: an open polyline, or a closed outline (last corner joins the first)."""

    points: tuple[Point, ...]
    closed: bool


@dataclass(frozen=True)
class Chained:
    """Pieces joined end to end: the outlines that closed, and the polylines that did not."""

    closed: tuple[Polygon, ...]
    open: tuple[tuple[Point, ...], ...]


def _local(xy_: XY) -> Point:
    return Point(xy_[0], xy_[1])


def _rect(shape: Span) -> list[Point] | None:
    start, end = xy(child(shape, "start")), xy(child(shape, "end"))
    if start is None or end is None:
        return None
    (x0, y0), (x1, y1) = start, end
    return [Point(x0, y0), Point(x1, y0), Point(x1, y1), Point(x0, y1)]


def _circle(shape: Span) -> list[Point] | None:
    centre, end = xy(child(shape, "center")), xy(child(shape, "end"))
    if centre is None or end is None:
        return None
    return list(flatten_circle(_local(centre), math.dist(centre, end)).points)


def _arc(shape: Span) -> list[Point] | None:
    start, mid, end = xy(child(shape, "start")), xy(child(shape, "mid")), xy(child(shape, "end"))
    if start is None or mid is None or end is None:
        return None
    return list(flatten_arc(_local(start), _local(mid), _local(end)))


def _line(shape: Span) -> list[Point] | None:
    start, end = xy(child(shape, "start")), xy(child(shape, "end"))
    return None if start is None or end is None else [_local(start), _local(end)]


def pts_corners(shape: Span) -> tuple[Point, ...]:
    """The corners in the ``(pts ...)`` child of ``shape`` (a polygon, a zone outline), in its own frame.

    ``xy`` items are corners as written; an ``arc`` item is flattened in place.

    Raises:
        FrameError: a coordinate is not a number.

    Example:
        >>> from kicad_skill.domain.sexpr import spans
        >>> pts_corners(spans("(polygon (pts (xy 0 0) (xy 2 0) (xy 2 1)))"))
        (Point(x=0.0, y=0.0), Point(x=2.0, y=0.0), Point(x=2.0, y=1.0))
    """
    return tuple(_pts(shape))


def _pts(shape: Span) -> list[Point]:
    points = child(shape, "pts")
    found: list[Point] = []
    for item in points.items[1:] if points is not None else ():
        if item.head == "xy" and (point := xy(item)) is not None:
            found.append(_local(point))
        elif item.head == "arc" and (arc := _arc(item)) is not None:
            found.extend(arc if not found or found[-1] != arc[0] else arc[1:])
    return found


def _bezier(shape: Span) -> list[Point] | None:
    """A cubic Bezier curve (four control points) cut into chords of at most :data:`_CURVE_CHORD`."""
    control = _pts(shape)
    if len(control) != _BEZIER_POINTS:
        return None
    hull_length = sum(math.dist((a.x, a.y), (b.x, b.y)) for a, b in pairwise(control))
    steps = max(_MIN_CURVE_STEPS, math.ceil(hull_length / _CURVE_CHORD))
    p0, p1, p2, p3 = control
    curve: list[Point] = []
    for i in range(steps + 1):
        t = i / steps
        a, b, c, d = (1 - t) ** 3, 3 * (1 - t) ** 2 * t, 3 * (1 - t) * t**2, t**3
        curve.append(Point(a * p0.x + b * p1.x + c * p2.x + d * p3.x, a * p0.y + b * p1.y + c * p2.y + d * p3.y))
    return curve


_CLOSED = {"rect": _rect, "circle": _circle, "poly": _pts}
_OPEN = {"line": _line, "arc": _arc, "curve": _bezier}


def drawing_piece(shape: Span, place: Callable[[XY], Point] = _local) -> Piece | None:
    """The drawing ``shape`` (``gr_line``, ``fp_arc``, ...) as a piece, its points put on the board by ``place``.

    Returns ``None`` for a list that is not a drawing or lacks the points it needs.

    Raises:
        FrameError: a coordinate is not a number.

    Example:
        >>> from kicad_skill.domain.sexpr import spans
        >>> piece = drawing_piece(spans("(gr_rect (start 0 0) (end 2 1))"))
        >>> piece.closed, [(p.x, p.y) for p in piece.points]
        (True, [(0.0, 0.0), (2.0, 0.0), (2.0, 1.0), (0.0, 1.0)])
    """
    kind = shape.head.partition("_")[2]
    reader = _CLOSED.get(kind) or _OPEN.get(kind)
    points = reader(shape) if reader is not None else None
    if not points:
        return None
    return Piece(points=tuple(place((p.x, p.y)) for p in points), closed=kind in _CLOSED)


def _distance(a: Point, b: Point) -> float:
    return math.hypot(a.x - b.x, a.y - b.y)


def _take_next(path: list[Point], rest: list[tuple[Point, ...]], join: float) -> bool:
    """Append to ``path`` the piece in ``rest`` whose start or end lies nearest ``path``'s end, within ``join``.

    The nearest end wins, not the first one in reach: two outlines drawn closer than ``join`` would
    otherwise be stitched into one path that closes neither. False when no end is in reach.
    """
    end = path[-1]
    reach = [
        (_distance(points[at], end), index, at == 0)
        for index, points in enumerate(rest)
        for at in (0, -1)
        if _distance(points[at], end) <= join
    ]
    if not reach:
        return False
    _, index, forward = min(reach)
    points = rest.pop(index)
    path.extend(points[1:] if forward else reversed(points[:-1]))
    return True


def _closes(path: list[Point], join: float) -> bool:
    return len(path) > _MIN_CORNERS and _distance(path[0], path[-1]) <= join


def _extend(path: list[Point], rest: list[tuple[Point, ...]], join: float) -> list[Point]:
    """``path`` grown at its end, then (when still open) at its start, by every piece that joins it."""
    for _ in range(2):
        while not _closes(path, join) and _take_next(path, rest, join):
            pass
        if _closes(path, join):
            break
        path.reverse()
    return path


def chain(pieces: Iterable[Piece], *, join: float) -> Chained:
    """Join open pieces end to end (either direction) into closed outlines; closed pieces stay as they are.

    Args:
        pieces: the drawings of one layer group.
        join: how far apart two ends may be and still join, mm (:data:`COURTYARD_JOIN`,
            :data:`OUTLINE_JOIN`): KiCad joins courtyard and outline lines at different distances.

    Returns:
        The closed outlines, and the paths that close nothing.

    Example:
        >>> lines = [Piece((Point(0, 0), Point(2, 0)), closed=False), Piece((Point(0, 1), Point(2, 1)), closed=False),
        ...          Piece((Point(2, 0), Point(2, 1)), closed=False),
        ...          Piece((Point(0, 1), Point(0, 0.01)), closed=False)]
        >>> result = chain(lines, join=COURTYARD_JOIN)
        >>> len(result.closed), round(result.closed[0].area, 2), result.open
        (1, 2.0, ())
        >>> len(chain(lines, join=0.001).open)
        1
    """
    listed = list(pieces)
    closed = [Polygon(p.points) for p in listed if p.closed and len(p.points) >= _MIN_CORNERS]
    rest = [p.points for p in listed if not p.closed]
    still_open: list[tuple[Point, ...]] = []
    while rest:
        path = _extend(list(rest.pop(0)), rest, join)
        if _closes(path, join):
            closed.append(Polygon(tuple(path[:-1])))
        else:
            still_open.append(tuple(path))
    return Chained(closed=tuple(closed), open=tuple(still_open))
