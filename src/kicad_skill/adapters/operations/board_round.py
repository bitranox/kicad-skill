"""Make the bends of a routed board round, and write the result only when the board stays as good.

Every 45 or 90 degree corner of the tracks becomes an arc (:mod:`kicad_skill.domain.pcb.round_bends`), clear by the
largest clearance any net class of the board's project asks for and by its hole and edge minimums. KiCad then refills
the zones and checks the result beside the project and its custom rules: more unconnected items or more DRC errors
than the board had, and nothing is written.
"""

from __future__ import annotations

import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel

from kicad_skill.adapters.input_files import existing_file
from kicad_skill.adapters.kicad_cli.checks import refill_and_check
from kicad_skill.adapters.kicad_files.guarded_write import WriteRefusedError, check_write, guarded_write
from kicad_skill.adapters.kicad_files.text_files import read_text
from kicad_skill.adapters.operations.results import Answer, Outcome, RefusedData, WriteData, seconds_since, write_data
from kicad_skill.adapters.operations.routing import drc_summary, routed_drc, stage_board
from kicad_skill.adapters.operations.routing_results import DrcSummary
from kicad_skill.domain.pcb.keep_clear import track_gaps
from kicad_skill.domain.pcb.round_bends import LeftBend, round_bends

if TYPE_CHECKING:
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
        not_written: why nothing was written; empty when the board was.
        write: the write, when one happened.
        seconds: wall time.
    """

    board: str
    arcs: int
    merged: int
    left: list[AngularBend]
    before: DrcSummary
    after: DrcSummary | None
    not_written: str
    write: WriteData | None
    seconds: float


def round_board_bends(board: str | Path, *, force: bool = False) -> Outcome:
    """Draw an arc in place of every bend of ``board``'s tracks where one fits.

    The answer is ``yes`` when the board was written, or when it has no angular bend; ``no`` when the result was
    worse, the write was refused, or no bend could be rounded. Read ``left`` with either answer.

    Raises:
        InputError: ``board`` is missing or no ``.kicad_pcb``.
        BoardFileError, BoardGeometryError: the file is not a whole board.
        KicadCliError, ReportError: the refill or the DRC could not run or be read.
    """
    started = time.monotonic()
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    decision = check_write(pcb, force=force)
    if not decision.allowed:
        return Outcome(command=_COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(decision)))
    text = read_text(pcb)
    project = pcb.with_suffix(".kicad_pro")
    done = round_bends(text, gaps=track_gaps(read_text(project) if project.is_file() else None))
    data = _data(pcb, done, before=routed_drc(pcb, text.encode("utf-8")))
    if not done.rounded:
        why = "no bend could be rounded" if done.left else "the board has no angular bend"
        return _answer(Answer.NO if done.left else Answer.YES, data, started, not_written=why)
    with tempfile.TemporaryDirectory(prefix="kicad_skill_round_") as tmp:
        staged = stage_board(pcb, Path(tmp), done.text)
        after = drc_summary(refill_and_check(staged))
        refilled = staged.read_bytes()
    data = data.model_copy(update={"after": after})
    if after.unconnected > data.before.unconnected or after.errors > data.before.errors:
        worse = (
            f"the arcs leave {after.unconnected} unconnected and {after.errors} errors, "
            f"the board had {data.before.unconnected} and {data.before.errors}"
        )
        return _answer(Answer.NO, data, started, not_written=worse)
    try:
        wrote = guarded_write(pcb, refilled, force=force)
    except WriteRefusedError as refused:
        return Outcome(command=_COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(refused.decision)))
    data = data.model_copy(update={"write": write_data(wrote.decision, wrote.summary)})
    return _answer(Answer.YES, data, started, not_written="")


def _data(pcb: Path, done: RoundedBends, *, before: DrcSummary) -> RoundData:
    return RoundData(
        board=str(pcb),
        arcs=done.rounded,
        merged=done.merged,
        left=[_angular(bend) for bend in done.left],
        before=before,
        after=None,
        not_written="",
        write=None,
        seconds=0.0,
    )


def _angular(bend: LeftBend) -> AngularBend:
    return AngularBend(net=bend.net, layer=bend.layer, x=bend.at.x, y=bend.at.y, turn=bend.turn, reason=bend.reason)


def _answer(answer: Answer, data: RoundData, started: float, *, not_written: str) -> Outcome:
    update = {"not_written": not_written, "seconds": seconds_since(started)}
    return Outcome(command=_COMMAND, answer=answer, data=data.model_copy(update=update))
