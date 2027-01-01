"""The screw rings a run leaves alone: those on another ground than the ones it was asked for.

A ring does not say which ground it is on, so it is read off the board, for each ring of a group by itself: the nets of
the group's vias within it, else (a board whose vias were taken off) the ground poured round it on both sides. A ring
that has neither belongs to nobody any more, and a run may clear it. So a ring with vias of a net that has no pour any
more is that net's all the same: a run asked for another ground leaves it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.copper_lock import CopperKind, copper_items, item_id
from kicad_skill.domain.pcb.frame import child, xy
from kicad_skill.domain.pcb.ground_lattice import Circle, Pours
from kicad_skill.domain.pcb.owned_groups import members_named
from kicad_skill.domain.pcb.polygon import Point
from kicad_skill.domain.pcb.screw_rings import is_ring_group, is_ring_item
from kicad_skill.domain.routing.copper import board_span

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Iterator

    from kicad_skill.domain.pcb.geometry import BoardGeometry, ViaView
    from kicad_skill.domain.sexpr import Span

__all__ = ["StandingRing", "rings_of_others"]

_ONE_PLACE = 0.02  # the corners of a keep-out are rounded, so its middle is a little off that of its circles, mm


@dataclass(frozen=True)
class StandingRing:
    """A ring that stays as it is.

    Attributes:
        net: the ground it is on.
        circle: how far it reaches: its keep-out, or its opening in the solder mask.
        items: the UUIDs of its vias, circles and keep-outs.
    """

    net: str
    circle: Circle
    items: frozenset[str]

    def is_round(self, hole: Point) -> bool:
        """It is the ring of a hole whose centre is ``hole``."""
        return _apart(self.circle.centre, hole) <= _ONE_PLACE


def rings_of_others(
    text: str, board: BoardGeometry, asked: Collection[str], grounds: Collection[str]
) -> tuple[StandingRing, ...]:
    """The rings on ``text`` that are on none of the nets ``asked`` for (see the module text).

    Args:
        text: the board.
        board: it, read.
        asked: the grounds the run was asked for.
        grounds: every ground of the board that has a pour.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    span = board_span(text)
    held = members_named(span, is_ring_group)
    drawn = [item for item in span.items if item.is_list and item_id(item) in held and is_ring_item(item)]
    vias = _vias(text, board, {item_id(item) for item in drawn})
    pours = Pours([zone for zone in board.zones if zone.polygons], grounds, 0.0)
    found: list[StandingRing] = []
    for circle, shapes in _places(item for item in drawn if item.head != "via"):
        own = {uuid: via.net for uuid, via in vias.items() if _apart(via.position, circle.centre) < circle.radius}
        poured = pours.ground_at(circle.centre)
        nets = set(own.values()) or ({poured} if poured is not None else set[str]())
        if nets and not nets & set(asked):
            found.append(StandingRing(min(nets), circle, frozenset(own) | shapes))
        vias = {uuid: via for uuid, via in vias.items() if uuid not in own}
    # what the user left of a ring whose circles are gone
    loose = ((uuid, via) for uuid, via in vias.items() if via.net not in asked)
    found += (StandingRing(via.net, Circle(via.position, via.size / 2), frozenset({uuid})) for uuid, via in loose)
    return tuple(found)


def _vias(text: str, board: BoardGeometry, among: Collection[str]) -> dict[str, ViaView]:
    items = (item for item in copper_items(text) if item.kind is CopperKind.VIA)
    return {item.uuid: view for item, view in zip(items, board.vias, strict=True) if item.uuid in among}


def _places(shapes: Iterable[Span]) -> Iterator[tuple[Circle, frozenset[str]]]:
    """The circles and keep-outs of the rings, those round one place together, with the widest of them."""
    places: list[tuple[Circle, set[str]]] = []
    for item in shapes:
        circle = _circle(item)
        near = next((k for k, (one, _) in enumerate(places) if _apart(one.centre, circle.centre) <= _ONE_PLACE), None)
        if near is None:
            places.append((circle, {item_id(item)}))
        else:
            one, ids = places[near]
            places[near] = max(one, circle, key=lambda c: c.radius), {*ids, item_id(item)}
    return ((circle, frozenset(ids)) for circle, ids in places)


def _circle(item: Span) -> Circle:
    """Where a mask circle or a keep-out lies and how far it reaches."""
    if item.head == "gr_circle":
        (x, y), (ex, ey) = xy(child(item, "center")) or (0.0, 0.0), xy(child(item, "end")) or (0.0, 0.0)
        return Circle(Point(x, y), math.hypot(ex - x, ey - y))
    outline = child(item, "polygon")
    listed = child(outline, "pts") if outline is not None else None
    corners = [at for one in (listed.items[1:] if listed is not None else ()) if (at := xy(one)) is not None]
    xs, ys = [x for x, _ in corners] or [0.0], [y for _, y in corners] or [0.0]
    wide = max(max(xs) - min(xs), max(ys) - min(ys))
    return Circle(Point((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2), wide / 2)


def _apart(one: Point, other: Point) -> float:
    return math.dist((one.x, one.y), (other.x, other.y))
