"""The thermal vias of a heat part on a block's cut-out, once the block is routed and before KiCad judges it.

While the block is routed the vias are obstacles on no net (:mod:`~kicad_skill.domain.pcb.cut_out`). Left so, the
cooling copper's fill keeps clear of each of them, and where they stand close it falls apart and the tab's net reads
as open, although on the full board the same vias join that copper. So they come off and go back on the tab's net.
"""

from __future__ import annotations

from dataclasses import replace
from math import hypot
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.polygon import point_segment_distance
from kicad_skill.domain.pcb.zones import cut_items
from kicad_skill.domain.routing.copper import board_span

if TYPE_CHECKING:
    from collections.abc import Sequence

    from kicad_skill.domain.pcb.cooling import Cooling
    from kicad_skill.domain.pcb.polygon import Point, Polygon

__all__ = ["netless_vias_off", "vias_within"]

_SAME_PLACE = 1e-3  # two vias nearer than this are one, however a program rounded its position


def _between(first: Point, second: Point) -> float:
    return hypot(first.x - second.x, first.y - second.y)


def netless_vias_off(text: str, coolings: Sequence[Cooling]) -> tuple[str, tuple[Cooling, ...]]:
    """The board text without the thermal vias of ``coolings`` that stand on it on no net, and just those vias.

    A block's cut-out carries them so, as obstacles for the router (:mod:`~kicad_skill.domain.pcb.cut_out`); the
    cooling copper would keep clear of them, where on the real board they join its layers.
    """
    items = [item for item in board_span(text).items if item.is_list and item.head == "via"]
    bare = [(item, via.position) for item, via in zip(items, read_board(text).vias, strict=True) if not via.net]
    found = [
        replace(c, vias=tuple(p for p in c.vias if any(_between(p, at) < _SAME_PLACE for _, at in bare)))
        for c in coolings
    ]
    places = [point for cooling in found for point in cooling.vias]
    off = [item for item, at in bare if any(_between(point, at) < _SAME_PLACE for point in places)]
    return cut_items(text, off), tuple(found)


def vias_within(coolings: Sequence[Cooling], area: Sequence[Polygon], gap: float) -> tuple[Cooling, ...]:
    """``coolings`` with only the thermal vias whose copper lies inside a piece of ``area``, ``gap`` from its edge."""

    def inside(point: Point, piece: Polygon, room: float) -> bool:
        return piece.contains(point) and all(point_segment_distance(point, a, b) >= room for a, b in piece.edges())

    return tuple(
        replace(c, vias=tuple(p for p in c.vias if any(inside(p, one, c.rules.via_size / 2 + gap) for one in area)))
        for c in coolings
    )
