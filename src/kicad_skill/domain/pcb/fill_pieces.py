"""The filled pieces of a net's zones, with the grids that answer inside and nearest-edge questions fast.

A zone's fill is saved as one ``filled_polygon`` per piece; a board with pours has a few dozen pieces of a few hundred
to a few thousand corners each. :class:`FillPiece` files each piece's edges by grid cell, so asking whether a point
lies inside, or how far it is from the nearest edge, reads only the edges near it. :class:`Groups` is the union-find
the stitch and island passes join pieces (and the copper between them) in.

Example:
    >>> from kicad_skill.domain.pcb.polygon import Box
    >>> piece = FillPiece(0, "F.Cu", Box(0, 0, 10, 10).polygon())
    >>> piece.inside(Point(5, 5)), piece.edge_distance(Point(5, 1), 2.0)
    (True, 1.0)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import product
from math import ceil, floor, inf

from kicad_skill.domain.pcb.polygon import Box, Point, Polygon, point_segment_distance

__all__ = ["CELL", "FillPiece", "Groups"]

#: The cell of the grids that find a point's nearby edges, mm.
CELL = 1.0


def _cell(point: Point) -> tuple[int, int]:
    return floor(point.x / CELL), floor(point.y / CELL)


@dataclass
class FillPiece:
    """One filled piece of a net: the zone it belongs to (its index among the board's zones), its layer, its outline."""

    zone: int
    layer: str
    polygon: Polygon
    box: Box = field(init=False)
    cells: dict[tuple[int, int], list[tuple[Point, Point]]] = field(
        init=False, default_factory=dict[tuple[int, int], list[tuple[Point, Point]]]
    )
    rows: dict[int, list[tuple[Point, Point]]] = field(init=False, default_factory=dict[int, list[tuple[Point, Point]]])

    def __post_init__(self) -> None:
        self.box = self.polygon.box
        for a, b in self.polygon.edges():
            (x0, y0), (x1, y1) = _cell(Point(min(a.x, b.x), min(a.y, b.y))), _cell(Point(max(a.x, b.x), max(a.y, b.y)))
            for key in product(range(x0, x1 + 1), range(y0, y1 + 1)):
                self.cells.setdefault(key, []).append((a, b))
            for row in range(y0, y1 + 1):
                self.rows.setdefault(row, []).append((a, b))

    def inside(self, point: Point) -> bool:
        """Even-odd ray cast to the right, over the edges of the point's row only."""
        crossings = 0
        for a, b in self.rows.get(_cell(point)[1], ()):
            if (a.y > point.y) != (b.y > point.y):
                x = a.x + (point.y - a.y) * (b.x - a.x) / (b.y - a.y)
                if x > point.x:
                    crossings += 1
        return crossings % 2 == 1

    def edge_distance(self, point: Point, reach: float) -> float:
        """The distance to the nearest edge when it is within ``reach``, else ``inf``."""
        x, y = _cell(point)
        span = ceil(reach / CELL)
        near = (
            edge
            for dx, dy in product(range(-span, span + 1), repeat=2)
            for edge in self.cells.get((x + dx, y + dy), ())
        )
        found = min((point_segment_distance(point, a, b) for a, b in near), default=inf)
        return found if found <= reach else inf


class Groups:
    """Which items are joined: a union-find over their indices."""

    def __init__(self, count: int) -> None:
        self.parent = list(range(count))

    def find(self, index: int) -> int:
        """The index that stands for ``index``'s group."""
        while self.parent[index] != index:
            self.parent[index] = self.parent[self.parent[index]]
            index = self.parent[index]
        return index

    def join(self, first: int, second: int) -> None:
        """Make one group of the two items' groups."""
        self.parent[self.find(first)] = self.find(second)
