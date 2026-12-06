"""Which pads of a net its copper leaves cut off from the net's main copper.

KiCad's DRC lists one unconnected item per extra island of a net, but a link between two fill pieces carries
position (0, 0), so it does not say WHICH pads an island holds. The place step needs those pads to make room
beside them, so the net's connectivity is worked out here from the board text:

* the filled pieces of the net's zones (:func:`zones.net_fills`); two pieces of one layer belonging to different
  zones are joined where they abut (KiCad fills one up to the other);
* the net's vias and drilled pads join the pieces on both layers that hold them, or whose edge lies within a relief
  gap of their copper (KiCad joins such a pad through spokes across that gap); an SMD pad does the same on its
  own layer;
* the net's tracks join whatever their copper touches on their layer: pieces, pads, vias and each other.

The main copper is the joined group with the most fill; every pad of the net outside it is cut off. A net with no
fill has nothing to judge. The check is geometric and may join a little more than KiCad does (a pad near a piece's
edge whose spokes KiCad starved), never less, so a pad it reports is one KiCad leaves apart too. Only the outer
copper layers are read.

Example:
    >>> cut_off_pads("(kicad_pcb)", "GND")
    ()
"""

from __future__ import annotations

from dataclasses import dataclass
from math import hypot, inf
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.fill_pieces import CELL, FillPiece, Groups
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.polygon import Point, Polygon, polygons_intersect, regular_polygon
from kicad_skill.domain.pcb.zones import COPPER_LAYERS, PourRules, net_fills, pieces_abut

if TYPE_CHECKING:
    from collections.abc import Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.pads import PadView

__all__ = ["cut_off_pads"]

#: How far past a pad's or via's copper a piece's edge may lie and still be joined to it: the relief gap, and a
#: little for the fill's own rounding.
_GAP = PourRules().thermal_gap + CELL / 10
#: Sides of the polygon a via's copper is drawn with.
_VIA_SIDES = 12


@dataclass(frozen=True)
class _Copper:
    """One item of the net that is not a fill piece: its layers, its copper outline, and the pad it is, if one."""

    layers: frozenset[str]
    outline: Polygon
    centre: Point
    radius: float
    pad: tuple[str, str] | None = None


def _on(layers: Sequence[str]) -> frozenset[str]:
    if any(layer in ("*.Cu", "F&B.Cu") for layer in layers):
        return frozenset(COPPER_LAYERS)
    return frozenset(layer for layer in layers if layer in COPPER_LAYERS)


def _pad(reference: str, pad: PadView) -> _Copper:
    return _Copper(_on(pad.layers), pad.outline, pad.centre, max(pad.size) / 2, (reference, pad.number))


def _track_outline(a: Point, b: Point, width: float) -> Polygon:
    length = hypot(b.x - a.x, b.y - a.y)
    half = width / 2
    if length == 0:
        return Polygon(
            (
                Point(a.x - half, a.y - half),
                Point(a.x + half, a.y - half),
                Point(a.x + half, a.y + half),
                Point(a.x - half, a.y + half),
            )
        )
    # the track's own copper from end to end, its round ends left out: they lie inside whatever the end touches
    nx, ny = -(b.y - a.y) / length * half, (b.x - a.x) / length * half
    return Polygon(
        (Point(a.x + nx, a.y + ny), Point(b.x + nx, b.y + ny), Point(b.x - nx, b.y - ny), Point(a.x - nx, a.y - ny))
    )


def _items(board: BoardGeometry, net: str) -> list[_Copper]:
    items = [_pad(fp.reference, pad) for fp in board.footprints for pad in fp.pads if pad.net == net]
    items += [
        _Copper(frozenset(COPPER_LAYERS), regular_polygon(v.position, v.size / 2, _VIA_SIDES), v.position, v.size / 2)
        for v in board.vias
        if v.net == net
    ]
    for track in board.tracks:
        if track.net != net or track.layer not in COPPER_LAYERS:
            continue
        for a, b in zip(track.points, track.points[1:], strict=False):
            outline = _track_outline(a, b, track.width)
            items.append(_Copper(frozenset((track.layer,)), outline, a, 0.0))
    return items


def _touch(first: _Copper, second: _Copper) -> bool:
    if not first.layers & second.layers or not first.outline.box.overlaps(second.outline.box):
        return False
    return polygons_intersect(first.outline, second.outline)


def _reaches(item: _Copper, piece: FillPiece) -> bool:
    if piece.layer not in item.layers:
        return False
    if item.pad is None and item.radius == 0.0:
        return piece.box.overlaps(item.outline.box) and polygons_intersect(item.outline, piece.polygon)
    # The box test must allow the same reach as the edge test after it, or a pad in the fill's thermal gap at the
    # edge of a piece (its own box clear of the piece's) is dropped before the reach is measured.
    reach = item.radius + _GAP
    if not piece.box.contains(item.centre, margin=reach):
        return False
    return piece.inside(item.centre) or piece.edge_distance(item.centre, reach) < inf


def _joined(pieces: Sequence[FillPiece], items: Sequence[_Copper]) -> Groups:
    """The groups of the pieces (indices first) and the items (after them) that touch, directly or in a chain."""
    groups = Groups(len(pieces) + len(items))
    for i, first in enumerate(pieces):
        for j in range(i + 1, len(pieces)):
            second = pieces[j]
            if first.layer == second.layer and first.zone != second.zone and pieces_abut(first.polygon, second.polygon):
                groups.join(i, j)
    for k, item in enumerate(items):
        for i, piece in enumerate(pieces):
            if _reaches(item, piece):
                groups.join(len(pieces) + k, i)
        for m in range(k + 1, len(items)):
            if _touch(item, items[m]):
                groups.join(len(pieces) + k, len(pieces) + m)
    return groups


def cut_off_pads(text: str, net: str) -> tuple[tuple[str, str], ...]:
    """The pads (reference, number) of ``net`` that its copper does not join to the net's main copper.

    Args:
        text: the board's ``.kicad_pcb`` text, its zones filled.
        net: the net to judge.

    Returns:
        The cut-off pads in board order; empty when the net has no fill or every pad is joined.
    """
    pieces = [
        FillPiece(zone, layer, polygon) for zone, layer, polygon in net_fills(text, net) if layer in COPPER_LAYERS
    ]
    if not pieces:
        return ()
    items = _items(read_board(text), net)
    groups = _joined(pieces, items)
    area: dict[int, float] = {}
    for i, piece in enumerate(pieces):
        area[groups.find(i)] = area.get(groups.find(i), 0.0) + piece.polygon.area
    main = max(sorted(area), key=lambda root: area[root])
    return tuple(
        item.pad
        for k, item in enumerate(items, start=len(pieces))
        if item.pad is not None and groups.find(k) != groups.find(main)
    )
