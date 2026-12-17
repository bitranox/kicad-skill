"""Place the reference labels of a whole board beside their own parts, and write the board through the guard.

The labels are placed as ``board place-auto`` places them
(:func:`~kicad_skill.adapters.operations.place_auto.label_run`): the strict limits first, then the relaxed ones
for a label that found no spot. Moving parts places only their own labels again (``board apply-moves``); this
command is for a board whose labels were never placed, or were placed before parts moved by hand.

Only silkscreen text moves, so nothing is refilled or routed and KiCad is not run.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from pydantic import BaseModel

from kicad_skill.adapters.input_files import InputError, existing_file
from kicad_skill.adapters.kicad_files.guarded_write import WriteRefusedError, check_write, guarded_write
from kicad_skill.adapters.kicad_files.text_files import read_text
from kicad_skill.adapters.operations.place_auto import label_run
from kicad_skill.adapters.operations.results import Answer, Outcome, RefusedData, WriteData, seconds_since, write_data
from kicad_skill.domain.pcb.geometry import read_board

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

__all__ = ["LabelsData", "place_board_labels"]

_COMMAND = "board place-labels"


class LabelsData(BaseModel, frozen=True):
    """What placing the labels did.

    Attributes:
        board: the board.
        placed: labels that got a spot (a label already at its spot counts).
        total: labels looked at: every shown reference label, or those of the references asked for.
        unchanged: references whose label found no spot that reads as their own part's; it stayed where it was.
        not_written: why nothing was written; empty when the board was.
        write: the write, when one happened.
        seconds: wall time.
    """

    board: str
    placed: int
    total: int
    unchanged: list[str]
    not_written: str
    write: WriteData | None
    seconds: float


def place_board_labels(board: str | Path, *, refs: Sequence[str] = (), force: bool = False) -> Outcome:
    """Place the reference labels of ``board``: those of ``refs``, or every shown one when ``refs`` is empty.

    The labels that found a spot are written even when others found none. The answer is ``yes`` when every label
    looked at has its spot (written, or already standing there), ``no`` when one found none or the write was refused.

    Raises:
        InputError: ``board`` is missing or no ``.kicad_pcb``, or a reference in ``refs`` is not on the board.
        BoardFileError, BoardGeometryError: the file is not a whole board.
    """
    started = time.monotonic()
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    decision = check_write(pcb, force=force)
    if not decision.allowed:
        return Outcome(command=_COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(decision)))
    text = read_text(pcb)
    _check_refs(text, refs)
    labelled = label_run(text, refs=list(refs) if refs else None)
    labels = labelled.labels
    data = LabelsData(
        board=str(pcb),
        placed=labels.placed if labels else 0,
        total=labels.total if labels else 0,
        unchanged=list(labels.unchanged) if labels else [],
        not_written="",
        write=None,
        seconds=0.0,
    )
    answer = Answer.NO if data.unchanged else Answer.YES
    if labelled.text == text:
        why = "no label found a spot" if data.unchanged else "every label already stands at its spot"
        return _answer(answer, data, started, not_written=why)
    try:
        wrote = guarded_write(pcb, labelled.text.encode("utf-8"), force=force)
    except WriteRefusedError as refused:
        return Outcome(command=_COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(refused.decision)))
    data = data.model_copy(update={"write": write_data(wrote.decision, wrote.summary)})
    return _answer(answer, data, started, not_written="")


def _check_refs(text: str, refs: Sequence[str]) -> None:
    on_board = {fp.reference for fp in read_board(text).footprints}
    missing = [ref for ref in refs if ref not in on_board]
    if missing:
        msg = f"not on the board: {', '.join(missing)}"
        raise InputError(msg)


def _answer(answer: Answer, data: LabelsData, started: float, *, not_written: str) -> Outcome:
    update = {"not_written": not_written, "seconds": seconds_since(started)}
    return Outcome(command=_COMMAND, answer=answer, data=data.model_copy(update=update))
