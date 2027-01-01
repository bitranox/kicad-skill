"""The net rename operation the CLI and the MCP server share: rename one net of a board, through the guard.

The edit itself is :func:`kicad_skill.domain.net_rename.rename_net`, which rewrites only the
atoms naming the net. A rename follows a name change in the schematic or netlist (an overbar
added, a function renamed), so the board keeps its parts and tracks and only its names follow.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kicad_skill.adapters.input_files import existing_file
from kicad_skill.adapters.kicad_files.board_as_read import BoardAsRead
from kicad_skill.adapters.kicad_files.guarded_write import check_write
from kicad_skill.adapters.operations.board_texts import printed_texts_note
from kicad_skill.adapters.operations.board_write import write_board
from kicad_skill.adapters.operations.results import Answer, Outcome, RefusedData, write_data
from kicad_skill.adapters.operations.routing_results import NetRenameData
from kicad_skill.domain.net_rename import rename_net

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.domain.write_guard import Decision

__all__ = ["rename_board_net"]

_COMMAND = "board rename-net"


def _refused(decision: Decision) -> Outcome:
    return Outcome(command=_COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(decision)))


def rename_board_net(board: str | Path, *, old: str, new: str, force: bool = False) -> Outcome:
    """Rename net ``old`` of ``board`` to ``new`` and save the board through the guard.

    The answer is ``yes`` once the board is written; the guard's refusal answers ``no`` and
    leaves the board untouched.

    Raises:
        InputError: ``board`` is not an existing ``.kicad_pcb``.
        NetRenameError: the new name is empty or unchanged, the board has no such net, or it
            already carries a net of the new name.
    """
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    decision = check_write(pcb, force=force)
    if not decision.allowed:
        return _refused(decision)
    read = BoardAsRead(pcb)
    renamed = rename_net(read.text, old, new)
    done = write_board(read, renamed.text.encode("utf-8"), force=force)
    if not done.written:
        return done.refusal(_COMMAND)
    data = NetRenameData(
        board=str(pcb), old=old, new=new, count=renamed.count, write=done.data, texts_note=printed_texts_note(read.text)
    )
    return Outcome(command=_COMMAND, answer=Answer.YES, data=data, skipped=done.skipped)
