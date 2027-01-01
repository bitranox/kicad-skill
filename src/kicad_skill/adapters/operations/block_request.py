"""What ``board route-blocks`` was asked, read against the board, and every refusal that comes before the router.

A run may build the router and then takes minutes, so a board no block could be routed on is refused here:

* a board none of whose parts is in a block, which is what a missing netlist or roles file looks like;
* a broken block group (:func:`~kicad_skill.adapters.operations.block_guard.require_intact_groups`). A roles file that
  names only some parts' blocks cannot tell whether a routed block holds its parts; the run then says so and goes on;
* copper outside every block group on a net that is no ground: its owner is unknown, and a block routed around it could
  not be told from it. ``--clear-loose`` deletes it;
* a block that is unknown or routed already, and a board whose every block with a net to route is routed;
* a block with a part in a group of the user's: KiCad keeps an item in one group only, so the block's group would take
  the part out of that one. Only a block with a net to route gets a group, so another one is not refused.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.operations.block_guard import require_intact_groups
from kicad_skill.adapters.operations.clear_loose import loose_copper
from kicad_skill.adapters.operations.results import Skipped
from kicad_skill.adapters.operations.route_order import order_request
from kicad_skill.domain.pcb.block_copper import holding_groups
from kicad_skill.domain.pcb.block_judge import leaving_nets
from kicad_skill.domain.pcb.board_groups import BlockReading, block_groups, shown_name
from kicad_skill.domain.pcb.cut_out import block_nets
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.routing.order import net_groups
from kicad_skill.domain.routing.rules import RouteRules
from kicad_skill.domain.sexpr import unescape_string

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping, Sequence

    from kicad_skill.adapters.operations.routing_inputs import RouteBlocksInput
    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.roles import Roles
    from kicad_skill.domain.routing.order import NetGroups

__all__ = ["BlockRequest", "read_block_request", "refuse_beside"]


@dataclass(frozen=True)
class BlockRequest:
    """The board read and checked: what to route, and what to tell about the blocks left out.

    Attributes:
        text: the board.
        board: the board read.
        roles: the parts' roles, their blocks among them.
        reading: the parts' blocks, and whether a netlist gave them.
        nets: the board's nets by pass.
        names: the blocks to route, by name.
        earlier: the nets leaving each block that was routed before, by block name.
        skipped: what is not done, and why.
    """

    text: str
    board: BoardGeometry
    roles: Roles
    reading: BlockReading
    nets: NetGroups
    names: tuple[str, ...]
    earlier: Mapping[str, tuple[str, ...]]
    skipped: tuple[Skipped, ...]


def refuse_beside(args: RouteBlocksInput, *, keep_partial: bool) -> None:
    """Refuse the other options beside ``clear_loose`` or ``remove``, which route nothing, rather than ignore them.

    Raises:
        InputError: one is given.
    """
    given = {
        "block": args.blocks,
        "margin": args.margin is not None,
        "keep-partial": keep_partial,
        "netlist": args.netlist is not None,
        "roles": args.roles is not None,
    }
    beside = [name for name, is_set in given.items() if is_set]
    if args.clear_loose and (beside or args.remove):
        named = ", ".join(["remove", *beside] if args.remove else beside)
        raise InputError(f"clear-loose only deletes loose copper; leave out {named} and do that in a call of its own")
    if args.remove and beside:
        raise InputError(f"remove only takes blocks away; leave out {', '.join(beside)} and route in a call of its own")


def read_block_request(text: str, args: RouteBlocksInput) -> BlockRequest:
    """The board ``text`` read, refused when a block could not be routed on it or told apart afterwards.

    Raises:
        InputError: see the module text.
        RolesFileError: the roles file does not read as roles.
        BoardFileError: the text is not a whole board.
    """
    order = order_request(RouteRules(), roles_file=args.roles, netlist_file=args.netlist)
    board = read_board(text)
    roles = order.roles(board)
    nets = net_groups(board, roles)
    known = {name for name in roles.blocks.values() if name}
    if not known:  # before the groups: a board with routed blocks lacks the netlist too, not its blocks' removal
        raise InputError("no part of the board is in a block; give the netlist or a roles file that names the blocks")
    reading = BlockReading(roles.blocks, from_netlist=args.netlist is not None)
    unchecked = require_intact_groups(text, reading)
    _refuse_loose(text)
    routed = {group.block: group.footprints for group in block_groups(text, roles.blocks).blocks}
    to_route = {name for name in known if block_nets(board, roles.members(name), nets.ground)}
    names = _chosen(args.blocks, known=known, routed=routed, to_route=to_route)
    _refuse_grouped(text, [ref for name in names if name in to_route for ref in roles.members(name)])
    reason = (
        "routed already, so not judged again; route-blocks --remove takes its copper away, so it can be routed anew"
    )
    return BlockRequest(
        text=text,
        board=board,
        roles=roles,
        reading=reading,
        nets=nets,
        names=names,
        # by its group, not by the roles: a reading that is partial may leave a routed block out
        earlier={name: leaving_nets(board, routed[name], nets.ground) for name in sorted(routed)},
        skipped=(*(Skipped(what=f"block {shown_name(name)}", reason=reason) for name in sorted(routed)), *unchecked),
    )


def _refuse_loose(text: str) -> None:
    loose = Counter(unescape_string(item.net) or "no net" for item in loose_copper(text))
    if loose:
        named = ", ".join(f"{net} ({count})" for net, count in sorted(loose.items()))
        raise InputError(
            f"the board has tracks or vias outside every block group, by net: {named}; route-blocks "
            "--clear-loose deletes them; a plain route undo deletes nothing of a net that has a locked track, as the "
            "nets of a routed block have"
        )


def _shown(names: Iterable[str]) -> str:
    return ", ".join(map(shown_name, names))


def _chosen(
    asked: Sequence[str], *, known: Collection[str], routed: Collection[str], to_route: Collection[str]
) -> tuple[str, ...]:
    """The blocks to route: those asked for, or every known one not routed yet; by name."""
    unknown = sorted(set(asked) - set(known))
    if unknown:
        raise InputError(f"no block {_shown(unknown)}; the board has {_shown(sorted(known))}")
    again = sorted(set(asked) & set(routed))
    if again:
        raise InputError(f"routed already: {_shown(again)}; route-blocks --remove takes a block's copper away first")
    if asked:
        return tuple(sorted(set(asked)))
    left = sorted(set(known) - set(routed))
    if routed and not set(left) & set(to_route):
        idle = f" (nothing to route in {_shown(left)}: no net has two pads inside)" if left else ""
        raise InputError(f"every block is routed already{idle}; route-blocks --remove takes a block's copper away")
    return tuple(left)


def _refuse_grouped(text: str, references: Collection[str]) -> None:
    held = holding_groups(text, references)
    if held:
        named = "; ".join(
            f"{ref} is in {f'group {shown_name(group.name)}' if group.name else 'an unnamed group'} ({group.uuid})"
            for ref, group in held
        )
        raise InputError(
            f"{named}; a routed block's parts go into a group of their own and KiCad keeps a part in one group only: "
            "ungroup it in KiCad or take the part out of it, save the board and run route-blocks again"
        )
