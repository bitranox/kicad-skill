"""The net rename operation the CLI and the MCP server share: rename one net of a board, through the guard.

The edit itself is :func:`kicad_skill.domain.net_rename.rename_net`, which rewrites only the
atoms naming the net. A rename follows a name change in the schematic or netlist (an overbar
added, a function renamed), so the board keeps its parts and tracks and only its names follow.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kicad_skill.adapters.kicad_files.guarded_write import WriteRefusedError, check_write, guarded_write
from kicad_skill.adapters.kicad_files.text_files import read_text
from kicad_skill.adapters.operations.inputs import existing_file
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
    renamed = rename_net(read_text(pcb), old, new)
    try:
        done = guarded_write(pcb, renamed.text.encode("utf-8"), force=force)
    except WriteRefusedError as refused:
        return _refused(refused.decision)
    data = NetRenameData(
        board=str(pcb), old=old, new=new, count=renamed.count, write=write_data(done.decision, done.summary)
    )
    return Outcome(command=_COMMAND, answer=Answer.YES, data=data)
