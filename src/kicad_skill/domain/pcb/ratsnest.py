"""The airwires of a board: per net a minimum spanning tree over its pads, and where airwires of different nets cross.

KiCad draws a net's unrouted connections as the shortest tree joining its pads (its ratsnest);
:func:`airwires` builds the same kind of tree from the pad centres (Prim's algorithm, ties broken by
pad order, so the result never depends on dictionary order). Two airwires of different nets
**cross** when each passes through the other's inside (:func:`~kicad_skill.domain.pcb.polygon.segment_crossing`
says ``PROPER``): wires that only meet at a pad, or run along one line, do not count. Every crossing
is a place where one of the two nets must change layers or go round once routed, so fewer crossings
mean fewer vias and shorter tracks; that is the number :meth:`Placer.untangle
<kicad_skill.domain.pcb.placer.Placer.untangle>` lowers.

Pads with no net, and KiCad's ``unconnected-...`` nets (one pad each), have no airwire. The caller
may leave nets out (ground nets, which reach a pour, not a track).
"""

from __future__ import annotations

from dataclasses import dataclass
from math import hypot
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.polygon import Crossing, Point, segment_crossing

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping, Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry

__all__ = ["Airwire", "Ratsnest", "airwires", "count_crossings", "crossing_pairs", "net_pads", "ratsnest"]


@dataclass(frozen=True)
class Airwire:
    """One unrouted connection: a net and the two pad centres it joins."""

    net: str
    start: Point
    end: Point

    @property
    def length(self) -> float:
        """Its length, mm."""
        return hypot(self.end.x - self.start.x, self.end.y - self.start.y)


@dataclass(frozen=True)
class Ratsnest:
    """A board's airwires, how many pairs of different nets cross, and their total length (mm)."""

    wires: tuple[Airwire, ...]
    crossings: int
    length: float


def net_pads(board: BoardGeometry, *, exclude: Collection[str] = ()) -> dict[str, list[Point]]:
    """Each net's pad centres, in board order, nets in ``exclude`` and nets with one pad left out."""
    found: dict[str, list[Point]] = {}
    for fp in board.footprints:
        for pad in fp.pads:
            if pad.net and pad.net not in exclude and not pad.net.startswith("unconnected-"):
                found.setdefault(pad.net, []).append(pad.centre)
    return {net: points for net, points in found.items() if len(points) > 1}


def _tree(net: str, points: Sequence[Point]) -> list[Airwire]:
    """Prim's minimum spanning tree over ``points``; ties go to the lower index."""
    inside = [False] * len(points)
    best = [float("inf")] * len(points)
    parent = [-1] * len(points)
    best[0] = 0.0
    wires: list[Airwire] = []
    for _ in points:
        here = min((i for i in range(len(points)) if not inside[i]), key=lambda i: (best[i], i))
        inside[here] = True
        if parent[here] >= 0:
            wires.append(Airwire(net, points[parent[here]], points[here]))
        for other, point in enumerate(points):
            if inside[other]:
                continue
            reach = hypot(point.x - points[here].x, point.y - points[here].y)
            if reach < best[other]:
                best[other], parent[other] = reach, here
    return wires


def airwires(pads: Mapping[str, Sequence[Point]]) -> list[Airwire]:
    """Every net's minimum spanning tree, nets in name order.

    Example:
        >>> wires = airwires({"A": [Point(0, 0), Point(10, 0), Point(1, 0)]})
        >>> sorted(round(w.length, 3) for w in wires)
        [1.0, 9.0]
    """
    return [wire for net in sorted(pads) for wire in _tree(net, pads[net])]


def crossing_pairs(wires: Sequence[Airwire]) -> list[tuple[int, int]]:
    """The index pairs ``(i, j)``, ``i < j``, of airwires of different nets that properly cross."""
    boxes = [
        (min(w.start.x, w.end.x), min(w.start.y, w.end.y), max(w.start.x, w.end.x), max(w.start.y, w.end.y))
        for w in wires
    ]
    found: list[tuple[int, int]] = []
    for i, first in enumerate(wires):
        ax0, ay0, ax1, ay1 = boxes[i]
        for j in range(i + 1, len(wires)):
            second = wires[j]
            bx0, by0, bx1, by1 = boxes[j]
            if second.net == first.net or bx0 > ax1 or ax0 > bx1 or by0 > ay1 or ay0 > by1:
                continue
            if segment_crossing(first.start, first.end, second.start, second.end) is Crossing.PROPER:
                found.append((i, j))
    return found


def count_crossings(wires: Iterable[Airwire]) -> int:
    """How many pairs of airwires of different nets properly cross.

    Example:
        >>> a = Airwire("A", Point(0, 0), Point(2, 2))
        >>> b = Airwire("B", Point(0, 2), Point(2, 0))
        >>> count_crossings([a, b]), count_crossings([a, Airwire("A", Point(0, 2), Point(2, 0))])
        (1, 0)
    """
    return len(crossing_pairs(list(wires)))


def ratsnest(board: BoardGeometry, *, exclude: Collection[str] = ()) -> Ratsnest:
    """The board's airwires (nets in ``exclude`` left out), their crossings and total length."""
    wires = airwires(net_pads(board, exclude=exclude))
    # Summed from 0.0, so a board with no airwire has the float length its type promises, not the int 0.
    return Ratsnest(tuple(wires), count_crossings(wires), sum((w.length for w in wires), 0.0))
