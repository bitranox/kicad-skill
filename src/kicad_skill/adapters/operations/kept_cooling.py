"""The cooling copper of heat parts on a board whose nets are undone and routed again, and what of it is short.

``route``'s re-route has no roles: a heat part is one ``route all`` laid cooling copper for, known by the name of its
zones. An undo of the tab's net takes the thermal vias with it, and a part that was moved with ``board move`` has its
cooling copper at the place it left. :func:`rerouted_cooling` says what to lay before the runs and what to keep up
across them.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from kicad_skill.adapters.operations.ground_repair import with_cooling_areas
from kicad_skill.adapters.operations.results import Skipped
from kicad_skill.domain.pcb.cooling import (
    cooling_layout,
    cooling_zones,
    keepout_layers,
    laid_places,
    vias_not_standing,
    without_standing_vias,
)
from kicad_skill.domain.pcb.cooling_room import crossed_layers, with_open_keepouts, with_room
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.laid_cooling import heat_parts, outdated, standing_cooling, without_outdated_cooling
from kicad_skill.domain.pcb.thermal_vias import with_thermal_vias
from kicad_skill.domain.pcb.zones import insert_items
from kicad_skill.domain.routing.raw_names import with_raw_nets

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence

    from kicad_skill.domain.pcb.cooling import Cooling, CoolingRules
    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.net_clearances import NetClearances

__all__ = ["ReroutedCooling", "cooled_anew", "cooling_shortfalls", "rerouted_cooling"]


def cooling_shortfalls(text: str, coolings: Sequence[Cooling], clearances: NetClearances) -> tuple[Skipped, ...]:
    """An entry for each of ``coolings`` whose copper on the board ``text`` falls short of what was laid out for it.

    That is a thermal via that is missing, those without room beside other copper counted apart, or a keep-out that
    was left off a layer because a track lies in it.
    """
    if not coolings:
        return ()
    board = read_board(text)
    found = [
        (cooling, _missing_vias(board, cooling, clearances), _open_keepout(board, text, cooling))
        for cooling in coolings
    ]
    return tuple(
        Skipped(what=f"cooling {cooling.reference}", reason="; ".join(filter(None, (vias, keepout))))
        for cooling, vias, keepout in found
        if vias or keepout
    )


def _missing_vias(board: BoardGeometry, cooling: Cooling, clearances: NetClearances) -> str:
    """How many thermal vias are missing and how many of them had no room; ``""`` when all stand."""
    missing = replace(cooling, vias=vias_not_standing(cooling, board.vias))
    if not missing.vias:
        return ""
    planned = len(cooling.vias)
    says = f"{planned - len(missing.vias)} of the {planned} thermal vias laid out for it are on the board"
    crowded = len(missing.vias) - len(_with_room(board, missing, clearances).vias)
    return f"{says}; {crowded} had no room beside tracks or vias that stay" if crowded else says


def _with_room(board: BoardGeometry, cooling: Cooling, clearances: NetClearances) -> Cooling:
    """``cooling`` with those thermal vias only that could be laid on ``board``."""
    return with_room(board, without_standing_vias([cooling], board.vias), clearances)[0]


def _open_keepout(board: BoardGeometry, text: str, cooling: Cooling) -> str:
    """The layers its keep-out was left off because a track lies in it; ``""`` for none."""
    off = [layer for layer in crossed_layers(board, cooling) if layer not in keepout_layers(text, cooling)]
    return f"its keep-out is left off {' and '.join(off)}, where a track lies in it" if off else ""


@dataclass(frozen=True)
class ReroutedCooling:
    """The cooling copper of a board that is routed again.

    Attributes:
        text: the board for the first run, the cooling copper of the moved parts laid where they stand.
        clearances: how far apart the board's project wants copper of two nets.
        coolings: each heat part's cooling copper with the thermal vias it has to keep.
        moved: whether some was laid anew; the zones are unfilled or filled for the old place then.
        left: the nets of thermal vias that stay at the old place of such a part because the user locked them.
    """

    text: str
    clearances: NetClearances
    coolings: tuple[Cooling, ...] = ()
    moved: bool = False
    left: tuple[str, ...] = ()

    def after_run(self, text: str) -> str:
        """The board ``text`` as a run left it, with the thermal vias that run took away."""
        return with_thermal_vias(text, self.coolings, self.clearances)

    def finished(self, text: str) -> str:
        """The board ``text`` after the last run, the keep-outs laid anew open where a track lies in them."""
        return with_open_keepouts(text, self.coolings) if self.moved else text

    def shortfalls(self, text: str) -> tuple[Skipped, ...]:
        """What is missing of that cooling copper on the finished board ``text``."""
        return cooling_shortfalls(text, self.coolings, self.clearances)


def rerouted_cooling(
    text: str, parts: Collection[str], clearances: NetClearances, rules: CoolingRules
) -> ReroutedCooling:
    """The cooling copper of the board ``text`` for a re-route of ``parts``.

    A heat part among ``parts`` whose cooling copper is not what its place asks for
    (:func:`~kicad_skill.domain.pcb.laid_cooling.outdated`) gets it anew, as a move with ``board apply-moves`` lays it.
    Every other heat part keeps the thermal vias it has. ``rules`` are those the board's project asks for.
    """
    if not laid_places(text):
        return ReroutedCooling(text, clearances)
    board = read_board(text)
    laid = cooling_layout(board, heat_parts(text, board), rules)
    anew = outdated(text, [c for c in laid if c.reference in parts])
    stay = standing_cooling(text, [c for c in laid if c not in anew])
    if not anew:
        return ReroutedCooling(text, clearances, stay)
    bare = without_outdated_cooling(text, anew)
    cooled = _laid(bare.text, anew, clearances)
    return ReroutedCooling(cooled, clearances, (*anew, *stay), moved=True, left=bare.locked_nets)


def cooled_anew(text: str, parts: Collection[str], clearances: NetClearances, rules: CoolingRules) -> ReroutedCooling:
    """The board ``text`` with the cooling copper of ``parts``, which it lacks, laid where they stand, no run following.

    For a moved heat part whose cooling copper went with the move when the run that would have laid it failed.
    """
    anew = cooling_layout(read_board(text), parts, rules)
    return ReroutedCooling(_laid(text, anew, clearances), clearances, anew, moved=True)


def _laid(text: str, coolings: Sequence[Cooling], clearances: NetClearances) -> str:
    """The board with the whole cooling copper of ``coolings``, no thermal via where one stands; the zones unfilled."""
    beside = without_standing_vias(coolings, read_board(text).vias)
    cooled = with_cooling_areas(text, beside, clearances)
    return insert_items(cooled, with_raw_nets(cooling_zones(beside), cooled))
