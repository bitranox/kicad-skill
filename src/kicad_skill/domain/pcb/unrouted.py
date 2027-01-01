"""A placed board without its routing, for a command that moves its parts: no part then lands on old copper.

Every track, arc and via goes, ground copper and locked copper too. Two kinds of via stay, and hold their place against
the parts that move: the thermal vias of a heat part, which the caller leaves where it stands, and the ground vias the
user locked. Which vias are thermal is read off the board before anything goes: where a tab is on no ground, the tracks
tell the router's via in the cooling box from a thermal one.

**Teardrops** are zones, but KiCad drew them round the end of a track, and no track is left, so they go too. Every other
zone stays as written: pours, cooling zones and keep-outs. The pours keep the gaps they were filled with until KiCad
fills them again.

**Groups** stay, each without what went, down to none. The group of a routed block keeps its parts, and without copper
it is no routed block any more: its parts move as any others do. A locked ground via it holds stays on the board and in
the group. A command that must not take a block apart refuses the board before it asks for this one.

Example:
    >>> track = '(segment (start 0 0) (end 5 0) (width 0.25) (layer "F.Cu") (net "GND") (uuid "s1"))'
    >>> held = '(via (at 5 0) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (locked yes) (net "GND") (uuid "v1"))'
    >>> bare = without_routing(f'(kicad_pcb {track} {held} (group "mine" (uuid "g1") (members "s1" "v1")))', ())
    >>> bare.text == f'(kicad_pcb{held} (group "mine" (uuid "g1") (members "v1")))'
    True
    >>> bare.taken
    (TakenNet(net='GND', tracks=1, vias=0, teardrops=0),)
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.block_copper import locked_ground_vias, loose_ground_vias, without_items
from kicad_skill.domain.pcb.board_groups import cut_members
from kicad_skill.domain.pcb.copper_lock import CopperKind, copper_items, item_id
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.laid_cooling import standing_cooling, thermal_via_owners
from kicad_skill.domain.pcb.zones import item_cut
from kicad_skill.domain.routing.copper import board_span
from kicad_skill.domain.sexpr import unescape_string
from kicad_skill.domain.text_splice import splice

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Sequence

    from kicad_skill.domain.pcb.cooling import Cooling
    from kicad_skill.domain.pcb.copper_lock import CopperItem

__all__ = ["TakenNet", "UnroutedBoard", "with_vias", "without_routing"]


@dataclass(frozen=True)
class TakenNet:
    """What was taken of one net.

    Attributes:
        net: its name as KiCad shows it; ``""`` for copper on no net.
        tracks: how many tracks, arcs counted.
        vias: how many vias.
        teardrops: how many teardrops.
    """

    net: str
    tracks: int
    vias: int
    teardrops: int = 0


@dataclass(frozen=True)
class UnroutedBoard:
    """A board without its routing.

    Attributes:
        text: the board. Its zones are not filled anew.
        taken: what was taken off it, by the name of the net; a net that lost nothing is left out.
    """

    text: str
    taken: tuple[TakenNet, ...]


def without_routing(text: str, coolings: Sequence[Cooling], *, keep_vias_of: Collection[str] = ()) -> UnroutedBoard:
    """The board ``text`` without its tracks, arcs, vias and teardrops, but for the vias that hold their place.

    Args:
        text: the ``.kicad_pcb`` text.
        coolings: the cooling copper of the heat parts, as ``cooling_layout`` lays it out where they stand. One whose
            zones and keep-out are not on the board has no thermal via there.
        keep_vias_of: the ground nets whose free vias stay as well, as KiCad shows their names, because nobody will lay
            new ones. Where the parts will stand is not known here: once they moved, the caller takes off those in
            their way (:func:`~kicad_skill.domain.pcb.copper_fit.vias_in_the_way`).

    Raises:
        BoardFileError: the text is not a whole board.
        BoardGeometryError: a number in it is not one.
    """
    free = loose_ground_vias(text) if keep_vias_of else ()
    stay = {
        *thermal_via_owners(text, standing_cooling(text, coolings)),
        *(via.index for via in locked_ground_vias(text)),
        *(via.index for via in free if via.view.net in keep_vias_of),
    }
    gone = {index: item for index, item in enumerate(copper_items(text)) if index not in stay}
    bare, teardrops = _without_teardrops(without_items(text, gone.keys()))
    return UnroutedBoard(bare, _by_net(gone.values(), teardrops))


def with_vias(taken: Iterable[TakenNet], nets: Iterable[str]) -> tuple[TakenNet, ...]:
    """``taken`` and one via more of each net in ``nets``, named as often as it lost one, sorted by net.

    Example:
        >>> with_vias((TakenNet("A", tracks=1, vias=3),), ("GND", "A", "GND"))
        (TakenNet(net='A', tracks=1, vias=4, teardrops=0), TakenNet(net='GND', tracks=0, vias=2, teardrops=0))
    """
    of_net = {one.net: one for one in taken}
    for net, vias in Counter(nets).items():
        had = of_net.get(net, TakenNet(net, tracks=0, vias=0))
        of_net[net] = replace(had, vias=had.vias + vias)
    return tuple(of_net[net] for net in sorted(of_net))


def _without_teardrops(text: str) -> tuple[str, tuple[str, ...]]:
    """The board ``text`` without its teardrops, in no group either, and the net of each."""
    views = read_board(text).zones
    if not any(view.is_teardrop for view in views):
        return text, ()
    items = [item for item in board_span(text).items if item.is_list]
    zones = zip((item for item in items if item.head == "zone"), views, strict=True)
    drops = [(item, view.net) for item, view in zones if view.is_teardrop]
    ids = {item_id(item) for item, _ in drops}
    edits = [item_cut(text, item) for item, _ in drops]
    for group in (item for item in items if item.head == "group"):
        edits += cut_members(text, group, ids)
    return splice(text, edits), tuple(net for _, net in drops)


def _by_net(copper: Iterable[CopperItem], teardrops: Iterable[str]) -> tuple[TakenNet, ...]:
    tracks, vias, drops = Counter[str](), Counter[str](), Counter(teardrops)
    for item in copper:
        (vias if item.kind is CopperKind.VIA else tracks)[unescape_string(item.net)] += 1
    return tuple(TakenNet(net, tracks[net], vias[net], drops[net]) for net in sorted({*tracks, *vias, *drops}))
