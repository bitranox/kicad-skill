"""Make the bends of a routed board round, and write the result only when the board stays as good.

Every corner becomes an arc where one fits (:mod:`kicad_skill.domain.pcb.round_bends`), clear by the largest clearance
any net class of the board's project asks for and by its hole and edge minimums. The tracks keep their way: a stair of
the router's grid becomes a wave. KiCad then refills the zones and checks the result beside the project and its custom
rules: more unconnected items than the board had, or more DRC errors of any one type, and nothing is written.

A board whose block groups are broken is refused before anything runs, and a result on which a routed block lost copper,
a lock or a part is not written (:mod:`~kicad_skill.adapters.operations.block_guard`).
"""

from __future__ import annotations

import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel

from kicad_skill.adapters.input_files import existing_file
from kicad_skill.adapters.kicad_cli.checks import refill_and_check
from kicad_skill.adapters.kicad_files.board_as_read import BoardAsRead
from kicad_skill.adapters.kicad_files.guarded_write import check_write
from kicad_skill.adapters.kicad_files.text_files import read_text
from kicad_skill.adapters.operations.block_guard import blocks_not_whole, require_intact_groups
from kicad_skill.adapters.operations.board_errors import CheckedBoard, drc_loss, other_errors
from kicad_skill.adapters.operations.board_write import write_board
from kicad_skill.adapters.operations.results import Answer, Outcome, RefusedData, WriteData, seconds_since, write_data
from kicad_skill.adapters.operations.routing import drc_summary, stage_to_compare
from kicad_skill.adapters.operations.routing_results import DrcSummary
from kicad_skill.domain.pcb.keep_clear import track_gaps
from kicad_skill.domain.pcb.round_bends import LeftBend, round_bends

if TYPE_CHECKING:
    from kicad_skill.adapters.operations.results import Skipped
    from kicad_skill.domain.pcb.round_bends import RoundedBends

__all__ = ["AngularBend", "RoundData", "round_board_bends"]

_COMMAND = "board round-bends"


class AngularBend(BaseModel, frozen=True):
    """A corner that stayed angular.

    Attributes:
        net: its net.
        layer: its layer.
        x: where it is, mm.
        y: where it is, mm.
        turn: how far the track turns there, degrees.
        reason: why no arc was drawn.
    """

    net: str
    layer: str
    x: float
    y: float
    turn: float
    reason: str


class RoundData(BaseModel, frozen=True):
    """What rounding the bends did.

    Attributes:
        board: the board.
        arcs: the arcs drawn.
        merged: how many of them replaced a whole straight-diagonal-straight bend.
        left: the corners that stayed angular.
        before: KiCad's DRC of the board as it was.
        after: the DRC with the arcs, zones refilled; ``None`` when no arc was drawn.
        new_errors: its errors that the board had not between the same items, each with its items. On a written board
            they are of types it had as many of before; a track cut or bent is another item.
        not_written: why nothing was written; empty when the board was.
        write: the write, or the one the guard refused after the run; ``None`` when none was tried.
        seconds: wall time.
    """

    board: str
    arcs: int
    merged: int
    left: list[AngularBend]
    before: DrcSummary
    after: DrcSummary | None
    new_errors: list[str]
    not_written: str
    write: WriteData | None
    seconds: float


@dataclass(frozen=True)
class _Judged:
    """A rounded board as KiCad saved it, with its DRC, and why it may not be written; ``""`` when it may."""

    board: CheckedBoard
    after: DrcSummary
    fault: str


def _checked(pcb: Path, text: str) -> CheckedBoard:
    with tempfile.TemporaryDirectory(prefix="kicad_skill_round_") as tmp:
        staged = stage_to_compare(pcb, Path(tmp), text)
        report = refill_and_check(staged)
        return CheckedBoard(staged.read_bytes().decode("utf-8"), report)


def _judged(pcb: Path, text: str, done: RoundedBends, before: DrcSummary) -> _Judged:
    board = _checked(pcb, done.text)
    after = drc_summary(board.report)
    fault = _worse(before, after) or blocks_not_whole(text, board.text, done.replaced)
    return _Judged(board, after, fault)


def round_board_bends(board: str | Path, *, force: bool = False) -> Outcome:
    """Draw an arc in place of every bend of ``board``'s tracks, where one fits.

    Args:
        board: the ``.kicad_pcb``.
        force: write over uncommitted changes.

    The answer is ``yes`` when the board was written, or when it has no angular bend; ``no`` when the result was
    worse, a routed block would not stay whole, the write was refused, or an angular bend is left and nothing could be
    changed.
    Read ``left`` with either answer.

    Raises:
        InputError: ``board`` is missing or no ``.kicad_pcb``, or a block group of it is broken.
        BoardFileError, BoardGeometryError: the file is not a whole board.
        KicadCliError, ReportError: the refill or the DRC could not run or be read.
    """
    started = time.monotonic()
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    decision = check_write(pcb, force=force)
    if not decision.allowed:
        return Outcome(command=_COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(decision)))
    read = BoardAsRead(pcb)
    text = read.text
    skipped = require_intact_groups(text, None)
    project = pcb.with_suffix(".kicad_pro")
    gaps = track_gaps(read_text(project) if project.is_file() else None)
    was = _checked(pcb, text)
    before = drc_summary(was.report)
    done = round_bends(text, gaps=gaps)
    data = _data(pcb, done, before=before)
    if done.text == text:
        why = "no bend could be rounded" if data.left else "the board has no angular bend"
        return _answer(Answer.NO if data.left else Answer.YES, data, started, skipped, not_written=why)
    judged = _judged(pcb, text, done, before)
    data = data.model_copy(update={"after": judged.after, "new_errors": other_errors(was, judged.board)})
    if judged.fault:
        return _answer(Answer.NO, data, started, skipped, not_written=judged.fault)
    wrote = write_board(read, judged.board.text.encode("utf-8"), force=force, replaced=done.replaced)
    data = data.model_copy(update={"write": wrote.data})
    answer = Answer.YES if wrote.written else Answer.NO
    return _answer(answer, data, started, (*skipped, *wrote.skipped), not_written=wrote.not_written)


def _worse(before: DrcSummary, after: DrcSummary) -> str:
    """Why the board with the arcs is not as good as it was; ``""`` when it is."""
    loss = drc_loss(before, after)
    return f"the new tracks leave {loss}" if loss else ""


def _data(pcb: Path, done: RoundedBends, *, before: DrcSummary) -> RoundData:
    return RoundData(
        board=str(pcb),
        arcs=done.rounded,
        merged=done.merged,
        left=[_angular(bend) for bend in done.left],
        before=before,
        after=None,
        new_errors=[],
        not_written="",
        write=None,
        seconds=0.0,
    )


def _angular(bend: LeftBend) -> AngularBend:
    return AngularBend(net=bend.net, layer=bend.layer, x=bend.at.x, y=bend.at.y, turn=bend.turn, reason=bend.reason)


def _answer(
    answer: Answer, data: RoundData, started: float, skipped: tuple[Skipped, ...], *, not_written: str
) -> Outcome:
    update = {"not_written": not_written, "seconds": seconds_since(started)}
    return Outcome(command=_COMMAND, answer=answer, data=data.model_copy(update=update), skipped=skipped)
