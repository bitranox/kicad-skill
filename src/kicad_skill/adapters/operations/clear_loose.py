"""Delete the copper that lies outside every block group and is no ground: what ``route-blocks`` refuses a board for.

Which items those are is one function's answer for both (:func:`loose_copper`), so this deletes exactly what the
refusal lists: locked tracks and tracks on no net too, never a block's copper, never ground copper. The items go by
their place in the board text, not through the router: the router keeps a whole net as soon as one item of it is
locked, as every net of a routed block is.

A track that a group of the user's holds goes too, and out of that group's member list in the same write; the group
itself and everything else in it stay. Neither the router nor KiCad runs, so the pours keep the gaps they left around
the deleted copper until the zones are refilled.

A board with a group inside a block group is refused: the tracks in the inner group would read as loose.
"""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING

from pydantic import BaseModel

from kicad_skill.adapters.input_files import existing_file
from kicad_skill.adapters.kicad_files.board_as_read import BoardAsRead
from kicad_skill.adapters.operations.block_guard import refuse_nested, require_no_new_losses
from kicad_skill.adapters.operations.board_write import write_board
from kicad_skill.adapters.operations.remove_blocks import not_refilled
from kicad_skill.adapters.operations.results import Answer, Outcome, WriteData
from kicad_skill.domain.pcb.block_copper import copper_grounds, stray_copper, without_stray
from kicad_skill.domain.pcb.copper_lock import CopperKind
from kicad_skill.domain.sexpr import unescape_string

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.domain.pcb.copper_lock import CopperItem

__all__ = ["ClearLooseData", "ClearedNet", "clear_loose", "loose_copper"]


class ClearedNet(BaseModel, frozen=True):
    """What was deleted of one net: its name (``""`` for copper on no net), its tracks (arcs counted) and its vias."""

    net: str
    tracks: int
    vias: int


class ClearLooseData(BaseModel, frozen=True):
    """What was deleted.

    Attributes:
        board: the board.
        deleted: the deleted copper by net; empty when the board had none.
        groups: the names of the user's groups that held some of it and were rewritten without it.
        write: the write; ``None`` when there was nothing to delete.
    """

    board: str
    deleted: list[ClearedNet]
    groups: list[str]
    write: WriteData | None = None


def loose_copper(text: str) -> tuple[CopperItem, ...]:
    """The tracks, arcs and vias of the board ``text`` that no block group holds and that are on no ground net.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    return stray_copper(text, copper_grounds(text))


def clear_loose(board: str | Path, *, command: str, force: bool = False) -> Outcome:
    """Delete the loose copper of ``board``; ``yes`` when none is left, also when there was none to delete.

    Args:
        board: the ``.kicad_pcb``.
        command: the command the outcome names.
        force: overwrite a board with uncommitted changes (a ``.bak`` keeps them).

    Raises:
        InputError: ``board`` is not an existing ``.kicad_pcb``, or a block group holds another group, or a
            block would lose something.
        BoardFileError: it is not a whole board.
    """
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    read = BoardAsRead(pcb)
    text = read.text
    refuse_nested(text)
    loose = loose_copper(text)
    if not loose:
        return Outcome(command=command, answer=Answer.YES, data=ClearLooseData(board=str(pcb), deleted=[], groups=[]))
    cleared = without_stray(text, copper_grounds(text))
    require_no_new_losses(text, cleared)
    done = write_board(read, cleared.encode("utf-8"), force=force)
    if not done.written:
        return done.refusal(command)
    data = ClearLooseData(
        board=str(pcb),
        deleted=_by_net(loose),
        groups=[loss.name for loss in done.lost],
        write=done.data,
    )
    return Outcome(command=command, answer=Answer.YES, data=data, skipped=not_refilled(cleared))


def _by_net(loose: tuple[CopperItem, ...]) -> list[ClearedNet]:
    vias = Counter(unescape_string(item.net) for item in loose if item.kind is CopperKind.VIA)
    items = Counter(unescape_string(item.net) for item in loose)
    return [ClearedNet(net=net, tracks=items[net] - vias[net], vias=vias[net]) for net in sorted(items)]
