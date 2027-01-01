"""Tracks drawn by hand: a route an LLM or a person gives as polylines, written as KiCad tracks with round bends.

A route is one net, a width and its legs; a leg is a polyline on one copper layer. Consecutive legs meet at a point
on different layers, and a through via stands there. Every inner corner of a leg becomes an arc tangent to both
straights (the board style this skill draws: no 45 or 90 degree corners). The arc's radius is the route's, 3 x the
width unless given, shrunk where the straights are too short to hold it: each straight gives at most half its
length to the arc at either end, so a track leaves a pad or via straight before it curves. A corner that cannot
hold an arc of half the track width is refused, never drawn angular: the caller moves the point.

Nothing here judges clearance or connectivity: the caller writes the items into a board and lets KiCad's DRC judge.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING

from kicad_skill.domain.sexpr import quoted

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = ["DrawError", "DrawnRoute", "Leg", "Piece", "leg_pieces", "route_items"]

XY = tuple[float, float]

#: How far a corner may turn before it counts as a turn back on itself, degrees: an arc around a near U-turn needs a
#: radius the legs never hold, and such a route is a mistake in the drawing.
_MOST_TURN = 175.0

#: Below this turn a point lies on a straight line and adds no arc, degrees.
_LEAST_TURN = 0.01

#: The default arc radius as a multiple of the track width.
_RADIUS_WIDTHS = 3.0

_DIGITS = 4

#: A leg is a line between two points at least.
_LEAST_POINTS = 2


class DrawError(ValueError):
    """A drawn route cannot be written as given: legs that do not chain, or a corner too tight for an arc."""


@dataclass(frozen=True)
class Leg:
    """A polyline on one copper layer: ``points`` in mm, at least two."""

    layer: str
    points: tuple[XY, ...]


@dataclass(frozen=True)
class DrawnRoute:
    """One net's drawn copper.

    Attributes:
        net: the net.
        width: the track width, mm.
        legs: the polylines, each starting where the one before ends, on another layer.
        radius: the arc radius at corners, mm; ``None`` for 3 x the width.
        via_size: the vias' diameter, mm.
        via_drill: the vias' drill, mm.
    """

    net: str
    width: float
    legs: tuple[Leg, ...]
    radius: float | None = None
    via_size: float = 0.6
    via_drill: float = 0.3


@dataclass(frozen=True)
class Piece:
    """A straight track from ``start`` to ``end``, or an arc through ``mid`` when ``mid`` is set."""

    start: XY
    end: XY
    mid: XY | None = None


def leg_pieces(points: Sequence[XY], *, width: float, radius: float | None = None) -> tuple[Piece, ...]:
    """The straights and arcs of one leg, in order, each starting where the one before ends.

    Raises:
        DrawError: fewer than two points, a corner turning back on itself, or a corner too tight for an arc of
            half the width.
    """
    path = _without_straight_points([(float(x), float(y)) for x, y in points])
    if len(path) < _LEAST_POINTS:
        raise DrawError("a leg needs two points at least, apart from each other")
    wanted = _RADIUS_WIDTHS * width if radius is None else radius
    pieces: list[Piece] = []
    here = path[0]
    for before, corner, after in zip(path, path[1:], path[2:], strict=False):
        entry, mid, leave = _arc(before, corner, after, wanted=wanted, least=width / 2)
        pieces.extend((Piece(_round(here), entry), Piece(entry, leave, mid)))
        here = leave
    pieces.append(Piece(_round(here), _round(path[-1])))
    return tuple(pieces)


def route_items(route: DrawnRoute) -> list[str]:
    """The board item lines of ``route``: its tracks and arcs, and a through via where two legs meet.

    They name the net as ``route`` does, as KiCad shows it; a board that writes it otherwise takes them through
    :func:`~kicad_skill.domain.routing.raw_names.with_raw_nets`.

    Raises:
        DrawError: a leg as :func:`leg_pieces` refuses it, or two legs that do not meet or share a layer.
    """
    _check_chain(route.legs)
    items: list[str] = []
    for index, leg in enumerate(route.legs):
        if index:
            items.append(_via(leg.points[0], route))
        items.extend(
            _track(piece, leg.layer, route) for piece in leg_pieces(leg.points, width=route.width, radius=route.radius)
        )
    return items


def _check_chain(legs: Sequence[Leg]) -> None:
    if not legs:
        raise DrawError("a route needs one leg at least")
    for leg in legs:
        if len(leg.points) < _LEAST_POINTS:
            raise DrawError(f"a leg on {leg.layer} needs two points at least")
    for first, second in pairwise(legs):
        if not _same(first.points[-1], second.points[0]):
            raise DrawError(
                f"legs do not meet: one ends at {_show(first.points[-1])}, the next starts at {_show(second.points[0])}"
            )
        if first.layer == second.layer:
            raise DrawError(f"two legs meet on the same layer {first.layer} at {_show(first.points[-1])}: join them")


def _without_straight_points(path: list[XY]) -> list[XY]:
    """``path`` without repeated points and without points that lie on a straight line through their neighbours."""
    kept: list[XY] = []
    for point in path:
        if kept and _same(kept[-1], point):
            continue
        if len(kept) > 1 and _turn(kept[-2], kept[-1], point) < _LEAST_TURN:
            kept[-1] = point
            continue
        kept.append(point)
    return kept


def _arc(before: XY, corner: XY, after: XY, *, wanted: float, least: float) -> tuple[XY, XY, XY]:
    """Where the arc at ``corner`` starts, its middle and where it ends."""
    turn = _turn(before, corner, after)
    if turn > _MOST_TURN:
        raise DrawError(f"the leg turns back on itself at {_show(corner)}")
    half = math.tan(math.radians(turn) / 2)
    room = min(math.dist(before, corner), math.dist(corner, after)) / 2
    radius = min(wanted, room / half)
    if radius < least:
        raise DrawError(
            f"the corner at {_show(corner)} is too tight for an arc of {least:g} mm (half the width): "
            "move the point or lengthen the straights beside it"
        )
    reach = radius * half
    into, out = _unit(before, corner), _unit(corner, after)
    entry = (corner[0] - into[0] * reach, corner[1] - into[1] * reach)
    leave = (corner[0] + out[0] * reach, corner[1] + out[1] * reach)
    side = 1.0 if into[0] * out[1] - into[1] * out[0] > 0 else -1.0
    centre = (entry[0] - into[1] * radius * side, entry[1] + into[0] * radius * side)
    toward = _unit(centre, corner)
    mid = (centre[0] + toward[0] * radius, centre[1] + toward[1] * radius)
    return _round(entry), _round(mid), _round(leave)


def _turn(before: XY, corner: XY, after: XY) -> float:
    """How far the path turns at ``corner``, degrees: 0 straight on, 180 straight back."""
    into, out = _unit(before, corner), _unit(corner, after)
    dot = max(-1.0, min(1.0, into[0] * out[0] + into[1] * out[1]))
    return math.degrees(math.acos(dot))


def _unit(start: XY, end: XY) -> XY:
    length = math.dist(start, end)
    return ((end[0] - start[0]) / length, (end[1] - start[1]) / length)


def _same(first: XY, second: XY) -> bool:
    return math.dist(first, second) < 10.0**-_DIGITS


def _round(point: XY) -> XY:
    return (round(point[0], _DIGITS) + 0.0, round(point[1], _DIGITS) + 0.0)


def _show(point: XY) -> str:
    return f"({point[0]:g}, {point[1]:g})"


def _track(piece: Piece, layer: str, route: DrawnRoute) -> str:
    ends = f"(start {piece.start[0]:g} {piece.start[1]:g})"
    if piece.mid is not None:
        ends += f" (mid {piece.mid[0]:g} {piece.mid[1]:g})"
    ends += f" (end {piece.end[0]:g} {piece.end[1]:g})"
    kind = "segment" if piece.mid is None else "arc"
    return f"\t({kind} {ends} (width {route.width:g}) (layer {quoted(layer)}) (net {quoted(route.net)}))\n"


def _via(point: XY, route: DrawnRoute) -> str:
    return (
        f"\t(via (at {point[0]:g} {point[1]:g}) (size {route.via_size:g}) (drill {route.via_drill:g})"
        f' (layers "F.Cu" "B.Cu") (net {quoted(route.net)}))\n'
    )
