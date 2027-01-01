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
edge whose spokes KiCad starved), never less, so a pad it reports is one KiCad leaves apart too.

:func:`cut_off_places`, :func:`joined_pads`, which says which pads of any net are joined with each other, and
:func:`joined_copper`, which says it of its vias and tracks too, read every copper layer, a via joining the layers it
spans. :func:`cut_off_pads` reads the two outer ones and takes each via for a
through one: the placement commands make room beside a pad there. :func:`unpoured_places` names the pads no fill
reaches at all.

Example:
    >>> cut_off_pads("(kicad_pcb)", "GND")
    ()
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from itertools import pairwise
from math import hypot, inf
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.fill_pieces import CELL, FillPiece, Groups
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.polygon import Point, Polygon, polygons_intersect, regular_polygon
from kicad_skill.domain.pcb.zones import COPPER_LAYERS, PourRules, net_fills, pieces_abut

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.pads import PadView

__all__ = [
    "BoardPad",
    "JoinedCopper",
    "cut_off_pads",
    "cut_off_places",
    "joined_copper",
    "joined_pads",
    "parted_places",
    "unpoured_places",
]

#: How far past a pad's or via's copper a piece's edge may lie and still be joined to it: the relief gap, and a
#: little for the fill's own rounding.
_GAP = PourRules().thermal_gap + CELL / 10
#: Every copper layer a board can have, from the front down.
_EVERY_LAYER = ("F.Cu", *(f"In{number}.Cu" for number in range(1, 31)), "B.Cu")
#: Sides of the polygon a via's copper is drawn with.
_VIA_SIDES = 12


@dataclass(frozen=True)
class BoardPad:
    """One pad by its part, its number and where it lies: a part may have several pads of one number."""

    reference: str
    number: str
    at: Point

    @property
    def name(self) -> str:
        """The pad as reports write it: ``U2.4``."""
        return f"{self.reference}.{self.number}"


@dataclass(frozen=True)
class JoinedCopper:
    """The groups the copper of one net is joined in, by number: one for each of its pads, vias and tracks.

    Each is in the order :func:`~kicad_skill.domain.pcb.geometry.read_board` has them, those of other nets left out.
    """

    pads: tuple[int, ...]
    vias: tuple[int, ...]
    tracks: tuple[int, ...]


@dataclass(frozen=True)
class _Copper:
    """One item of the net that is not a fill piece: its layers, its copper outline, and the pad it is, if one."""

    layers: frozenset[str]
    outline: Polygon
    centre: Point
    radius: float
    pad: BoardPad | None = None


def _on(layers: Sequence[str], stack: Sequence[str]) -> frozenset[str]:
    """Those of ``stack`` a pad on ``layers`` has copper on."""
    if "*.Cu" in layers:
        return frozenset(stack)
    named = {*layers, *(COPPER_LAYERS if "F&B.Cu" in layers else ())}
    return frozenset(layer for layer in stack if layer in named)


def _spanned(layers: Sequence[str], stack: Sequence[str]) -> frozenset[str]:
    """Those of ``stack`` a via between ``layers`` joins; all of them when it names no two of the stack."""
    at = [stack.index(layer) for layer in layers if layer in stack]
    return frozenset(stack[min(at) : max(at) + 1]) if len(at) > 1 else frozenset(stack)


def _pad(reference: str, pad: PadView, stack: Sequence[str]) -> _Copper:
    place = BoardPad(reference, pad.number, pad.centre)
    return _Copper(_on(pad.layers, stack), pad.outline, pad.centre, max(pad.size) / 2, place)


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


def _net_pads(board: BoardGeometry, net: str) -> list[tuple[str, PadView]]:
    """The pads of ``net`` with their parts' references, in board order."""
    return [(part.reference, pad) for part in board.footprints for pad in part.pads if pad.net == net]


def _items(board: BoardGeometry, net: str, stack: Sequence[str]) -> list[_Copper]:
    items = [_pad(reference, pad, stack) for reference, pad in _net_pads(board, net)]
    for via in board.vias:
        if via.net == net:
            outline = regular_polygon(via.position, via.size / 2, _VIA_SIDES)
            items.append(_Copper(_spanned(via.layers, stack), outline, via.position, via.size / 2))
    for track in board.tracks:
        if track.net != net or track.layer not in stack:
            continue
        for a, b in pairwise(track.points):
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
    """The pads (reference, number) of ``net`` that its copper on the outer layers does not join to its main copper.

    Args:
        text: the board's ``.kicad_pcb`` text, its zones filled.
        net: the net to judge.

    Returns:
        The cut-off pads in board order; empty when the net has no fill there or every pad is joined.
    """
    return tuple((pad.reference, pad.number) for pad in _cut_off(text, net, COPPER_LAYERS))


def cut_off_places(text: str, net: str) -> tuple[BoardPad, ...]:
    """The pads of ``net`` its copper on every layer does not join to its main copper, each with where it lies.

    Empty when the net has no fill on any layer: a caller that must tell that from joined asks :func:`net_fills`.
    """
    return _cut_off(text, net, _EVERY_LAYER)


def unpoured_places(text: str, net: str) -> tuple[BoardPad, ...]:
    """The pads of ``net`` that none of its fills joins, directly or by a pad or via, whatever its tracks do.

    A pad on a piece of fill of its own is none of them: the pour reaches it, and is itself in pieces.
    """
    pieces = _fill_pieces(text, net, _EVERY_LAYER)
    items = _items(replace(read_board(text), tracks=()), net, _EVERY_LAYER)
    groups = _joined(pieces, items)
    poured = {groups.find(i) for i in range(len(pieces))}
    return tuple(
        item.pad
        for k, item in enumerate(items, start=len(pieces))
        if item.pad is not None and groups.find(k) not in poured
    )


def joined_copper(board: BoardGeometry, net: str, pieces: Sequence[FillPiece] = ()) -> JoinedCopper:
    """Which pads, vias and tracks of ``net`` are joined with each other, on every copper layer.

    Args:
        board: the board.
        net: the net.
        pieces: the fill of its zones; without it a pour joins nothing.
    """
    items = _items(board, net, _EVERY_LAYER)
    groups = _joined(pieces, items)
    numbers = iter([groups.find(k) for k in range(len(pieces), len(pieces) + len(items))])
    pads = tuple(next(numbers) for _ in _net_pads(board, net))
    vias = tuple(next(numbers) for via in board.vias if via.net == net)
    # the pieces of an arc touch each other, so the first one tells the group of all
    runs = [[next(numbers) for _ in pairwise(track.points)] for track in board.tracks if track.net == net]
    return JoinedCopper(pads, vias, tuple(run[0] for run in runs))


def joined_pads(text: str, nets: Iterable[str]) -> dict[str, dict[BoardPad, int]]:
    """For each of ``nets`` its pads on the filled board ``text``, each with the number of the group it is joined in.

    Every copper layer is read. Two pads have one number when the net's fills, tracks, vias and pads join them.
    """
    asked = list(nets)
    if not asked:
        return {}
    board = read_board(text)
    found: dict[str, dict[BoardPad, int]] = {}
    for net in asked:
        joined = joined_copper(board, net, _fill_pieces(text, net, _EVERY_LAYER))
        places = (BoardPad(reference, pad.number, pad.centre) for reference, pad in _net_pads(board, net))
        found[net] = dict(zip(places, joined.pads, strict=True))
    return found


def parted_places(text: str, net: str, asked: Iterable[Sequence[tuple[str, Point]]]) -> tuple[bool, ...]:
    """For each list of places whether the copper of ``net`` there falls into pieces nothing joins.

    Args:
        text: the board's ``.kicad_pcb`` text, its zones filled.
        net: the net.
        asked: lists of places, each a layer and a point. A place without copper of the net on its layer is
            passed over.
    """
    pieces, items = _fill_pieces(text, net, _EVERY_LAYER), _items(read_board(text), net, _EVERY_LAYER)
    groups = _joined(pieces, items)

    def here(layer: str, at: Point) -> set[int]:
        held = [i for i, piece in enumerate(pieces) if piece.layer == layer and piece.inside(at)]
        held += [
            k for k, item in enumerate(items, start=len(pieces)) if layer in item.layers and item.outline.contains(at)
        ]
        return {groups.find(i) for i in held}

    return tuple(len(set[int]().union(*(here(layer, at) for layer, at in places))) > 1 for places in asked)


def _fill_pieces(text: str, net: str, stack: Sequence[str]) -> list[FillPiece]:
    return [FillPiece(zone, layer, polygon) for zone, layer, polygon in net_fills(text, net) if layer in stack]


def _cut_off(text: str, net: str, stack: Sequence[str]) -> tuple[BoardPad, ...]:
    pieces = _fill_pieces(text, net, stack)
    if not pieces:
        return ()
    items = _items(read_board(text), net, stack)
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
