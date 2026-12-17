"""What a track on one net and layer has to keep clear of: foreign copper, holes, the board's edge and keep-outs.

Each thing is a :class:`Shape` that tells how far a point lies from it and the gap a track's copper keeps to it.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from itertools import pairwise
from typing import TYPE_CHECKING, cast

from kicad_skill.domain.pcb.polygon import MAX_SAGITTA, Box, Point, Polygon, flatten_arc, point_segment_distance
from kicad_skill.domain.routing.steer import class_sizes

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry, TrackView

__all__ = ["KeepClear", "OwnCopper", "Shape", "TrackGaps", "own_copper", "track_gaps"]


@dataclass(frozen=True)
class TrackGaps:
    """What a track keeps clear by, mm: ``copper`` to other copper, ``hole`` to a hole, ``edge`` to the board edge."""

    copper: float = 0.2
    hole: float = 0.25
    edge: float = 0.5


def track_gaps(project: str | None) -> TrackGaps:
    """The gaps a ``.kicad_pro`` text asks for: the largest clearance of any net class, its hole and edge minimums.

    What the text does not set (KiCad writes 0 for "not set"), or no readable text at all, keeps the defaults.

    Example:
        >>> rules = '"board": {"design_settings": {"rules": {"min_copper_edge_clearance": 0.3}}}'
        >>> track_gaps('{"net_settings": {"classes": [{"name": "Default", "clearance": 0.25}]}, ' + rules + "}")
        TrackGaps(copper=0.25, hole=0.25, edge=0.3)
    """
    usual = TrackGaps()
    minimums = _minimums(project)
    copper = [*class_sizes(project)[1], minimums.get("min_clearance", 0.0)]
    return TrackGaps(
        copper=max(copper) or usual.copper,
        hole=minimums.get("min_hole_clearance") or usual.hole,
        edge=minimums.get("min_copper_edge_clearance") or usual.edge,
    )


def _minimums(project: str | None) -> dict[str, float]:
    """The number-valued board design rules of a ``.kicad_pro`` text; none for no or unreadable text."""
    try:
        level: object = json.loads(project or "{}")
    except ValueError:
        return {}
    for key in ("board", "design_settings", "rules"):
        level = cast("dict[str, object]", level).get(key) if isinstance(level, dict) else None
    rules = cast("dict[str, object]", level) if isinstance(level, dict) else {}
    return {k: float(v) for k, v in rules.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}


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


def _on_layer(layers: Iterable[str], layer: str) -> bool:
    return any(name in (layer, "*.Cu", "F&B.Cu") for name in layers)


def own_copper(board: BoardGeometry, net: str, layer: str) -> list[OwnCopper]:
    pads = [p for fp in board.footprints for p in fp.pads if p.net == net and _on_layer(p.layers, layer)]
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


#: A foreign arc is flattened this finely, mm, so its slack costs a neighbour almost no room.
_ARC_SAGITTA = 0.002


def _filled(polygon: Polygon, gap: float, *, slack: float = 0.0) -> Shape:
    box = polygon.box
    grown = Box(box.x0 - slack, box.y0 - slack, box.x1 + slack, box.y1 + slack)
    return Shape(tuple(polygon.edges()), 0.0, gap, grown, polygon, slack)


def _line(points: Sequence[Point], width: float, gap: float, *, slack: float = 0.0) -> Shape:
    half = width / 2 + slack
    box = Box.around(points)
    grown = Box(box.x0 - half, box.y0 - half, box.x1 + half, box.y1 + half)
    return Shape(tuple(pairwise(points)), width / 2, gap, grown, None, slack)


def _track(track: TrackView, gap: float) -> Shape:
    """A track as copper to keep clear of: an arc flattened finely, its slack the flattening's."""
    if track.mid is None:
        return _line(track.points, track.width, gap)
    points = flatten_arc(track.start, track.mid, track.end, sagitta=_ARC_SAGITTA)
    return _line(points, track.width, gap, slack=_ARC_SAGITTA)


def _disc(centre: Point, diameter: float, gap: float) -> Shape:
    return _line((centre, centre), diameter, gap)


@dataclass
class KeepClear:
    """Everything on the board an arc must stay clear of, per net and layer."""

    board: BoardGeometry
    gaps: TrackGaps
    _known: dict[tuple[str, str], list[Shape]] = field(default_factory=dict[tuple[str, str], list[Shape]])

    def foreign(self, net: str, layer: str) -> list[Shape]:
        key = (net, layer)
        if key not in self._known:
            self._known[key] = list(self._collect(net, layer))
        return self._known[key]

    def _collect(self, net: str, layer: str) -> Iterator[Shape]:
        board, copper = self.board, self.gaps.copper
        for pad in (p for fp in board.footprints for p in fp.pads if not p.net or p.net != net):
            if _on_layer(pad.layers, layer):
                yield _filled(pad.outline, copper, slack=pad.outline_slack)
            if pad.drill is not None:
                yield _disc(pad.centre, max(pad.drill), self.gaps.hole)
        for via in (v for v in board.vias if v.net != net):
            yield _disc(via.position, via.size, copper)
            yield _disc(via.position, via.drill, self.gaps.hole)
        for track in (t for t in board.tracks if t.net != net and t.layer == layer):
            yield _track(track, copper)
        for zone in (*board.zones, *(z for fp in board.footprints for z in fp.zones)):
            if "tracks" in zone.keepout and _on_layer(zone.layers, layer):
                yield from (_filled(polygon, 0.0) for polygon in zone.polygons)
        # An edge arc or circle is flattened at the drawing default, and the reader does not say which edges were.
        for outline in (*((board.outline,) if board.outline else ()), *board.cutouts):
            yield _filled_edge(outline, self.gaps.edge)


def _filled_edge(outline: Polygon, gap: float) -> Shape:
    box = outline.box
    grown = Box(box.x0 - MAX_SAGITTA, box.y0 - MAX_SAGITTA, box.x1 + MAX_SAGITTA, box.y1 + MAX_SAGITTA)
    return Shape(tuple(outline.edges()), 0.0, gap, grown, None, MAX_SAGITTA)
