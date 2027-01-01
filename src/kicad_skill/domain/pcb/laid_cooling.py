"""The cooling copper an earlier run laid for a heat part, and taking it off where the part no longer stands there.

The zones and the keep-out carry the part's name, the thermal vias carry none. Which vias are the part's follows from
where that copper LIES, which its zones tell, and never from where the part stands now: a part that ``board move``
moved leaves all of it behind. Every command that lays cooling copper anew takes the old off through
:func:`without_laid_cooling`, so they agree on which vias go.

On a board whose cooling zones and keep-out the user deleted nothing tells the old place, and its vias stay there.

The same names tell which parts are heat parts (:func:`heat_parts`), so cooling copper follows a part, or stays with it,
whether the roles name the part or not. What a part that stays has is read off the board too (:func:`standing_cooling`),
not off the layout it would get now: a neighbour that moved changes that, and the copper lies as it did.

Example:
    >>> zone = '(zone (net "GND") (name "kicad_skill:cooling U1") (polygon (pts (xy 0 0) (xy 4 0) (xy 4 4) (xy 0 4))))'
    >>> via = '(via (at {} 2) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "GND"))'
    >>> board = f"(kicad_pcb {zone} {via.format(2)} {via.format(9)})"
    >>> from kicad_skill.domain.pcb.cooling import Cooling
    >>> from kicad_skill.domain.pcb.polygon import Box, Point
    >>> moved = Cooling("U1", "TO-252", "2", "GND", Box(20, 0, 24, 4), (), Point(22, 2))
    >>> without_laid_cooling(board, [moved]).text.count("(via "), without_laid_cooling(board, [moved]).locked
    (1, ())
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.block_copper import touches_track, ungrouped_vias, without_vias
from kicad_skill.domain.pcb.cooling import CoolingRules, cooling_layout, laid_places, without_cooling
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.roles import is_ground_net
from kicad_skill.domain.pcb.thermal_vias import standing_vias

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence

    from kicad_skill.domain.pcb.block_copper import LooseVia
    from kicad_skill.domain.pcb.cooling import Cooling
    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.polygon import Box

__all__ = [
    "BareBoard",
    "cooling_after_moves",
    "heat_parts",
    "outdated",
    "standing_cooling",
    "thermal_via_owners",
    "without_laid_cooling",
    "without_outdated_cooling",
]

_SAME_BOX = 0.01  # mm: a zone's corners are written rounded


@dataclass(frozen=True)
class BareBoard:
    """A board without the cooling copper that lay on it.

    Attributes:
        text: the board.
        locked: the thermal vias that stay at the old place because the user locked them.
    """

    text: str
    locked: tuple[LooseVia, ...] = ()

    @property
    def locked_nets(self) -> tuple[str, ...]:
        """The nets of those vias, by name."""
        return tuple(sorted({via.view.net for via in self.locked}))


def heat_parts(text: str, board: BoardGeometry, named: Collection[str] = ()) -> frozenset[str]:
    """The parts ``named`` heat parts and those cooling copper lies on the board ``text`` for, read as ``board``.

    Copper laid for a part the board no longer has names none.
    """
    present = {footprint.reference for footprint in board.footprints}
    return frozenset(named) | (laid_places(text).keys() & present)


def standing_cooling(text: str, coolings: Sequence[Cooling]) -> tuple[Cooling, ...]:
    """``coolings`` as their copper lies on the board ``text``: its net, its box and the thermal vias that stand there.

    One without cooling copper on the board is left out, and a via the user deleted is not among them. Taken for a
    thermal via is what :func:`without_laid_cooling` takes off with the part, and one a track ends on when it stands
    where the layout has one. On a ground a via of another size than ``route all`` lays is a stitch via.
    """
    lying = laid_places(text)
    laid = [
        replace(c, net=lying[c.reference][0] or c.net, box=lying[c.reference][1])
        for c in coolings
        if c.reference in lying
    ]
    if not laid:
        return ()
    vias = ungrouped_vias(text)
    own = [via for via in _vias_in(text, [(cooling.net, cooling.box) for cooling in laid]) if not _is_stitch(via)]

    def stands(cooling: Cooling, via: LooseVia) -> bool:
        if via.view.net != cooling.net or not cooling.box.contains(via.view.position):
            return False
        return via in own or bool(standing_vias(cooling, [via.view]))

    return tuple(replace(c, vias=tuple(via.view.position for via in vias if stands(c, via))) for c in laid)


def thermal_via_owners(text: str, coolings: Sequence[Cooling]) -> dict[int, str]:
    """The heat part of each thermal via of ``coolings``, which :func:`standing_cooling` read off the board ``text``.

    The keys are the places of the vias among the board's tracks, arcs and vias.
    """
    parts = {(cooling.net, at): cooling.reference for cooling in coolings for at in cooling.vias}
    if not parts:
        return {}
    places = ((via.index, (via.view.net, via.view.position)) for via in ungrouped_vias(text))
    return {index: parts[place] for index, place in places if place in parts}


def cooling_after_moves(
    text: str, board: BoardGeometry, named: Collection[str], *, cooled: Collection[str], rules: CoolingRules
) -> tuple[Cooling, ...]:
    """The cooling copper of every heat part (:func:`heat_parts`) of a board some parts of which have moved.

    That of a part that stayed is as it lies. One of ``cooled``, whose copper went with the move, and one of ``named``
    that never had any get the layout for the place they stand at.

    Args:
        text: the board, the cooling copper of the parts ``cooled`` taken off.
        board: the board as read.
        named: the heat parts the roles name.
        cooled: the moved heat parts.
        rules: how the board's project has cooling copper laid out.
    """
    layouts = cooling_layout(board, heat_parts(text, board, {*named, *cooled}), rules)
    lies = {c.reference: c for c in standing_cooling(text, [c for c in layouts if c.reference not in cooled])}
    return tuple(lies.get(cooling.reference, cooling) for cooling in layouts)


def _is_stitch(via: LooseVia) -> bool:
    return is_ground_net(via.view.net) and via.view.size != CoolingRules().via_size


def without_laid_cooling(text: str, coolings: Sequence[Cooling]) -> BareBoard:
    """The board ``text`` without the cooling copper laid for the parts of ``coolings``, wherever it lies.

    Taken for a thermal via is one of the net of the part's cooling zones with its centre in their box, in no block
    group. On a ground a stitch via there goes with them, and the ground repair sets new ones; on another net a via
    that a track of the net ends on is the user's or the router's, since the keep-out lets no track to a thermal via.
    A locked one stays, and its net is told.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    lying = laid_places(text)
    places = [(lying[c.reference][0] or c.net, lying[c.reference][1]) for c in coolings if c.reference in lying]
    if not places:
        return BareBoard(text)
    vias = _vias_in(text, places)
    bare = without_vias(text, [via for via in vias if not via.locked])
    return BareBoard(without_cooling(bare, coolings), tuple(via for via in vias if via.locked))


def _vias_in(text: str, places: Sequence[tuple[str, Box]]) -> list[LooseVia]:
    inside = [
        via
        for via in ungrouped_vias(text)
        if any(via.view.net == net and box.contains(via.view.position) for net, box in places)
    ]
    if all(is_ground_net(net) for net, _ in places):
        return inside
    tracks = read_board(text).tracks
    return [
        via
        for via in inside
        if is_ground_net(via.view.net)
        or not any(track.net == via.view.net and touches_track(via.view, track) for track in tracks)
    ]


def outdated(text: str, coolings: Sequence[Cooling]) -> tuple[Cooling, ...]:
    """Those of ``coolings`` whose copper on the board ``text`` is not what the place of the part asks for.

    It lies in another box or on another net, or a thermal via is short. The box alone does not tell of a move:
    between two neighbours it stays the same. A part without cooling copper on the board is not among them.
    """
    lying = laid_places(text)
    laid = [cooling for cooling in coolings if cooling.reference in lying]
    vias = read_board(text).vias if laid else ()

    def lies_right(cooling: Cooling) -> bool:
        net, box = lying[cooling.reference]
        return net == cooling.net and _same(box, cooling.box) and standing_vias(cooling, vias) == len(cooling.vias)

    return tuple(cooling for cooling in laid if not lies_right(cooling))


def without_outdated_cooling(text: str, coolings: Sequence[Cooling]) -> BareBoard:
    """:func:`without_laid_cooling` for the :func:`outdated` ones of ``coolings``; of the others the vias stay.

    The zones and the keep-out go for all of them: who asks lays them again. A locked via that lies in the new box as
    well is not told as one at the old place.
    """
    bare = without_laid_cooling(text, outdated(text, coolings))
    away = tuple(via for via in bare.locked if not any(c.box.contains(via.view.position) for c in coolings))
    return BareBoard(without_cooling(bare.text, coolings), away)


def _same(one: Box, other: Box) -> bool:
    sides = zip((one.x0, one.y0, one.x1, one.y1), (other.x0, other.y0, other.x1, other.y1), strict=True)
    return all(abs(a - b) < _SAME_BOX for a, b in sides)
