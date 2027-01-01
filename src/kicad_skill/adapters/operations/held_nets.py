"""The nets whose copper an undo or a re-route has to leave, told before the router starts.

KiCadRoutingTools undoes no part of a net that has a locked track or via, says so in its log, for the first eight
only, and exits 0. A routed block's copper is locked, so an undo of a net a block holds would answer yes and change
nothing. Here such a net is named with the block and the way out: an undo of held nets alone is refused
(:func:`refuse_held`), one that takes in other nets runs on those, the held ones in the outcome's ``skipped``
(:func:`undo_plan`). A re-route leaves a held net out of its undo only and routes it with the others, so a part moved
outside the blocks is joined again. Of the copper the part left behind, the router trims what ends on nothing once
the net is joined, but no locked track and nothing of a net it could not finish; :func:`loose_ends` names what is left.
A net locked outside every block is the user's own lock: it is named and the run stays as asked
(:func:`locked_nets`).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.operations.results import Skipped
from kicad_skill.domain.pcb.block_copper import held_nets, stray_copper
from kicad_skill.domain.pcb.board_groups import remove_options, shown_name
from kicad_skill.domain.pcb.copper_lock import CopperKind, copper_items
from kicad_skill.domain.routing.rules import RouteAction, RouteRequest
from kicad_skill.domain.routing.scope_nets import run_nets, without_nets
from kicad_skill.domain.sexpr import unescape_string

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence

    from kicad_skill.domain.check.report import DrcReport, ReportItem
    from kicad_skill.domain.pcb.block_copper import HeldNet

__all__ = ["UndoPlan", "left_nets", "locked_nets", "loose_ends", "refuse_held", "undo_plan"]

#: KiCad's DRC types for a track, arc or via that ends on nothing.
_LOOSE_ENDS = frozenset({"track_dangling", "via_dangling"})


@dataclass(frozen=True)
class UndoPlan:
    """What the router is given for a request, and the nets whose copper it leaves.

    Attributes:
        runs: the ``route.py`` runs, held nets taken out of each undo.
        skipped: one entry for each net asked for that keeps its copper.
        joined: the held nets a re-route routes without an undo, by the names KiCad shows.
    """

    runs: tuple[tuple[str, ...], ...]
    skipped: tuple[Skipped, ...] = ()
    joined: frozenset[str] = frozenset()


def _holders(net: HeldNet) -> str:
    return f"the routed block{'s' if len(net.blocks) > 1 else ''} {', '.join(map(shown_name, sorted(net.blocks)))}"


def _way_out(nets: Collection[HeldNet], *, aim: str = "to route such a net anew") -> str:
    remove = remove_options(block for net in nets for block in net.blocks)
    return (
        f"{aim}, first run route-blocks --clear-loose, which deletes the tracks and vias outside the "
        f"blocks (ground copper stays), then take the block's own copper away: route-blocks {remove}"
    )


def refuse_held(nets: Collection[HeldNet], *, asked: str) -> None:
    """Refuse a request that would take the copper off ``nets``; with none it returns.

    Args:
        nets: the nets asked for that a block holds.
        asked: what the request would do with them, as the end of a sentence (``so an undo changes nothing``).

    Raises:
        InputError: there is one; the message names each net, its blocks and the way out.
    """
    if nets:
        named = ", net ".join(
            f"{net.shown} {'is held ' if not at else ''}by {_holders(net)}"
            for at, net in enumerate(sorted(nets, key=lambda net: net.shown))
        )
        raise InputError(f"net {named}, {asked}; {_way_out(nets)}")


def locked_nets(text: str, nets: Collection[str]) -> tuple[Skipped, ...]:
    """An entry for each of ``nets``, named as KiCad shows them, that has a locked track or via on the board."""
    locked = sorted({unescape_string(item.net) for item in copper_items(text) if item.locked} & set(nets))
    reason = (
        "a track or via of it is locked, outside every routed block, and the router undoes no part of such a net: its "
        "copper stays; unlock it in KiCad to have it undone"
    )
    return tuple(Skipped(what=f"net {net}", reason=reason) for net in locked)


def left_nets(nets: Collection[str]) -> tuple[Skipped, ...]:
    """An entry for each of ``nets``, of which copper the user locked stays where a moved part or block was."""
    reason = "a track or via of it is locked and stays at the old place"
    return tuple(Skipped(what=f"net {net}", reason=reason) for net in sorted(nets))


def _place(item: ReportItem, kind: str) -> str:
    return f"{kind} at ({item.pos.x:g}, {item.pos.y:g})" if item.pos is not None else kind


def loose_ends(report: DrcReport, text: str, nets: Collection[str]) -> tuple[Skipped, ...]:
    """An entry for each of ``nets`` that keeps copper from before the run which ends on nothing now, and where.

    KiCad's DRC says which copper that is, so nothing is named on a project that ignores ``track_dangling`` and
    ``via_dangling``.

    Args:
        report: KiCad's DRC of the routed board.
        text: the board before the run; only copper on it that no block group holds is named.
        nets: net names as KiCad shows them.
    """
    found = [item for violation in report.violations if violation.type in _LOOSE_ENDS for item in violation.items]
    if not nets or not found:
        return ()
    old = {item.uuid: item for item in stray_copper(text, ())}
    places: dict[str, list[str]] = {}
    for item in found:
        if (copper := old.get(item.uuid)) is not None and (net := unescape_string(copper.net)) in nets:
            places.setdefault(net, []).append(_place(item, "track" if copper.kind is not CopperKind.VIA else "via"))
    return tuple(
        Skipped(
            what=f"loose copper of net {net}",
            reason=(
                f"it was there before and ends on nothing in the routed board: {', '.join(places[net])} (mm; for a "
                "track, where KiCad says it starts); delete it in KiCad, or run route-blocks --clear-loose, which "
                "deletes every track and via outside the blocks (ground copper stays)"
            ),
        )
        for net in sorted(places)
    )


def _kept(net: HeldNet, action: RouteAction) -> str:
    """Why a held net asked for keeps its copper, and the way out."""
    if action is RouteAction.UNDO:
        return f"held by {_holders(net)}, so its copper stays; {_way_out([net])}"
    return (
        f"held by {_holders(net)}: its existing copper stays and is only joined (outside the blocks the router may "
        "trim loose ends); "
        f"{_way_out([net], aim='to route it anew from scratch')}"
    )


def undo_plan(text: str, request: RouteRequest, power_nets: Sequence[str]) -> UndoPlan:
    """The runs of ``request`` on the board ``text``, the nets a block holds left out of each undo, and what stays.

    A plain route deletes nothing, so it runs as asked. A re-route is an undo of the nets no block holds and then the
    route as asked; when blocks hold every net there is no undo.

    Args:
        text: the board.
        request: what to do, to which nets.
        power_nets: the power nets a components scope adds (:meth:`RouteRequest.runs`).

    Raises:
        InputError: a block holds every net of an undo.
        BoardFileError: the text is not a whole board.
    """
    if request.action is RouteAction.ROUTE:
        return UndoPlan(request.runs(power_nets))
    undo = replace(request, action=RouteAction.UNDO).runs(power_nets)
    nets = frozenset(net for args in undo for net in run_nets(args, text))
    held = {raw: net for raw, net in held_nets(text).items() if raw in nets}
    if request.action is RouteAction.UNDO and held and nets <= held.keys():
        refuse_held(held.values(), asked="and the router undoes no part of a net with a locked track")
    left = (without_nets(args, text, held) if held else args for args in undo)
    runs = tuple(args for args in left if args)
    joined: frozenset[str] = frozenset()
    if request.action is RouteAction.REROUTE:
        runs += replace(request, action=RouteAction.ROUTE).runs(power_nets)
        joined = frozenset(net.shown for net in held.values())
    entries = tuple(
        Skipped(what=f"net {net.shown}", reason=_kept(net, request.action))
        for net in sorted(held.values(), key=lambda net: net.shown)
    )
    free = {unescape_string(net) for net in nets - held.keys()}
    return UndoPlan(runs, (*entries, *locked_nets(text, free)), joined)
