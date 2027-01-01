"""Place the reference labels of a whole board beside their own parts, and write the board through the guard.

The labels are placed as ``board place-auto`` places them
(:func:`~kicad_skill.adapters.operations.place_auto.label_run`): the strict limits first, then the relaxed ones
for a label that found no spot. A larger text height, stroke or silk clearance the board's project file asks for
holds under both (:func:`~kicad_skill.adapters.silk_rules.board_silk_limits`). Moving parts places only their own
labels again (``board apply-moves``); this command is for a board whose labels were never placed, or were placed
before parts moved by hand. They keep clear of what the board itself draws and leaves open in its mask too
(:mod:`kicad_skill.domain.pcb.board_ink`); a via the mask covers is only a second choice.

Only silkscreen text moves, so nothing is refilled or routed and KiCad is not run.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from pydantic import BaseModel

from kicad_skill.adapters.input_files import InputError, existing_file
from kicad_skill.adapters.kicad_files.board_as_read import BoardAsRead
from kicad_skill.adapters.kicad_files.guarded_write import check_write
from kicad_skill.adapters.operations.board_write import write_board
from kicad_skill.adapters.operations.place_auto import label_run
from kicad_skill.adapters.operations.results import (
    Answer,
    Outcome,
    RefusedData,
    Skipped,
    WriteData,
    seconds_since,
    write_data,
)
from kicad_skill.adapters.silk_rules import board_silk_limits
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.lint import labels_nearer_others
from kicad_skill.domain.pcb.lint_support import part_names

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from kicad_skill.domain.pcb.silk import SilkLimits

__all__ = ["LabelsData", "NameNearOther", "names_left", "place_board_labels"]

_COMMAND = "board place-labels"


class NameNearOther(BaseModel, frozen=True):
    """A name that reads as another part's.

    Attributes:
        name: the reference the label shows.
        nearer_to: the part it stands nearer to than to its own.
    """

    name: str
    nearer_to: str


class LabelsData(BaseModel, frozen=True):
    """What placing the labels did.

    Attributes:
        board: the board.
        placed: labels that got a spot (a label already at its spot counts).
        total: labels looked at: every shown reference label, or those of the references asked for.
        unchanged: references whose label found no spot that reads as their own part's; it stayed where it was. One
            that several parts have, or a part without one, is told with the part's place (``C1 at (25, 20)``).
        across: those of ``unchanged`` whose label lies across another text, line or label of the silkscreen: move
            or hide them. One that only stands nearer than the clearance is not among them.
        not_read: silkscreen and mask items whose ink cannot be told, one entry per kind and layer
            (``1 x barcode on F.SilkS``); a label may lie on one.
        nearer_other: those of ``unchanged`` whose label stands nearer another part than its own, so it reads as that
            part's (:func:`~kicad_skill.domain.pcb.lint.labels_nearer_others`, as ``reference-nearer-other`` measures).
        not_written: why nothing was written; empty when the board was.
        write: the write, when one happened.
        seconds: wall time.
    """

    board: str
    placed: int
    total: int
    unchanged: list[str]
    across: list[str]
    not_read: list[str]
    nearer_other: list[NameNearOther]
    not_written: str
    write: WriteData | None
    seconds: float


def place_board_labels(board: str | Path, *, refs: Sequence[str] = (), force: bool = False) -> Outcome:
    """Place the reference labels of ``board``: those of ``refs``, or every shown one when ``refs`` is empty.

    A reference in ``refs`` that several parts have means all of them; the name an answer gives one of them
    (``C1 at (25, 20)``) means that one.

    The labels that found a spot are written even when others found none. The answer is ``yes`` when every label
    looked at has its spot (written, or already standing there), ``no`` when one found none or the write was refused.

    Raises:
        InputError: ``board`` is missing or no ``.kicad_pcb``, a reference in ``refs`` is not on the board, or a
            silkscreen rule in the board's project file cannot be read.
        BoardFileError, BoardGeometryError: the file is not a whole board.
    """
    started = time.monotonic()
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    decision = check_write(pcb, force=force)
    if not decision.allowed:
        return Outcome(command=_COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(decision)))
    limits = board_silk_limits(pcb)
    read = BoardAsRead(pcb)
    text = read.text
    _check_refs(text, refs)
    labelled = label_run(text, limits=limits, refs=list(refs) if refs else None)
    labels = labelled.labels
    data = LabelsData(
        board=str(pcb),
        placed=labels.placed if labels else 0,
        total=labels.total if labels else 0,
        unchanged=list(labels.unchanged) if labels else [],
        across=list(labels.across) if labels else [],
        not_read=list(labels.not_read) if labels else [],
        nearer_other=_left_near_others(labelled.text, labels.unchanged) if labels and labels.unchanged else [],
        not_written="",
        write=None,
        seconds=0.0,
    )
    answer = Answer.NO if data.unchanged else Answer.YES
    if labelled.text == text:
        why = "no label found a spot" if data.unchanged else "every label already stands at its spot"
        return _answer(answer, data, started, not_written=why)
    wrote = write_board(read, labelled.text.encode("utf-8"), force=force)
    if not wrote.written:
        return wrote.refusal(_COMMAND)
    data = data.model_copy(update={"write": wrote.data})
    return _answer(answer, data, started, not_written="", skipped=wrote.skipped)


def names_left(text: str, limits: SilkLimits) -> tuple[str, ...]:
    """The references ``board place-labels`` would leave where they are on the board ``text``, sorted.

    It places the labels on the text and throws the result away, so it says before a board is written which names
    will find no place on it. Each label is one entry, named as ``unchanged`` of :class:`LabelsData` names it, so
    their number is right where several parts share a reference too. ``limits`` are the board's own
    (:func:`~kicad_skill.adapters.silk_rules.board_silk_limits`).

    Example:
        >>> from kicad_skill.domain.pcb.silk import SilkLimits
        >>> board = '''(kicad_pcb (gr_rect (start 0 0) (end {edge} {edge}) (layer "Edge.Cuts"))
        ...   (footprint "R" (layer "F.Cu") (at 3 3) (property "Reference" "R1" (at 0 0) (layer "F.SilkS"))
        ...     (fp_rect (start -2 -2) (end 2 2) (layer "F.CrtYd"))))'''
        >>> names_left(board.format(edge=6), SilkLimits()), names_left(board.format(edge=20), SilkLimits())
        (('R1',), ())
    """
    labels = label_run(text, limits=limits).labels
    return tuple(sorted(labels.unchanged)) if labels else ()


def _left_near_others(text: str, left: Sequence[str]) -> list[NameNearOther]:
    """Those of the names ``left`` behind on the board ``text`` that read as another part's, with that part."""
    board = read_board(text)
    names = part_names(board)
    near = labels_nearer_others(board)
    return [
        NameNearOther(name=names[one.part], nearer_to=names[one.nearer_to]) for one in near if names[one.part] in left
    ]


def _check_refs(text: str, refs: Sequence[str]) -> None:
    board = read_board(text)
    on_board = {*(fp.reference for fp in board.footprints), *part_names(board)}
    missing = [ref for ref in refs if ref not in on_board]
    if missing:
        msg = f"not on the board: {', '.join(missing)}"
        raise InputError(msg)


def _answer(
    answer: Answer, data: LabelsData, started: float, *, not_written: str, skipped: tuple[Skipped, ...] = ()
) -> Outcome:
    update = {"not_written": not_written, "seconds": seconds_since(started)}
    return Outcome(command=_COMMAND, answer=answer, data=data.model_copy(update=update), skipped=skipped)
