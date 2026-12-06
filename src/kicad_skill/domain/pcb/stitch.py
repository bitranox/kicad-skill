"""Stitch vias: join the filled pieces of a ground net that nothing else joins (rule 6).

A filled pour breaks into pieces where tracks of other nets cut it, and the pieces of one layer are joined to each
other only through the other layer: by a via or a through-hole pad of the net that both reach, or by a ground track
the router adds later. A piece that lies over copper of its own net on the other layer can be joined there by one
via, which costs no routing and keeps the ground copper in one piece without tracks (what ``board pour-check``
asks). Pieces that only reach each other, and none of the rest, get no via: it would join nothing to the net.

The main piece is the joined group with the most copper. Every piece outside it that overlaps a piece of the group
on the other layer gets one via, at the spot of that overlap deepest inside both pieces, clear of pads, other vias
and via keep-outs; the group then grows, so a piece can join through one joined before it. The filled pieces
already keep the board's clearance from copper of other nets, so a via whose copper lies inside both pieces keeps
it too. Two pieces of one layer belonging to different zones of the net (a pour and a cooling zone) are one piece
where they abut, as KiCad fills one up to the other.

Example:
    >>> stitch_points("(kicad_pcb)", "GND")
    ()
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import product
from math import ceil, floor, hypot, inf, sqrt
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.polygon import Box, Point, Polygon, point_segment_distance
from kicad_skill.domain.pcb.zones import COPPER_LAYERS, PourRules, net_fills, pieces_abut

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry

__all__ = ["StitchRules", "stitch_items", "stitch_points"]

#: The cell of the grids that find a point's nearby edges, mm.
_CELL = 1.0
#: The most grid points one overlap is searched at; a larger overlap is searched on a coarser grid.
_MOST_POINTS = 40_000
#: How deep into both pieces a spot is ranked; deeper than this counts the same, mm.
_DEPTH_CAP = 2.0


@dataclass(frozen=True)
class StitchRules:
    """The stitch via and how the search places it.

    Attributes:
        via_size: the via's copper diameter, mm.
        via_drill: its hole, mm.
        clearance: from a pad and from another via, copper to copper, mm.
        step: the spacing of the grid of spots tried, mm.

    Raises:
        ValueError: a size, the clearance or the step that is not positive.
    """

    via_size: float = 0.6
    via_drill: float = 0.3
    clearance: float = 0.2
    step: float = 0.25

    def __post_init__(self) -> None:
        for name in ("via_size", "via_drill", "clearance", "step"):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive, got {getattr(self, name)}")


def _cell(point: Point) -> tuple[int, int]:
    return floor(point.x / _CELL), floor(point.y / _CELL)


@dataclass
class _Piece:
    """One filled piece of the net with the grids that answer inside and nearest-edge questions fast."""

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
        span = ceil(reach / _CELL)
        near = (
            edge
            for dx, dy in product(range(-span, span + 1), repeat=2)
            for edge in self.cells.get((x + dx, y + dy), ())
        )
        found = min((point_segment_distance(point, a, b) for a, b in near), default=inf)
        return found if found <= reach else inf


class _Groups:
    """Which pieces are joined: a union-find over their indices."""

    def __init__(self, count: int) -> None:
        self.parent = list(range(count))

    def find(self, index: int) -> int:
        while self.parent[index] != index:
            self.parent[index] = self.parent[self.parent[index]]
            index = self.parent[index]
        return index

    def join(self, first: int, second: int) -> None:
        self.parent[self.find(first)] = self.find(second)


@dataclass(frozen=True)
class _Obstacles:
    """What a stitch via keeps clear of: pads, other vias and via keep-outs."""

    pads: tuple[Box, ...]
    vias: tuple[tuple[Point, float], ...]
    keepouts: tuple[Polygon, ...]

    def clear(self, point: Point, rules: StitchRules) -> bool:
        reach = rules.via_size / 2 + rules.clearance
        if any(box.contains(point, margin=reach) for box in self.pads):
            return False
        if any(hypot(point.x - at.x, point.y - at.y) < radius + reach for at, radius in self.vias):
            return False
        radius = rules.via_size / 2
        return not any(
            area.contains(point) or any(point_segment_distance(point, a, b) < radius for a, b in area.edges())
            for area in self.keepouts
        )


def _obstacles(board: BoardGeometry) -> _Obstacles:
    keepouts = tuple(
        polygon
        for zone in board.zones
        if "vias" in zone.keepout and set(zone.layers) & {*COPPER_LAYERS, "*.Cu", "F&B.Cu"}
        for polygon in zone.polygons
    )
    return _Obstacles(
        pads=tuple(pad.outline.box for fp in board.footprints for pad in fp.pads),
        vias=tuple((v.position, v.size / 2) for v in board.vias),
        keepouts=keepouts,
    )


def _joints(board: BoardGeometry, net: str) -> list[tuple[Point, float]]:
    """Where the net passes between the layers already: its vias and through-hole pads, with their copper radius."""
    joints = [(v.position, v.size / 2) for v in board.vias if v.net == net]
    joints += [
        (pad.centre, max(pad.size) / 2)
        for fp in board.footprints
        for pad in fp.pads
        if pad.net == net and pad.drill is not None
    ]
    return joints


def _join_existing(pieces: Sequence[_Piece], groups: _Groups, joints: Iterable[tuple[Point, float]]) -> None:
    for i, j in product(range(len(pieces)), repeat=2):
        first, second = pieces[i], pieces[j]
        if (
            i < j
            and first.layer == second.layer
            and first.zone != second.zone
            and pieces_abut(first.polygon, second.polygon)
        ):
            groups.join(i, j)
    # a joint reaches a piece that holds it, or one whose edge lies within a relief gap of its copper (KiCad joins
    # a thermal-relief pad through spokes across that gap, so its centre sits in a hole of the fill)
    gap = PourRules().thermal_gap + _CELL / 10
    for at, radius in joints:
        reached = [
            i for i, piece in enumerate(pieces) if piece.inside(at) or piece.edge_distance(at, radius + gap) < inf
        ]
        for i in reached[1:]:
            groups.join(reached[0], i)


def _spot(first: _Piece, second: _Piece, obstacles: _Obstacles, rules: StitchRules) -> Point | None:
    """The spot of the two pieces' overlap deepest inside both, keeping clear of the obstacles, or ``None``."""
    a, b = first.box, second.box
    x0, y0, x1, y1 = max(a.x0, b.x0), max(a.y0, b.y0), min(a.x1, b.x1), min(a.y1, b.y1)
    if x0 >= x1 or y0 >= y1:
        return None
    step = max(rules.step, sqrt((x1 - x0) * (y1 - y0) / _MOST_POINTS))
    reach = rules.via_size / 2
    best: tuple[float, Point] | None = None
    for sx, sy in product(range(int((x1 - x0) / step) + 1), range(int((y1 - y0) / step) + 1)):
        point = Point(x0 + sx * step, y0 + sy * step)
        depth = min(first.edge_distance(point, _DEPTH_CAP), second.edge_distance(point, _DEPTH_CAP), _DEPTH_CAP)
        if depth < reach or (best is not None and depth <= best[0]):
            continue
        if first.inside(point) and second.inside(point) and obstacles.clear(point, rules):
            best = (depth, point)
    return best[1] if best is not None else None


def stitch_points(text: str, net: str, rules: StitchRules | None = None) -> tuple[Point, ...]:
    """Where to put a via so that every filled piece of ``net`` that can be joined to its main piece is.

    Args:
        text: the board's ``.kicad_pcb`` text, its zones filled.
        net: the ground net.
        rules: the via and the search; the defaults otherwise.

    Returns:
        The via centres in the order they were found; empty when every piece is joined or none can be.
    """
    chosen = rules or StitchRules()
    pieces = [_Piece(zone, layer, polygon) for zone, layer, polygon in net_fills(text, net) if layer in COPPER_LAYERS]
    if not pieces:
        return ()
    board = read_board(text)
    groups = _Groups(len(pieces))
    _join_existing(pieces, groups, _joints(board, net))
    obstacles = _obstacles(board)
    area: dict[int, float] = {}
    for i, piece in enumerate(pieces):
        area[groups.find(i)] = area.get(groups.find(i), 0.0) + piece.polygon.area
    main = max(sorted(area), key=lambda root: area[root])
    stitched: list[Point] = []
    while (found := _next_stitch(pieces, groups, main, obstacles, chosen)) is not None:
        outside, point = found
        groups.join(outside, main)
        main = groups.find(main)
        stitched.append(point)
    return tuple(stitched)


def _next_stitch(
    pieces: Sequence[_Piece], groups: _Groups, main: int, obstacles: _Obstacles, rules: StitchRules
) -> tuple[int, Point] | None:
    """The first piece outside the main group that a via can join to it, with the via's spot."""
    root = groups.find(main)
    joined = [i for i in range(len(pieces)) if groups.find(i) == root]
    for i, piece in enumerate(pieces):
        if groups.find(i) == root:
            continue
        for j in joined:
            if pieces[j].layer == piece.layer:
                continue
            point = _spot(piece, pieces[j], obstacles, rules)
            if point is not None:
                return i, point
    return None


def stitch_items(points: Iterable[Point], net: str, rules: StitchRules | None = None) -> list[str]:
    """The stitch vias as board item lines: through vias of ``net``."""
    chosen = rules or StitchRules()
    return [
        f"\t(via (at {p.x:g} {p.y:g}) (size {chosen.via_size:g}) (drill {chosen.via_drill:g})"
        f' (layers "F.Cu" "B.Cu") (net "{net}"))\n'
        for p in points
    ]
