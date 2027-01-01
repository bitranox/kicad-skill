"""Judge a list of part moves on the review agent's copy of a board, and keep the copy only when it got better.

``board judge-moves COPY --moves FILE`` is the judging command of the placement review: the agent works on a copy
staged in its own folder, never on the user's board, so the copy's git state is no reason to refuse a write
(``force``); a KiCad lock on it still refuses. What "better" means depends on the copy:

* **unrouted** (no track and no via; pours alone do not make a board routed, see
  :func:`~kicad_skill.domain.pcb.placement_key.is_routed`): the moves are applied
  (:func:`~kicad_skill.domain.pcb.moves.apply_moves`, decoupling caps along, a block by name taking the parts the
  roles before the moves put in it) and the copy is compared before and
  after by the placement key (:func:`~kicad_skill.domain.pcb.placement_key.placement_key`), without KiCad. Each
  side is judged with the roles derived from it, as ``board problems`` derives them for the board it reads: which
  supply pin a cap serves follows the parts' positions, and a key judged with the old roles would miss a cap that
  now sits too far from the pin it serves at its new spot. So a call's key before is the key after of the call that
  wrote the copy last. A moved part that does not fit refuses the moves whatever the key says, as
  ``board apply-moves`` refuses it; the key after them is still reported. A key equal to the one before is not
  better. The copy is written as the moves leave it: pours stay as they were, and reference labels are not placed
  again (the key leaves the label rules out);
* **routed**: the request goes to :func:`~kicad_skill.adapters.operations.board_moves.move_and_judge`, which
  routes the moved parts again and judges by the routed key, beside the unmoved copy routed the same way too
  (:mod:`~kicad_skill.adapters.operations.moves_judge`); its result is nested under ``moves``.

Only a better copy is written, whatever the request's ``keep`` says.
"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import TYPE_CHECKING

from pydantic import BaseModel

from kicad_skill.adapters.input_files import existing_file
from kicad_skill.adapters.kicad_files.board_as_read import BoardAsRead
from kicad_skill.adapters.kicad_files.guarded_write import check_write
from kicad_skill.adapters.kicad_files.text_files import project_text
from kicad_skill.adapters.operations.block_guard import require_intact_groups, require_whole_blocks
from kicad_skill.adapters.operations.board_moves import (
    MovesData,
    MovesRequest,
    applied_moves,
    move_and_judge,
    move_entry,
)
from kicad_skill.adapters.operations.board_score import PlacementKeyData
from kicad_skill.adapters.operations.board_write import write_board
from kicad_skill.adapters.operations.results import Answer, Outcome, RefusedData, WriteData, seconds_since, write_data
from kicad_skill.adapters.operations.routing_inputs import Keep, MoveEntryInput
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.placement_key import is_routed, placement_key

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.domain.pcb.geometry import BoardGeometry

__all__ = ["JudgeData", "judge_board_moves"]

_COMMAND = "board judge-moves"


class JudgeData(BaseModel, frozen=True):
    """What a judged move list did to the copy.

    Attributes:
        board: the copy judged.
        routed: whether the copy held a track or a via, so it was judged routed.
        requested: the moves as the call named them, in the shape a moves file holds them (a block by its name,
            not its parts): what a review's change list takes from the journal.
        moved: every part moved, caps included, in the order the moves named them.
        misfits: moved parts that no longer fit.
        before: the unrouted copy's placement key as it was; ``None`` for a routed copy.
        after: its placement key after the moves; ``None`` for a routed copy.
        moves: a routed copy's ``board apply-moves`` result; ``None`` for an unrouted one.
        kept: whether the copy was written.
        not_written: why the guard refused to write a better copy; ``""`` when it wrote it or was not asked. Why
            a routed copy is no better is under ``moves``.
        write: the unrouted copy's write (a routed one's is under ``moves``), or the one the guard refused, routed
            or not.
        seconds: wall time.
    """

    board: str
    routed: bool
    requested: list[MoveEntryInput]
    moved: list[str]
    misfits: list[str]
    before: PlacementKeyData | None
    after: PlacementKeyData | None
    moves: MovesData | None
    kept: bool
    not_written: str = ""
    write: WriteData | None = None
    seconds: float


def judge_board_moves(board: str | Path, request: MovesRequest, *, settings: KrtSettings) -> Outcome:
    """Apply ``request.moves`` to the copy ``board`` and write it only when the result is better.

    The answer is ``yes`` when the copy was written, ``no`` when a moved part does not fit, the result was not
    better (an equal key included), or the guard refused the write. Refused before anything was judged, its data is
    :class:`~kicad_skill.adapters.operations.results.RefusedData`, as for ``board apply-moves``.

    Raises:
        InputError: ``board`` is missing, a block group of it is broken, or a move names a part the copy lacks or
            cannot move.
        ValueError: the roles name a part the copy does not have.
        KrtSourceError, ToolMissingError, KrtBuildError, ToolError, KicadCliError, ReportError: a routed copy could
            not be routed or checked (see :func:`~kicad_skill.adapters.operations.board_moves.apply_board_moves`).
    """
    started = time.monotonic()
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    read = BoardAsRead(pcb)
    geo = read_board(read.text)
    if is_routed(geo):
        return _judge_routed(read, replace(request, keep=Keep.BETTER), settings=settings, started=started)
    return _judge_unrouted(read, geo, request, started=started)


def _judge_routed(read: BoardAsRead, request: MovesRequest, *, settings: KrtSettings, started: float) -> Outcome:
    decision = check_write(read.path, force=True)
    if not decision.allowed:
        return Outcome(command=_COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(decision)))
    done = move_and_judge(read, request, settings=settings, force=True)
    moves = done.data
    refused = moves.write is not None and not moves.write.written
    data = JudgeData(
        board=str(read.path),
        routed=True,
        requested=_requested(request),
        moved=moves.moved,
        misfits=moves.misfits,
        before=None,
        after=None,
        moves=moves,
        kept=moves.kept,
        not_written=moves.not_written if refused else "",
        write=moves.write if refused else None,
        seconds=seconds_since(started),
    )
    return Outcome(command=_COMMAND, answer=done.answer, data=data, skipped=done.skipped)


def _judge_unrouted(read: BoardAsRead, geo: BoardGeometry, request: MovesRequest, *, started: float) -> Outcome:
    pcb, text = read.path, read.text
    decision = check_write(pcb, force=True)
    if not decision.allowed:
        return Outcome(command=_COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(decision)))
    unchecked = require_intact_groups(text, request.order.block_reading(geo))
    roles = request.order.roles(geo)
    applied = applied_moves(text, request.moves, roles, project=project_text(pcb))
    require_whole_blocks(text, applied.text, moved=applied.touched)
    moved = read_board(applied.text)
    before = placement_key(geo, roles=roles)
    after = placement_key(moved, roles=request.order.roles(moved))
    kept = not applied.misfits and after.key() < before.key()
    done = write_board(read, applied.text.encode("utf-8"), force=True) if kept else None
    kept = done is not None and done.written
    skipped = unchecked if done is None else (*unchecked, *done.skipped)
    judged = JudgeData(
        board=str(pcb),
        routed=False,
        requested=_requested(request),
        moved=list(applied.moved),
        misfits=list(applied.misfits),
        before=PlacementKeyData.of(before),
        after=PlacementKeyData.of(after),
        moves=None,
        kept=kept,
        not_written="" if done is None else done.not_written,
        write=None if done is None else done.data,
        seconds=seconds_since(started),
    )
    return Outcome(command=_COMMAND, answer=Answer.YES if kept else Answer.NO, data=judged, skipped=skipped)


def _requested(request: MovesRequest) -> list[MoveEntryInput]:
    """The request's moves as a moves file holds them; each came from one, so each fits its shape."""
    return [move_entry(move) for move in request.moves]
