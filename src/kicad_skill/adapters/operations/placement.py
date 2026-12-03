"""The footprint move operation the CLI and the MCP server share: turn or move one part, through the guard.

The edit itself is :func:`kicad_skill.domain.placement.move_footprint`, which rewrites only the
numbers that place the footprint. A move typically comes before re-routing the part's nets
(:func:`kicad_skill.adapters.operations.routing.route_board` with an undo, then a route), since
the tracks that ended on its pads stay where they were.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kicad_skill.adapters.kicad_files.guarded_write import WriteRefusedError, check_write, guarded_write
from kicad_skill.adapters.kicad_files.text_files import read_text
from kicad_skill.adapters.operations.inputs import existing_file
from kicad_skill.adapters.operations.results import Answer, Outcome, RefusedData, write_data
from kicad_skill.adapters.operations.routing_results import MoveData, PlacementData
from kicad_skill.domain.placement import Placement, move_footprint

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.domain.placement import FootprintMove
    from kicad_skill.domain.write_guard import Decision

__all__ = ["move_board_footprint"]

_COMMAND = "board move"


def _placement(placed: Placement) -> PlacementData:
    return PlacementData(x=placed.x, y=placed.y, angle=placed.angle)


def _refused(decision: Decision) -> Outcome:
    return Outcome(command=_COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(decision)))


def move_board_footprint(board: str | Path, *, move: FootprintMove, force: bool = False) -> Outcome:
    """Carry out ``move`` (turn a footprint, then put its origin somewhere) on ``board`` and save it through the guard.

    The answer is ``yes`` once the board is written; the guard's refusal answers ``no`` and
    leaves the board untouched.

    Raises:
        InputError: ``board`` is not an existing ``.kicad_pcb``.
        PlacementError: the footprint is missing, ambiguous, locked or holds an item the edit cannot place.
    """
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    decision = check_write(pcb, force=force)
    if not decision.allowed:
        return _refused(decision)
    moved = move_footprint(read_text(pcb), move.reference, to=move.to, rotate=move.rotate, about=move.about)
    try:
        done = guarded_write(pcb, moved.text.encode("utf-8"), force=force)
    except WriteRefusedError as refused:
        return _refused(refused.decision)
    data = MoveData(
        board=str(pcb),
        reference=move.reference,
        before=_placement(moved.before),
        after=_placement(moved.after),
        pivot=list(moved.pivot),
        about=move.about.value,
        write=write_data(done.decision, done.summary),
    )
    return Outcome(command=_COMMAND, answer=Answer.YES, data=data)
