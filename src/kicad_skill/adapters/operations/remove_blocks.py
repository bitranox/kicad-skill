"""Take routed blocks away again: each block's group and the tracks, arcs and vias it holds, in one write.

The parts stay where they are. The copper goes by UUID in the board text, not through the router: the router refuses
to undo a net as soon as one item of it is locked, and a block's copper is locked. A broken group can be taken away
too, so this is the way out of every refusal that names one. Neither the router nor KiCad runs, so the pours keep the
gaps they left around the copper until the zones are refilled.

A block group that holds another group is refused whichever block is named, as ``route-blocks`` and ``--clear-loose``
refuse it (:func:`~kicad_skill.adapters.operations.block_guard.refuse_nested`): the tracks in the inner group are in no
list of the block's, so they would stay behind, and the board could not be told from one with loose copper.

Copper that a block which stays lists too is not deleted: it stays on the board as that block's, and the outcome names
it. Naming both blocks deletes it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import BaseModel

from kicad_skill.adapters.input_files import InputError, existing_file
from kicad_skill.adapters.kicad_files.board_as_read import BoardAsRead
from kicad_skill.adapters.operations.block_guard import refuse_nested, require_no_new_losses
from kicad_skill.adapters.operations.board_write import counted, write_board
from kicad_skill.adapters.operations.results import Answer, Outcome, Skipped, WriteData
from kicad_skill.domain.pcb.block_copper import BlockCopperError, copper_of_others, without_blocks
from kicad_skill.domain.pcb.board_groups import BLOCK_PREFIX, board_groups, shown_name
from kicad_skill.domain.pcb.copper_lock import CopperKind, copper_items
from kicad_skill.domain.pcb.geometry import read_board

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from kicad_skill.domain.pcb.copper_lock import CopperItem

__all__ = ["RemoveBlocksData", "RemovedBlock", "not_refilled", "remove_blocks"]


class RemovedBlock(BaseModel, frozen=True):
    """A block taken away: its name and how many of its tracks (arcs counted) and vias were deleted."""

    name: str
    tracks: int
    vias: int


class RemoveBlocksData(BaseModel, frozen=True):
    """The blocks taken off the board, by name, and the write."""

    board: str
    removed: list[RemovedBlock]
    write: WriteData


def remove_blocks(board: str | Path, names: Sequence[str], *, command: str, force: bool = False) -> Outcome:
    """Delete the group of each block in ``names`` with its own copper; ``yes`` when the guard let it be written.

    Args:
        board: the ``.kicad_pcb``.
        names: the blocks.
        command: the command the outcome names.
        force: overwrite a board with uncommitted changes (a ``.bak`` keeps them).

    Raises:
        InputError: ``board`` is not an existing ``.kicad_pcb``, a named block has no group, a block group holds
            another group, or a block that stays would lose something; nothing is written.
    """
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    read = BoardAsRead(pcb)
    text = read.text
    refuse_nested(text)
    try:
        cleared = without_blocks(text, names)
    except BlockCopperError as error:
        raise InputError(str(error)) from error
    require_no_new_losses(text, cleared, but=names)
    staying = copper_of_others(text, names)
    held = {name: _held(text, name) for name in sorted(set(names))}
    removed = [_counted(name, [item for item in items if item.uuid not in staying]) for name, items in held.items()]
    done = write_board(read, cleared.encode("utf-8"), force=force)
    if not done.written:
        return done.refusal(command)
    data = RemoveBlocksData(board=str(pcb), removed=removed, write=done.data)
    left = [entry for name, items in held.items() for entry in _left(name, items, staying)]
    skipped = (*left, *done.skipped, *not_refilled(cleared))
    return Outcome(command=command, answer=Answer.YES, data=data, skipped=skipped)


def _held(text: str, name: str) -> list[CopperItem]:
    """The tracks, arcs and vias the group of the block ``name`` lists."""
    held = {member for group in board_groups(text) if group.name == BLOCK_PREFIX + name for member in group.members}
    return [item for item in copper_items(text) if item.uuid and item.uuid in held]


def _counted(name: str, items: Sequence[CopperItem]) -> RemovedBlock:
    vias = sum(item.kind is CopperKind.VIA for item in items)
    return RemovedBlock(name=name, tracks=len(items) - vias, vias=vias)


def _left(name: str, items: Sequence[CopperItem], staying: Mapping[str, tuple[str, ...]]) -> list[Skipped]:
    """What stays of the block ``name`` because blocks that stay hold it too, one entry for each set of such blocks."""
    by_owners: dict[tuple[str, ...], list[CopperItem]] = {}
    for item in items:
        if owners := staying.get(item.uuid):
            by_owners.setdefault(owners, []).append(item)
    entries: list[Skipped] = []
    for owners, shared in by_owners.items():
        count = _counted(name, shared)
        kinds = [counted(n, thing) for n, thing in ((count.tracks, "track"), (count.vias, "via")) if n]
        others = f"block{'s' if len(owners) > 1 else ''} {', '.join(map(shown_name, owners))}"
        reason = f"not deleted: {others} held the same copper too and keep{'' if len(owners) > 1 else 's'} it"
        entries.append(Skipped(what=f"{' and '.join(kinds)} of block {shown_name(name)}", reason=reason))
    return entries


def not_refilled(text: str) -> tuple[Skipped, ...]:
    """What to tell of a board ``text`` whose copper was deleted beside its pours; nothing when it has no pour."""
    if all(zone.is_keepout for zone in read_board(text).zones):
        return ()
    reason = "the pours keep their gaps around the deleted copper; drc --refill-zones --save-board closes them"
    return (Skipped(what="zone refill", reason=reason),)
