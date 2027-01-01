"""What a command that places parts refuses in a board it is given: copper, and parts it cannot tell apart.

``board align-parts`` asks only for the block groups here (:func:`refuse_block_groups`): it takes the loose tracks off
itself, and the row problem refuses shared references. The rest is for ``board place-auto``.

Its placer takes a board without copper. A routed block's parts would be taken from under their tracks, so a board with
a block group is refused before anything runs (:func:`refuse_block_groups`). A board with other tracks or vias is
refused by the placer itself, ground copper included: its report names a script of its own, so
:func:`tracks_in_the_way` names the commands here that delete them.

A part to place that shares its reference with another footprint is refused before anything runs as well
(:func:`refuse_shared_references`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.operations.block_guard import require_intact_groups
from kicad_skill.adapters.operations.clear_loose import loose_copper
from kicad_skill.domain.pcb.board_groups import (
    BLOCK_PREFIX,
    board_groups,
    may_hold_block_groups,
    remove_options,
    shell_word,
    shown_name,
)
from kicad_skill.domain.pcb.copper_lock import copper_items
from kicad_skill.domain.pcb.lint_support import is_hole
from kicad_skill.domain.pcb.shared_references import shared_references
from kicad_skill.domain.routing.scope_nets import names_to_type
from kicad_skill.domain.sexpr import unescape_string

if TYPE_CHECKING:
    from kicad_skill.domain.pcb.geometry import BoardGeometry, FootprintView
    from kicad_skill.domain.pcb.roles import Roles

__all__ = ["refuse_block_groups", "refuse_shared_references", "tracks_in_the_way"]


def refuse_block_groups(
    text: str, *, does: str = "place-auto places every part anew, and a block's tracks would stay behind"
) -> None:
    """Refuse the board ``text`` when it has a block group, whole or broken.

    Args:
        text: the board.
        does: what the command does to the parts that a block's tracks cannot follow, for the message.

    Raises:
        InputError: it has one; the message names every block and the way out.
        BoardFileError: the text holds a block group and is not a whole board.
        BoardGeometryError: so, and a number in it is not one.
    """
    if not may_hold_block_groups(text):
        return
    require_intact_groups(text, None)  # a group no --remove can take away has a way out of its own
    names = (group.name for group in board_groups(text))
    if blocks := sorted({name[len(BLOCK_PREFIX) :] for name in names if name.startswith(BLOCK_PREFIX)}):
        raise InputError(
            f"the board has the routed blocks {', '.join(map(shown_name, blocks))}; {does}: "
            f"route-blocks {remove_options(blocks)} takes their groups and their copper away"
        )


def refuse_shared_references(board: BoardGeometry, roles: Roles) -> None:
    """Refuse a board with a part to place that shares its reference with another footprint.

    Block, group and distance rules name a part by its reference, so none of them can tell the two apart. Footprints
    that only stand may share one: mounting holes, a logo or a fiducial, and locked parts, all in no block.

    Raises:
        InputError: it has one; the message names each such reference, its footprints and the way out.
    """
    shared = [
        f"{ref} ({len(twins)} footprints: {', '.join(fp.fp_id for fp in twins)})"
        for ref, twins in shared_references(board).items()
        if roles.blocks.get(ref, "") or any(_to_place(fp) for fp in twins)
    ]
    if shared:
        raise InputError(
            f"footprints share a reference: {'; '.join(shared)}; place-auto tells parts apart by their reference: "
            "give each a reference of its own in KiCad"
        )


def _to_place(fp: FootprintView) -> bool:
    """A part of the circuit that may move. The roles hold one block for all of a reference, so its sheet is read."""
    of_the_circuit = any(pad.net for pad in fp.pads) or bool(fp.sheetname.strip("/"))
    return of_the_circuit and not fp.locked and not is_hole(fp)


def tracks_in_the_way(text: str) -> str:
    """Why the placer refuses the board ``text`` when it has tracks or vias, and what deletes them; else ``""``.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    items = copper_items(text)
    if not items:
        return ""
    loose = loose_copper(text)
    grounds = {item.net for item in items} - {item.net for item in loose}
    ways = ["route-blocks --clear-loose deletes those on every net but the grounds"] if loose else []
    named = names_to_type(grounds, text)
    if names := [name for name in named.values() if name is not None]:
        ended = "-- " if any(name.startswith("-") for name in names) else ""  # else read as an option
        undo = f"route undo BOARD {ended}{' '.join(map(shell_word, names))}"
        ways.append(f"{undo} deletes those of the grounds (unlock a locked one in KiCad)")
    ways += [
        f"no command takes the net {unescape_string(net)!r}: delete its tracks and vias in KiCad"
        for net, name in named.items()
        if name is None
    ]
    return f"the placer takes no board with tracks or vias: {'; '.join(ways)}"
