"""What a track on one net and layer has to keep clear of: foreign copper, holes, the board's edge and keep-outs.

Each thing is a :class:`Shape` that tells how far a point lies from it and the gap a track's copper keeps to it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from itertools import pairwise
from typing import TYPE_CHECKING, Protocol

from kicad_skill.domain.json_values import json_at, json_items, json_number
from kicad_skill.domain.pcb.polygon import (
    MAX_SAGITTA,
    Box,
    Point,
    Polygon,
    flatten_arc,
    point_segment_distance,
    segment_distance,
)
from kicad_skill.domain.routing.steer import class_sizes

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry, TrackView

__all__ = [
    "CopperGaps",
    "HoleGaps",
    "KeepClear",
    "OwnCopper",
    "Shape",
    "TrackGaps",
    "board_minimums",
    "disc_shape",
    "edge_shape",
    "filled_shape",
    "hole_gaps",
    "hole_to_hole_gap",
    "on_layer",
    "own_copper",
    "track_gaps",
    "track_shape",
]


_HOLE_TO_HOLE = 0.25  # KiCad's own minimum in a new project


class CopperGaps(Protocol):
    """What tracks keep clear by, mm: ``hole`` to a hole, ``edge`` to the board edge, and between two nets."""

    @property
    def hole(self) -> float: ...

    @property
    def edge(self) -> float: ...

    @property
    def widest(self) -> float:
        """The largest gap between any two nets: what an area that bars every net keeps."""
        ...

    def between(self, one: str, other: str) -> float:
        """The gap copper of the net ``one`` keeps to copper of ``other``."""
        ...


@dataclass(frozen=True)
class TrackGaps:
    """What a track keeps clear by, mm: ``copper`` to other copper, ``hole`` to a hole, ``edge`` to the board edge."""

    copper: float = 0.2
    hole: float = 0.25
    edge: float = 0.5

    @property
    def widest(self) -> float:
        """The largest gap between any two nets, the one they all have here."""
        return self.copper

    def between(self, one: str, other: str) -> float:
        """The gap between copper of two nets: ``copper``, whichever they are."""
        return self.copper


def track_gaps(project: str | None) -> TrackGaps:
    """The gaps a ``.kicad_pro`` text asks for: the largest clearance of any net class, its hole and edge minimums.

    What the text does not set (KiCad writes 0 for "not set"), or no readable text at all, keeps the defaults.

    Example:
        >>> rules = '"board": {"design_settings": {"rules": {"min_copper_edge_clearance": 0.3}}}'
        >>> track_gaps('{"net_settings": {"classes": [{"name": "Default", "clearance": 0.25}]}, ' + rules + "}")
        TrackGaps(copper=0.25, hole=0.25, edge=0.3)
    """
    usual = TrackGaps()
    minimums = board_minimums(project)
    copper = [*class_sizes(project)[1], minimums.get("min_clearance", 0.0)]
    return TrackGaps(
        copper=max(copper) or usual.copper,
        hole=minimums.get("min_hole_clearance") or usual.hole,
        edge=minimums.get("min_copper_edge_clearance") or usual.edge,
    )


@dataclass(frozen=True)
class HoleGaps:
    """What a via keeps clear of a hole by, mm: ``drilled`` between the rims of the two holes, ``copper`` to its copper.

    A hole of the via's own net asks for the first alone.
    """

    drilled: float = _HOLE_TO_HOLE
    copper: float = TrackGaps.hole

    def of_via(self, diameter: float, drill: float, *, own: bool) -> float:
        """From the centre of a via to the rim of a hole, of its own net or of none or another.

        Example:
            >>> HoleGaps().of_via(0.6, 0.3, own=True), HoleGaps().of_via(0.6, 0.3, own=False)
            (0.4, 0.55)
        """
        between = drill / 2 + self.drilled
        return between if own else max(between, diameter / 2 + self.copper)


def hole_to_hole_gap(project: str | None) -> float:
    """What a ``.kicad_pro`` text asks between the rims of two holes, mm; KiCad's 0.25 where it sets none, or 0.

    Example:
        >>> project = '{"board": {"design_settings": {"rules": {"min_hole_to_hole": 0.5}}}}'
        >>> hole_to_hole_gap(project), hole_to_hole_gap(None)
        (0.5, 0.25)
    """
    return board_minimums(project).get("min_hole_to_hole") or _HOLE_TO_HOLE


def hole_gaps(project: str | None) -> HoleGaps:
    """What a ``.kicad_pro`` text asks a via to keep to a hole; KiCad's usual gaps where it sets none.

    Example:
        >>> hole_gaps('{"board": {"design_settings": {"rules": {"min_hole_to_hole": 0.5}}}}')
        HoleGaps(drilled=0.5, copper=0.25)
    """
    return HoleGaps(hole_to_hole_gap(project), track_gaps(project).hole)


def board_minimums(project: str | None) -> dict[str, float]:
    """The number-valued board design rules of a ``.kicad_pro`` text; none for no or unreadable text."""
    rules = json_items(json_at(project, "board", "design_settings", "rules"))
    found = ((name, json_number(value)) for name, value in rules.items())
    return {name: value for name, value in found if value is not None}


@dataclass(frozen=True)
class OwnCopper:
    """A pad or via of the path's own net."""

    centre: Point
    outline: Polygon | None
    radius: float

    def covers(self, point: Point) -> bool:
        if self.outline is not None:
            return self.outline.contains(point)
        return math.dist((point.x, point.y), (self.centre.x, self.centre.y)) < self.radius

    @property
    def shape(self) -> Shape:
        return (
            disc_shape(self.centre, 2 * self.radius, 0.0) if self.outline is None else filled_shape(self.outline, 0.0)
        )


def on_layer(layers: Iterable[str], layer: str) -> bool:
    """One of the ``layers`` as written names the copper ``layer``, by itself or through a wildcard."""
    return any(name in (layer, "*.Cu", "F&B.Cu") for name in layers)


def own_copper(board: BoardGeometry, net: str, layer: str) -> list[OwnCopper]:
    pads = [p for fp in board.footprints for p in fp.pads if p.net == net and on_layer(p.layers, layer)]
    return [
        *(OwnCopper(pad.centre, pad.outline, 0.0) for pad in pads),
        *(OwnCopper(via.position, None, via.size / 2) for via in board.vias if via.net == net),
    ]


@dataclass(frozen=True)
class Shape:
    """Something to keep ``gap`` away from: lines with a half ``width``, filled when ``solid``.

    ``slack`` is how far the true copper may reach past these lines, where a curve was flattened with its corners
    on it; :meth:`distance` takes it off, so a shape never reports more room than the copper leaves.
    """

    lines: tuple[tuple[Point, Point], ...]
    half: float
    gap: float
    box: Box
    solid: Polygon | None = None
    slack: float = 0.0

    def distance(self, point: Point) -> float:
        if self.solid is not None and self.solid.contains(point):
            return 0.0
        return max(0.0, min(point_segment_distance(point, a, b) for a, b in self.lines) - self.half - self.slack)

    def apart(self, start: Point, end: Point) -> float:
        """How far the straight from ``start`` to ``end`` stays from it, as :meth:`distance` tells it of a point."""
        if self.solid is not None and self.solid.contains(start):
            return 0.0
        return max(0.0, min(segment_distance(start, end, a, b) for a, b in self.lines) - self.half - self.slack)


#: A foreign arc is flattened this finely, mm, so its slack costs a neighbour almost no room.
_ARC_SAGITTA = 0.002


def filled_shape(polygon: Polygon, gap: float, *, slack: float = 0.0) -> Shape:
    """The whole inside of ``polygon`` as copper to keep ``gap`` clear of."""
    box = polygon.box
    grown = Box(box.x0 - slack, box.y0 - slack, box.x1 + slack, box.y1 + slack)
    return Shape(tuple(polygon.edges()), 0.0, gap, grown, polygon, slack)


def _line(points: Sequence[Point], width: float, gap: float, *, slack: float = 0.0) -> Shape:
    half = width / 2 + slack
    box = Box.around(points)
    grown = Box(box.x0 - half, box.y0 - half, box.x1 + half, box.y1 + half)
    return Shape(tuple(pairwise(points)), width / 2, gap, grown, None, slack)


def track_shape(track: TrackView, gap: float) -> Shape:
    """A track as copper to keep clear of: an arc flattened finely, its slack the flattening's."""
    if track.mid is None:
        return _line(track.points, track.width, gap)
    points = flatten_arc(track.start, track.mid, track.end, sagitta=_ARC_SAGITTA)
    return _line(points, track.width, gap, slack=_ARC_SAGITTA)


def disc_shape(centre: Point, diameter: float, gap: float) -> Shape:
    """A round thing, a via's copper or a hole, to keep ``gap`` clear of."""
    return _line((centre, centre), diameter, gap)


@dataclass(frozen=True)
class _NewLine:
    """A track that is not on the board yet."""

    net: str
    layer: str
    points: tuple[Point, ...]
    width: float


@dataclass
class KeepClear:
    """Everything on the board an arc must stay clear of, per net and layer."""

    board: BoardGeometry
    gaps: CopperGaps
    _known: dict[tuple[str, str], list[Shape]] = field(default_factory=dict[tuple[str, str], list[Shape]])
    _added: list[_NewLine] = field(default_factory=list["_NewLine"])

    def add_line(self, net: str, layer: str, points: Sequence[Point], width: float) -> None:
        """Keep the other nets clear of a new track of ``net`` too, beside all the board had when it was read."""
        self._added.append(_NewLine(net, layer, tuple(points), width))

    def foreign(self, net: str, layer: str) -> list[Shape]:
        key = (net, layer)
        if key not in self._known:
            self._known[key] = list(self._collect(net, layer))
        added = (one for one in self._added if one.net != net and one.layer == layer)
        return [*self._known[key], *(_line(one.points, one.width, self.gaps.between(net, one.net)) for one in added)]

    def _collect(self, net: str, layer: str) -> Iterator[Shape]:
        board, gaps = self.board, self.gaps
        for pad in (p for fp in board.footprints for p in fp.pads if not p.net or p.net != net):
            if on_layer(pad.layers, layer):
                yield filled_shape(pad.outline, gaps.between(net, pad.net), slack=pad.outline_slack)
            if pad.drill is not None:
                yield disc_shape(pad.centre, max(pad.drill), gaps.hole)
        for via in (v for v in board.vias if v.net != net):
            yield disc_shape(via.position, via.size, gaps.between(net, via.net))
            yield disc_shape(via.position, via.drill, gaps.hole)
        for track in (t for t in board.tracks if t.net != net and t.layer == layer):
            yield track_shape(track, gaps.between(net, track.net))
        for zone in (*board.zones, *(z for fp in board.footprints for z in fp.zones)):
            if "tracks" in zone.keepout and on_layer(zone.layers, layer):
                yield from (filled_shape(polygon, 0.0) for polygon in zone.polygons)
        # An edge arc or circle is flattened at the drawing default, and the reader does not say which edges were.
        for outline in (*((board.outline,) if board.outline else ()), *board.cutouts):
            yield edge_shape(outline, gaps.edge)


def edge_shape(outline: Polygon, gap: float) -> Shape:
    """The line of a board edge or cut-out, to keep ``gap`` clear of from either side."""
    box = outline.box
    grown = Box(box.x0 - MAX_SAGITTA, box.y0 - MAX_SAGITTA, box.x1 + MAX_SAGITTA, box.y1 + MAX_SAGITTA)
    return Shape(tuple(outline.edges()), 0.0, gap, grown, None, MAX_SAGITTA)
