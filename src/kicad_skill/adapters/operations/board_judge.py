"""Judge a list of part moves on the review agent's copy of a board, and keep the copy only when it got better.

``board judge-moves COPY --moves FILE`` is the judging command of the placement review: the agent works on a copy
staged in its own folder, never on the user's board, so the copy's git state is no reason to refuse a write
(``force``); a KiCad lock on it still refuses. What "better" means depends on the copy:

* **unrouted** (no track and no via; pours alone do not make a board routed, see
  :func:`~kicad_skill.domain.pcb.placement_key.is_routed`): the moves are applied
  (:func:`~kicad_skill.domain.pcb.moves.apply_moves`, decoupling caps along) and the copy is compared before and
  after by the placement key (:func:`~kicad_skill.domain.pcb.placement_key.placement_key`), without KiCad. Each
  side is judged with the roles derived from it, as ``board problems`` derives them for the board it reads: which
  supply pin a cap serves follows the parts' positions, and a key judged with the old roles would miss a cap that
  now sits too far from the pin it serves at its new spot. So a call's key before is the key after of the call that
  wrote the copy last. A moved part that does not fit refuses the moves whatever the key says, as
  ``board apply-moves`` refuses it; the key after them is still reported. A key equal to the one before is not
  better. The copy is written as the moves leave it: pours stay as they were, and reference labels are not placed
  again (the key leaves the label rules out);
* **routed**: the request goes to :func:`~kicad_skill.adapters.operations.board_moves.apply_board_moves`, which
  routes the moved parts again and judges by the routed key; its result is nested under ``moves``.

Only a better copy is written, whatever the request's ``keep`` says.
"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import TYPE_CHECKING

from pydantic import BaseModel

from kicad_skill.adapters.kicad_files.guarded_write import WriteRefusedError, check_write, guarded_write
from kicad_skill.adapters.kicad_files.text_files import read_text
from kicad_skill.adapters.operations.board_moves import MovesData, MovesRequest, apply_board_moves
from kicad_skill.adapters.operations.inputs import InputError, existing_file
from kicad_skill.adapters.operations.results import Answer, Outcome, RefusedData, WriteData, write_data
from kicad_skill.adapters.operations.routing_inputs import Keep, PartMoveInput
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import apply_moves, decoupling_of
from kicad_skill.domain.pcb.placement_key import PlacementKey, is_routed, placement_key
from kicad_skill.domain.pcb.roles import derive_roles
from kicad_skill.domain.placement import PlacementError

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.domain.pcb.geometry import BoardGeometry

__all__ = ["JudgeData", "PlacementKeyData", "judge_board_moves"]

_COMMAND = "board judge-moves"


class PlacementKeyData(BaseModel, frozen=True):
    """An unrouted board's placement key, as reported.

    Attributes:
        refused: courtyards off the board or on one spot.
        lint_errors: the placement lint's other errors, the label rules left out.
        lint_warnings: its warnings, the label rules left out.
        crossings: pairs of airwires of different nets that cross, ground nets left out.
        airwire_mm: the airwires' total length, mm, ground nets left out, to 0.01 mm.
        key: the five fields in the order they are compared; lower is better.
    """

    refused: int
    lint_errors: int
    lint_warnings: int
    crossings: int
    airwire_mm: float
    key: list[float]

    @classmethod
    def of(cls, key: PlacementKey) -> PlacementKeyData:
        """``key`` as reported."""
        return cls(
            refused=key.refused,
            lint_errors=key.lint_errors,
            lint_warnings=key.lint_warnings,
            crossings=key.crossings,
            airwire_mm=key.airwire_mm,
            key=list(key.key()),
        )


class JudgeData(BaseModel, frozen=True):
    """What a judged move list did to the copy.

    Attributes:
        board: the copy judged.
        routed: whether the copy held a track or a via, so it was judged routed.
        requested: the moves as the call named them, in the shape a moves file holds them: what a review's change
            list takes from the journal.
        moved: every part moved, caps included, in the order the moves named them.
        misfits: moved parts that no longer fit.
        before: the unrouted copy's placement key as it was; ``None`` for a routed copy.
        after: its placement key after the moves; ``None`` for a routed copy.
        moves: a routed copy's ``board apply-moves`` result; ``None`` for an unrouted one.
        kept: whether the copy was written.
        write: the unrouted copy's write, when one happened (a routed one's is under ``moves``).
        seconds: wall time.
    """

    board: str
    routed: bool
    requested: list[PartMoveInput]
    moved: list[str]
    misfits: list[str]
    before: PlacementKeyData | None
    after: PlacementKeyData | None
    moves: MovesData | None
    kept: bool
    write: WriteData | None = None
    seconds: float


def judge_board_moves(board: str | Path, request: MovesRequest, *, settings: KrtSettings) -> Outcome:
    """Apply ``request.moves`` to the copy ``board`` and write it only when the result is better.

    The answer is ``yes`` when the copy was written, ``no`` when a moved part does not fit, the result was not
    better (an equal key included), or a KiCad lock refused the write. A refused write's data is
    :class:`~kicad_skill.adapters.operations.results.RefusedData`, as for ``board apply-moves``.

    Raises:
        InputError: ``board`` is missing, or a move names a part the copy lacks or cannot move.
        ValueError: the roles name a part the copy does not have.
        KrtSourceError, ToolMissingError, KrtBuildError, ToolError, KicadCliError, ReportError: a routed copy could
            not be routed or checked (see :func:`~kicad_skill.adapters.operations.board_moves.apply_board_moves`).
    """
    started = time.monotonic()
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    text = read_text(pcb)
    geo = read_board(text)
    if is_routed(geo):
        return _judge_routed(pcb, replace(request, keep=Keep.BETTER), settings=settings, started=started)
    return _judge_unrouted(pcb, text, geo, request, started=started)


def _judge_routed(pcb: Path, request: MovesRequest, *, settings: KrtSettings, started: float) -> Outcome:
    outcome = apply_board_moves(pcb, request, settings=settings, force=True)
    moves = outcome.data
    if not isinstance(moves, MovesData):
        return Outcome(command=_COMMAND, answer=outcome.answer, data=moves)
    data = JudgeData(
        board=str(pcb),
        routed=True,
        requested=_requested(request),
        moved=moves.moved,
        misfits=moves.misfits,
        before=None,
        after=None,
        moves=moves,
        kept=moves.kept,
        seconds=_since(started),
    )
    return Outcome(command=_COMMAND, answer=outcome.answer, data=data)


def _judge_unrouted(pcb: Path, text: str, geo: BoardGeometry, request: MovesRequest, *, started: float) -> Outcome:
    decision = check_write(pcb, force=True)
    if not decision.allowed:
        return Outcome(command=_COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(decision)))
    given = request.order.given
    roles = derive_roles(geo, given=given)
    try:
        applied = apply_moves(text, request.moves, caps=decoupling_of(roles))
    except PlacementError as error:
        raise InputError(str(error)) from error
    moved = read_board(applied.text)
    before = placement_key(geo, roles=roles)
    after = placement_key(moved, roles=derive_roles(moved, given=given))
    data = JudgeData(
        board=str(pcb),
        routed=False,
        requested=_requested(request),
        moved=list(applied.moved),
        misfits=list(applied.misfits),
        before=PlacementKeyData.of(before),
        after=PlacementKeyData.of(after),
        moves=None,
        kept=False,
        seconds=0.0,
    )
    if applied.misfits or after.key() >= before.key():
        return Outcome(command=_COMMAND, answer=Answer.NO, data=data.model_copy(update={"seconds": _since(started)}))
    try:
        done = guarded_write(pcb, applied.text.encode("utf-8"), force=True)
    except WriteRefusedError as refused:
        return Outcome(command=_COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(refused.decision)))
    update = {"kept": True, "write": write_data(done.decision, done.summary), "seconds": _since(started)}
    return Outcome(command=_COMMAND, answer=Answer.YES, data=data.model_copy(update=update))


def _requested(request: MovesRequest) -> list[PartMoveInput]:
    """The request's moves as a moves file holds them; each came from one, so each fits its shape."""
    return [
        PartMoveInput(reference=move.reference, shift=move.shift, rotate=move.rotate, caps_along=move.caps_along)
        for move in request.moves
    ]


def _since(started: float) -> float:
    return round(time.monotonic() - started, 1)
