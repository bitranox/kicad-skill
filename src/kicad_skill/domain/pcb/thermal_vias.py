"""The thermal vias of heat parts across router runs: which stand, which a run took away, and laying those again.

``route.py`` ends every run by deleting the copper of any net that reaches no pad and no zone of its net, and its undo
deletes the vias of the nets it undoes. A thermal via beside the tab pad reaches nothing until its cooling zone is on
the board, and the vias of a tab the router undoes go in any case. So every command that runs the router over them lays
what a run took again right after that run (:func:`with_thermal_vias`), before the next one could use the place. The
sweep is the last thing a run does and an undo lays nothing, so nothing else got there. Only a rip-up inside a run frees
a place earlier: of a net ``--rip-existing`` names, or of a small one (at most 30 tracks and 6 vias, no zone) that the
router routes again or restores. A thermal via that has no room beside copper another net put there is not laid. The
vias are not locked instead: the router rips and undoes no part of a net that holds a locked via, so
the tab's own net could not be routed anew.

:func:`with_vias_of` does the same for the ground vias that wait for a pour taken off the board for the time of the
runs. A deletion of real leftovers stays the router's: once the pours lie, nothing here is laid again.
"""

from __future__ import annotations

from math import hypot
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.block_copper import loose_ground_vias
from kicad_skill.domain.pcb.cooling import via_items, vias_not_standing, without_standing_vias
from kicad_skill.domain.pcb.cooling_room import with_room
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.zones import insert_items
from kicad_skill.domain.routing.copper import board_span
from kicad_skill.domain.routing.raw_names import with_raw_nets

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Sequence

    from kicad_skill.domain.pcb.cooling import Cooling
    from kicad_skill.domain.pcb.geometry import ViaView
    from kicad_skill.domain.pcb.net_clearances import NetClearances

__all__ = ["loose_vias_of", "standing_vias", "with_thermal_vias", "with_vias_of"]

_COPPER = frozenset({"segment", "arc", "via"})
_SAME_PLACE = 1e-3  # mm: the router writes a coordinate to fewer digits than KiCad


def standing_vias(cooling: Cooling, vias: Iterable[ViaView]) -> int:
    """How many thermal vias of ``cooling`` stand among ``vias``; a via of the tab's net that overlaps one is it."""
    return len(cooling.vias) - len(vias_not_standing(cooling, vias))


def with_thermal_vias(text: str, coolings: Sequence[Cooling], clearances: NetClearances) -> str:
    """The board ``text`` with every thermal via of ``coolings`` that has room: those that do not stand on it are laid.

    One that would come too close to copper of another net is left out (:mod:`~kicad_skill.domain.pcb.cooling_room`),
    and so is one whose hole would come nearer to another hole than the board's rule allows.
    """
    if not any(cooling.vias for cooling in coolings):
        return text
    board = read_board(text)
    lines = via_items(with_room(board, without_standing_vias(coolings, board.vias), clearances))
    return insert_items(text, with_raw_nets(lines, text)) if lines else text


def loose_vias_of(text: str, nets: Collection[str]) -> tuple[tuple[ViaView, str], ...]:
    """The loose ground vias of the board ``text`` on ``nets``, each with its item line.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    loose = [via for via in loose_ground_vias(text) if via.view.net in nets] if nets else []
    if not loose:
        return ()
    copper = [item for item in board_span(text).items if item.is_list and item.head in _COPPER]
    return tuple((via.view, f"\t{text[copper[via.index].start : copper[via.index].end]}\n") for via in loose)


def with_vias_of(text: str, vias: Sequence[tuple[ViaView, str]]) -> str:
    """The board ``text`` with those of ``vias`` (:func:`loose_vias_of` an earlier state of it) put back it lacks."""
    if not vias:
        return text
    standing = read_board(text).vias
    lines = [line for via, line in vias if not any(_same_via(via, other) for other in standing)]
    return insert_items(text, lines) if lines else text


def _same_via(one: ViaView, other: ViaView) -> bool:
    apart = hypot(one.position.x - other.position.x, one.position.y - other.position.y)
    return one.net == other.net and apart < _SAME_PLACE
