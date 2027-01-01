"""The temporary board one block is routed on: the block's area as its outline, the rest only as obstacles.

``route-blocks`` routes a block alone, on a copy of the board cut down to the block's area
(:func:`~kicad_skill.domain.pcb.block_area.block_area`). The cut-out keeps the full board's coordinates, setup,
layers and net classes, so the copper routed on it copies back unchanged. It holds:

* every ``Edge.Cuts`` drawing, the board's and the footprints', replaced by the area, one closed polygon per piece, and
  by each cut-out of the board that lies inside a piece, as a closed polygon of its own: a hole the router keeps clear
  of, whether the board draws it or a part does (the slots of a jack);
* the block's own footprints, as written but for that (their pads keep their nets, so the router joins them);
* every other footprint whose courtyard meets the area, every pad's net taken off: an obstacle the router keeps
  clear of and never joins to (a pad of a net leaving the block that kept its net would be routed to);
* the tracks, arcs and vias whose copper reaches into the area, as obstacles: a ground item keeps its net (no pass
  routes a ground), every other one loses it, so a net the block routes is joined only between the block's own pads.
  Ground vias that are to give way are taken off the board before it is cut
  (:func:`~kicad_skill.domain.pcb.block_copper.loose_ground_vias`);
* the board's ground pours and keep-outs (rule areas) whose outline meets the area; every other zone goes.

Every other footprint, track, arc, via and zone is left out, and so is every group (its members would name items
the cut-out does not hold). The nets the cut-out routes (:attr:`CutOut.nets`) are those with two pads or more among
the block's footprints, grounds left out: they are poured, never part of a block's copper.

KiCad gives a track, arc or via on no net that touches a pad that pad's net when it loads the board, so carried copper
stays netless in KiCad only where it is clear of every pad with a net.

A kept footprint whose ``Edge.Cuts`` drawing closes no outline is refused (:class:`CutOutError`), and so is one that
draws a hole the area's edge runs through: neither can be a hole of the cut-out, and without it the router would run
over a cut of the board. :func:`~kicad_skill.domain.pcb.block_area.block_area` steps round a hole that reaches out of
the area, so its areas have no such edge.

Example:
    >>> from kicad_skill.domain.pcb.polygon import Box
    >>> board = '''(kicad_pcb (gr_rect (start 0 0) (end 30 20) (layer "Edge.Cuts"))
    ...   (footprint "X" (layer "F.Cu") (at 10 10) (property "Reference" "R1" (at 0 0) (layer "F.Fab"))
    ...     (fp_rect (start -1 -1) (end 1 1) (layer "F.CrtYd"))
    ...     (pad "1" smd rect (at -0.5 0) (size 0.5 0.5) (layers "F.Cu") (net "A"))
    ...     (pad "2" smd rect (at 0.5 0) (size 0.5 0.5) (layers "F.Cu") (net "A"))))'''
    >>> cut = cut_out(board, members=["R1"], area=[Box(8, 8, 12, 12).polygon()], grounds=())
    >>> cut.nets, "gr_rect" in cut.text, cut.text.count('(layer "Edge.Cuts")')
    (('A',), False, 1)
"""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.copper_lock import item_id
from kicad_skill.domain.pcb.geometry import EDGE_LAYER, edge_drawings, read_board
from kicad_skill.domain.pcb.polygon import (
    Box,
    Point,
    flatten_arc,
    point_polygon_distance,
    polygon_inside,
    polygons_intersect,
    segment_distance,
)
from kicad_skill.domain.pcb.zones import insert_items, item_cut
from kicad_skill.domain.routing.copper import board_span
from kicad_skill.domain.text_splice import TextEdit, splice

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator, Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry, FootprintView, TrackView
    from kicad_skill.domain.pcb.polygon import Polygon
    from kicad_skill.domain.sexpr import Span

__all__ = ["CutOut", "CutOutError", "block_nets", "cut_out"]

_BOARD_SHAPES = frozenset({"gr_line", "gr_rect", "gr_arc", "gr_circle", "gr_poly", "gr_curve"})
_FOOTPRINT_SHAPES = frozenset({"fp_line", "fp_rect", "fp_arc", "fp_circle", "fp_poly", "fp_curve"})
_UUIDS = uuid.UUID("2b9e4f0a-6c1d-4e8b-9a3f-7d5c1e0b2a64")
_BLANKS = " \t\r\n"
#: How finely an arc's centre line is flattened to measure its distance from the area, mm.
_ARC_SAGITTA = 0.002
#: How far apart the points of the area's edge are that must lie outside every hole, mm: the pitch the area is found on.
_EDGE_STEP = 0.1
#: How deep in a hole such a point lies when the edge runs through it and does not only touch it, mm.
_IN_HOLE = 1e-4


class CutOutError(ValueError):
    """The block cannot be cut out: a part is missing, or a kept one's Edge.Cuts drawing can be no hole of it."""


@dataclass(frozen=True)
class CutOut:
    """A block's cut-out and what it carries.

    Attributes:
        text: the cut-out board.
        nets: the nets it routes: two pads or more among the block's footprints, grounds left out; sorted.
        obstacles: the other footprints it carries, their pads off every net, in board order.
        copper: the ids of the tracks, arcs and vias it carries as obstacles, in board order.
        zones: how many ground pours and keep-outs it carries.
    """

    text: str
    nets: tuple[str, ...]
    obstacles: tuple[str, ...]
    copper: tuple[str, ...]
    zones: int


def _child(item: Span, head: str) -> Span | None:
    return next((c for c in item.items if c.is_list and c.head == head), None)


def _on_edge_cuts(item: Span) -> bool:
    layer = _child(item, "layer")
    return layer is not None and len(layer.items) > 1 and layer.items[1].text == EDGE_LAYER


def _without_net(text: str, item: Span) -> Iterator[TextEdit]:
    """Take away every ``(net ...)`` child of ``item`` with the blanks before it."""
    for child in item.items:
        if child.is_list and child.head == "net":
            start = child.start
            while start > 0 and text[start - 1] in _BLANKS:
                start -= 1
            yield TextEdit(start, child.end)


def _meets(polygons: Sequence[Polygon], area: Sequence[Polygon]) -> bool:
    return any(polygons_intersect(polygon, piece) for polygon in polygons for piece in area)


def _track_meets(track: TrackView, area: Sequence[Polygon]) -> bool:
    """The track's centre line enters a piece or comes within half its width of one."""
    points, half = track.points, track.width / 2
    if track.mid is not None:
        points = flatten_arc(track.start, track.mid, track.end, sagitta=_ARC_SAGITTA)
    box = Box.around(points)
    reach = Box(box.x0 - half, box.y0 - half, box.x1 + half, box.y1 + half)
    return any(
        piece.contains(points[0])
        or any(segment_distance(a, b, c, d) <= half for a, b in pairwise(points) for c, d in piece.edges())
        for piece in area
        if piece.box.overlaps(reach)
    )


def _runs_through(outline: Polygon, hole: Polygon) -> bool:
    """The edge of the area's piece ``outline`` runs through ``hole``, not only along it."""
    if not outline.box.overlaps(hole.box):
        return False
    for a, b in outline.edges():
        steps = max(1, round(math.dist((a.x, a.y), (b.x, b.y)) / _EDGE_STEP))
        for i in range(steps):
            point = Point(a.x + (b.x - a.x) * i / steps, a.y + (b.y - a.y) * i / steps)
            if hole.contains(point) and all(segment_distance(point, point, c, d) > _IN_HOLE for c, d in hole.edges()):
                return True
    return False


def _outline_item(outline: Polygon) -> str:
    points = " ".join(f"(xy {point.x:.4f} {point.y:.4f})" for point in outline.points)
    name = uuid.uuid5(_UUIDS, points)
    return (
        f"\t(gr_poly (pts {points}) (stroke (width 0.05) (type solid)) (fill no) "
        f'(layer "{EDGE_LAYER}") (uuid "{name}"))\n'
    )


@dataclass
class _Cutting:
    """The edits a cut-out is made of, and what it carries, gathered item by item."""

    text: str
    board: BoardGeometry
    area: Sequence[Polygon]
    grounds: Collection[str]
    edits: list[TextEdit]
    obstacles: list[str]
    copper: list[str]
    zones: int = 0

    def drop(self, item: Span) -> None:
        self.edits.append(item_cut(self.text, item))

    def footprint(self, item: Span, fp: FootprintView, *, member: bool) -> None:
        if not member and not _meets(fp.courtyards, self.area):
            self.drop(item)
            return
        self._take_off_edge_drawings(item, fp.reference)
        if not member:
            self.obstacles.append(fp.reference)
            for pad in (child for child in item.items if child.is_list and child.head == "pad"):
                self.edits.extend(_without_net(self.text, pad))

    def _take_off_edge_drawings(self, item: Span, reference: str) -> None:
        """Drop what the kept part ``item`` draws on Edge.Cuts: the holes among the board's cut-outs stand for it.

        Raises:
            CutOutError: the drawing closes no outline, or the area's edge runs through a hole of it.
        """
        drawn = [child for child in item.items if child.is_list and child.head in _FOOTPRINT_SHAPES]
        drawn = [child for child in drawn if _on_edge_cuts(child)]
        if not drawn:
            return
        pieces = edge_drawings(item)
        points = {point for piece in pieces for point in piece.points}
        if len(pieces) < len(drawn) or any(points.intersection(line) for line in self.board.open_outline):
            raise CutOutError(
                f"{reference} draws a line on {EDGE_LAYER} that closes no hole, so the cut-out cannot carry it; "
                "close it in the footprint, or draw it on another layer"
            )
        holes = [hole for hole in self.board.cutouts if points.intersection(hole.points)]
        if any(_runs_through(piece, hole) for piece in self.area for hole in holes):
            raise CutOutError(
                f"{reference} draws a hole on {EDGE_LAYER} that the edge of the area runs through; "
                "choose a margin that takes the whole hole in or leaves it out, or move the part"
            )
        for child in drawn:
            self.drop(child)

    def carried(self, item: Span, *, net: str, ident: str, reaches: bool) -> None:
        if not reaches:
            self.drop(item)
            return
        self.copper.append(ident)
        if net not in self.grounds:
            self.edits.extend(_without_net(self.text, item))


def block_nets(board: BoardGeometry, members: Collection[str], grounds: Collection[str]) -> tuple[str, ...]:
    """The nets a cut-out of the parts ``members`` routes: two pads or more among them, ``grounds`` left out; sorted."""
    pads: dict[str, int] = {}
    for fp in board.footprints:
        if fp.reference in members:
            for pad in fp.pads:
                if pad.net and pad.net not in grounds:
                    pads[pad.net] = pads.get(pad.net, 0) + 1
    return tuple(sorted(net for net, count in pads.items() if count > 1))


def cut_out(text: str, *, members: Collection[str], area: Sequence[Polygon], grounds: Collection[str]) -> CutOut:
    """The cut-out of the block made of the parts ``members``, its outline ``area`` (see the module text).

    Args:
        text: the full board.
        members: the references of the block's parts.
        area: the block's area, one polygon per piece.
        grounds: the board's ground nets.

    Raises:
        BoardFileError: the text is not a whole board.
        BoardGeometryError: a number in the board text is not one.
        CutOutError: a member is not on the board, or a kept footprint's Edge.Cuts drawing cannot be carried.
    """
    board = read_board(text)
    missing = sorted(set(members) - {fp.reference for fp in board.footprints})
    if missing:
        raise CutOutError(f"the board has no part {', '.join(missing)}")
    cutting = _Cutting(text=text, board=board, area=area, grounds=grounds, edits=[], obstacles=[], copper=[])
    footprints, zones = iter(board.footprints), iter(board.zones)
    tracks, vias = iter(board.tracks), iter(board.vias)
    for item in board_span(text).items:
        if not item.is_list:
            continue
        if (item.head in _BOARD_SHAPES and _on_edge_cuts(item)) or item.head == "group":
            cutting.drop(item)
        elif item.head == "footprint":
            fp = next(footprints)
            cutting.footprint(item, fp, member=fp.reference in members)
        elif item.head == "zone":
            zone = next(zones)
            kept = (zone.is_keepout or zone.net in grounds) and _meets(zone.polygons, area)
            cutting.zones += kept
            if not kept:
                cutting.drop(item)
        elif item.head in ("segment", "arc"):
            track = next(tracks)
            cutting.carried(item, net=track.net, ident=item_id(item), reaches=_track_meets(track, area))
        elif item.head == "via":
            via = next(vias)
            near = any(point_polygon_distance(via.position, piece) <= via.size / 2 for piece in area)
            cutting.carried(item, net=via.net, ident=item_id(item), reaches=near)
    holes = [hole for hole in board.cutouts if any(polygon_inside(hole, piece) for piece in area)]
    cut = insert_items(splice(text, cutting.edits), [_outline_item(outline) for outline in (*area, *holes)])
    return CutOut(
        text=cut,
        nets=block_nets(board, members, grounds),
        obstacles=tuple(cutting.obstacles),
        copper=tuple(cutting.copper),
        zones=cutting.zones,
    )
