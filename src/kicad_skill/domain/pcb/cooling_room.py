"""Where the cooling copper of a heat part has room beside copper that stays.

The layout (:func:`~kicad_skill.domain.pcb.cooling.cooling_layout`) keeps clear of pads and of the board's edge, not of
tracks and vias: ``route all`` lays cooling copper before it routes, and the keep-out holds the router off it. On a
board that is routed already a track or via of another net may stand in the box: a part was moved there, a track is
locked, or belongs to a net nobody routes again. None is deleted for the cooling copper. A thermal via that would come
too close to one is left out (:func:`with_room`), and the keep-out, which forbids every track in the box, is left off
a layer on which one lies in it (:func:`with_open_keepouts`): KiCad's DRC would report either as an error.

How close is too close follows from the net classes of the two nets and the hole clearance. The distance between two
holes is not judged here: :func:`~kicad_skill.domain.pcb.cooling.without_standing_vias` keeps it, whatever the nets.
"""

from __future__ import annotations

from dataclasses import replace
from itertools import pairwise
from math import hypot
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.cooling import keepout_items, keepout_layers, without_keepouts
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.polygon import Box, flatten_arc, point_segment_distance, segment_distance
from kicad_skill.domain.pcb.zones import COPPER_LAYERS, insert_items

if TYPE_CHECKING:
    from collections.abc import Sequence

    from kicad_skill.domain.pcb.cooling import Cooling, CoolingRules
    from kicad_skill.domain.pcb.geometry import BoardGeometry, TrackView, ViaView
    from kicad_skill.domain.pcb.net_clearances import NetClearances
    from kicad_skill.domain.pcb.polygon import Point

__all__ = ["crossed_layers", "with_open_keepouts", "with_room"]

_ARC_SAGITTA = 0.002  # mm: how finely an arc is flattened; its copper may reach that far past the lines
_EPSILON = 1e-5  # mm: at exactly the clearance KiCad finds nothing wrong


def with_room(board: BoardGeometry, coolings: Sequence[Cooling], clearances: NetClearances) -> tuple[Cooling, ...]:
    """``coolings`` with those thermal vias only that keep their clearance from the tracks and vias of other nets."""
    return tuple(_with_room(board, cooling, clearances) for cooling in coolings)


def _with_room(board: BoardGeometry, cooling: Cooling, clearances: NetClearances) -> Cooling:
    rules = cooling.rules
    gaps = {
        net: _gap(clearances, rules, cooling.net, net) for net in {item.net for item in (*board.tracks, *board.vias)}
    }
    tracks = [
        track
        for track in board.tracks
        if track.net != cooling.net and _reaches(Box.around(track.points), cooling.box, track.width + gaps[track.net])
    ]
    vias = [via for via in board.vias if via.net != cooling.net]

    def fits(at: Point) -> bool:
        return all(_beside_track(at, track, rules) + _EPSILON >= gaps[track.net] for track in tracks) and all(
            _beside_via(at, via, gaps[via.net], clearances.hole, rules) for via in vias
        )

    return replace(cooling, vias=tuple(at for at in cooling.vias if fits(at)))


def _reaches(copper: Box, box: Box, reach: float) -> bool:
    return Box(copper.x0 - reach, copper.y0 - reach, copper.x1 + reach, copper.y1 + reach).overlaps(box)


def _gap(clearances: NetClearances, rules: CoolingRules, one: str, other: str) -> float:
    """From the copper of a thermal via of net ``one`` to that of ``other``, which must clear the via's hole too."""
    return max(clearances.between(one, other), clearances.hole - (rules.via_size - rules.via_drill) / 2)


def _lines(track: TrackView) -> tuple[tuple[tuple[Point, Point], ...], float]:
    """The centre line of ``track``, and how far its copper reaches from it."""
    if track.mid is None:
        return tuple(pairwise(track.points)), track.width / 2
    points = flatten_arc(track.start, track.mid, track.end, sagitta=_ARC_SAGITTA)
    return tuple(pairwise(points)), track.width / 2 + _ARC_SAGITTA


def _beside_track(at: Point, track: TrackView, rules: CoolingRules) -> float:
    """The room between the copper of a thermal via at ``at`` and that of ``track``."""
    lines, half = _lines(track)
    return min(point_segment_distance(at, a, b) for a, b in lines) - half - rules.via_size / 2


def _beside_via(at: Point, via: ViaView, gap: float, hole: float, rules: CoolingRules) -> bool:
    """A thermal via at ``at`` keeps ``gap`` to the copper of ``via`` and ``hole`` to its hole."""
    apart = hypot(at.x - via.position.x, at.y - via.position.y) - rules.via_size / 2 + _EPSILON
    return apart >= via.size / 2 + gap and apart >= via.drill / 2 + hole


def crossed_layers(board: BoardGeometry, cooling: Cooling) -> tuple[str, ...]:
    """The outer copper layers on which a track of any net, the tab's own too, lies in the box of ``cooling``."""
    on = {track.layer for track in board.tracks if _in_box(track, cooling.box)}
    return tuple(layer for layer in COPPER_LAYERS if layer in on)


def _in_box(track: TrackView, box: Box) -> bool:
    lines, half = _lines(track)
    edges = tuple(box.polygon().edges())
    return any(
        box.contains(a) or min(segment_distance(a, b, *edge) for edge in edges) < half - _EPSILON for a, b in lines
    )


def with_open_keepouts(text: str, coolings: Sequence[Cooling]) -> str:
    """The board ``text`` with the keep-out of each of ``coolings`` left off the layers a track lies in its box on.

    A keep-out that is not on the board is not laid. For the finished board: while the router runs the keep-out stays
    whole, so no further track joins the one that stands there.
    """
    board = read_board(text) if coolings else None
    for cooling in coolings:
        crossed = set(crossed_layers(board, cooling)) if board is not None else set[str]()
        laid = keepout_layers(text, cooling)
        if crossed.intersection(laid):
            layers = [layer for layer in laid if layer not in crossed]
            text = insert_items(without_keepouts(text, [cooling]), keepout_items([cooling], layers))
    return text
