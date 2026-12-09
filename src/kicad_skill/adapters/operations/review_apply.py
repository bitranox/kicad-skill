"""``board apply-review``: write what a placement review proposed, once the user has looked at it.

A proposal folder (:mod:`~kicad_skill.adapters.operations.proposal`) lies beside its board, so the board is the
folder's sibling named in the report. Before anything else every input the review read (the board, its project
files, the roles file) must still hold the sha256 the report recorded: the moves are relative, so on a board that
changed since (routed, edited, another board put in its place) they would put parts where nobody judged them.

* **Untrimmed** (``changes.json`` holds the bytes the review wrote, its sha256 the report's): the judged board
  stored in the folder is written as it is, through the write guard, so what was judged is what is written and a
  routed board is not routed again. A stored board that is not the one the review judged (its sha256 differs) is
  refused.
* **Trimmed** (``changes.json`` changed: calls removed, reordered or edited): two calls (user decision D3). The
  first judges what is left again, call by call, on a fresh copy of the board, exactly as the review judged its
  calls (:func:`~kicad_skill.adapters.operations.placement_review.judge_again`), places an unrouted board's moved
  labels again, stores the result in the folder (:func:`~kicad_skill.adapters.operations.proposal.write_rejudged`),
  writes nothing to the board and answers ``no`` with the new keys. Every call must be judged better again; when
  one is not, nothing is stored and the answer names it. An empty list has nothing to judge. Then ``--accept``
  writes exactly the stored board, refused when ``changes.json`` changed again since, when the stored board or the
  inputs it was judged from are not the ones recorded, or when nothing is stored.

Every write goes through the write guard: a KiCad lock refuses it, and a tracked board with uncommitted changes is
refused unless ``force``.
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

from pydantic import BaseModel

from kicad_skill.adapters.kicad_cli.runner import find_kicad_cli
from kicad_skill.adapters.kicad_files.guarded_write import WriteRefusedError, guarded_write
from kicad_skill.adapters.krt.provision import provision
from kicad_skill.adapters.operations.place_auto import LabelData
from kicad_skill.adapters.operations.placement_review import judge_again, labelled_board, read_inputs
from kicad_skill.adapters.operations.proposal import (
    BoardKey,
    RejudgedRecord,
    changed_inputs,
    drop_rejudged,
    file_sha256,
    read_proposal,
    read_rejudged,
    write_rejudged,
)
from kicad_skill.adapters.operations.results import Answer, Outcome, RefusedData, WriteData, write_data

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.adapters.operations.proposal import Proposal

__all__ = ["ApplyReviewData", "ApplyStep", "apply_review"]

_COMMAND = "board apply-review"


class ApplyStep(str, Enum):
    """What one ``board apply-review`` call did; only ``written`` wrote the board, only ``rejudged`` stored one."""

    WRITTEN = "written"
    REJUDGED = "rejudged"
    INPUTS_CHANGED = "inputs-changed"
    STORED_CHANGED = "stored-changed"
    EMPTY = "empty"
    NOT_BETTER = "not-better"
    NOTHING_TO_ACCEPT = "nothing-to-accept"
    CHANGED_AGAIN = "changed-again"


class ApplyReviewData(BaseModel, frozen=True):
    """What ``board apply-review`` did.

    Attributes:
        proposal: the proposal folder.
        board: the board it applies to: the folder's sibling the report names.
        step: what this call did.
        trimmed: whether ``changes.json`` changed since the review wrote it.
        calls: the calls ``changes.json`` holds now.
        changed: the inputs whose sha256 differs from the report's, or that are missing (``inputs-changed``).
        not_better: the first call, counted from 1, that was not judged better again (``not-better``); else ``None``.
        routed: whether the board was judged routed.
        before: the board's key before the calls written or stored; ``None`` when none were.
        after: the key after them; ``None`` when none were.
        cumulative: the key after each of them.
        labels: the label run on the stored re-judged board (``rejudged``, unrouted); else ``None``.
        rejudged: the stored re-judged board (``rejudged``, and ``written`` from it with ``--accept``); else ``None``.
        write: the board write (``written``); else ``None``.
        seconds: wall time.
    """

    proposal: str
    board: str
    step: ApplyStep
    trimmed: bool
    calls: int
    changed: list[str]
    not_better: int | None
    routed: bool
    before: BoardKey | None
    after: BoardKey | None
    cumulative: list[BoardKey]
    labels: LabelData | None
    rejudged: str | None
    write: WriteData | None
    seconds: float


@dataclass(frozen=True)
class _Keys:
    """The keys of what was written or stored: before, after, and after each call."""

    before: BoardKey
    after: BoardKey
    cumulative: tuple[BoardKey, ...]


@dataclass(frozen=True)
class _Stored:
    """A board stored in the proposal folder, the sha256 it was judged with, its keys, and whether it is a re-judge."""

    board: Path
    sha256: str
    keys: _Keys
    rejudged: bool = False


@dataclass(frozen=True)
class _Call:
    """One call: the proposal as read, the board it applies to, and when the call started."""

    read: Proposal
    target: Path
    started: float


def apply_review(proposal: str | Path, *, settings: KrtSettings, accept: bool = False, force: bool = False) -> Outcome:
    """Write what the review in the folder ``proposal`` proposed, or judge a trimmed list again (see the module text).

    Args:
        proposal: the proposal folder.
        settings: the router build: it places an unrouted trimmed list's labels and judges a routed one.
        accept: write the re-judge an earlier call stored for the trimmed list as it is now.
        force: overwrite a tracked board with uncommitted changes (a ``.bak`` keeps them); a KiCad lock refuses
            whatever it says.

    Returns:
        ``yes`` when the board was written; ``no`` with ``data.step`` saying why not, a trimmed list judged again
        and stored (``rejudged``) included, or with the write guard's refusal (``RefusedData``).

    Raises:
        InputError: the folder is not a proposal, or a file in it is missing, too large or malformed; or a move of a
            trimmed list names a part the board lacks or cannot move.
        KicadCliError: kicad-cli is missing when a trimmed list of a routed board is judged.
        KrtSourceError, ToolMissingError, KrtBuildError, ToolError, ReportError: the router could not be built or
            run for a trimmed list.
        OSError: the stored re-judge could not be written or removed.
    """
    started = time.monotonic()
    read = read_proposal(proposal)
    call = _Call(read, read.folder.parent / read.report.board, started)
    changed = changed_inputs(read, read.folder.parent)
    if changed:
        return _answer(call, ApplyStep.INPUTS_CHANGED, changed=changed)
    if accept:
        return _accept(call, force=force)
    if read.trimmed:
        return _rejudge(call, settings=settings)
    report = read.report
    stored = _Stored(read.board, report.judged_sha256, _Keys(report.before, report.after, report.cumulative))
    return _write(call, stored, force=force)


def _accept(call: _Call, *, force: bool) -> Outcome:
    """Write the stored re-judge when it is the one of ``changes.json`` as it is now and of the review's inputs."""
    read = call.read
    stored = read_rejudged(read)
    if stored is None:
        return _answer(call, ApplyStep.NOTHING_TO_ACCEPT)
    record = stored.record
    if record.changes_sha256 != read.changes_sha256:
        return _answer(call, ApplyStep.CHANGED_AGAIN)
    if record.inputs != read.report.inputs:
        return _answer(call, ApplyStep.STORED_CHANGED)
    keys = _Keys(record.before, record.after, record.cumulative)
    board = _Stored(stored.board, record.board_sha256, keys, rejudged=True)
    return _write(call, board, force=force)


def _write(call: _Call, stored: _Stored, *, force: bool) -> Outcome:
    """Write the ``stored`` board to ``target`` byte for byte through the write guard, if it is the one judged.

    It is hashed a piece at a time first, so a file grown by hand is never read whole, and its bytes are hashed
    again as read, so a file changed between the two is not written.
    """
    if file_sha256(stored.board) != stored.sha256:
        return _answer(call, ApplyStep.STORED_CHANGED)
    content = stored.board.read_bytes()
    if hashlib.sha256(content).hexdigest() != stored.sha256:
        return _answer(call, ApplyStep.STORED_CHANGED)
    try:
        done = guarded_write(call.target, content, force=force)
    except WriteRefusedError as refused:
        return Outcome(command=_COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(refused.decision)))
    data = _data(call, ApplyStep.WRITTEN, keys=stored.keys)
    rejudged = str(stored.board) if stored.rejudged else None
    update = {"write": write_data(done.decision, done.summary), "rejudged": rejudged}
    return Outcome(command=_COMMAND, answer=Answer.YES, data=data.model_copy(update=update))


def _rejudge(call: _Call, *, settings: KrtSettings) -> Outcome:
    """Judge the trimmed list again on a fresh copy of the board, every call better again, and store the result."""
    read = call.read
    drop_rejudged(read)
    if not read.changes:
        return _answer(call, ApplyStep.EMPTY)
    if read.report.routed:
        find_kicad_cli()
    installation = provision(settings).installation
    roles = None if read.report.roles is None else str(read.folder.parent / read.report.roles)
    given = read_inputs(call.target, roles)
    judged = judge_again(given, read.changes, settings=settings)
    if len(judged.calls) < len(read.changes) or judged.before is None:
        return _answer(call, ApplyStep.NOT_BETTER, not_better=len(judged.calls) + 1)
    labels, board = labelled_board(installation, judged, routed=read.report.routed)
    record = RejudgedRecord(
        changes_sha256=read.changes_sha256,
        inputs=given.inputs,
        board_sha256=hashlib.sha256(board.encode("utf-8")).hexdigest(),
        routed=read.report.routed,
        before=judged.before,
        after=judged.cumulative[-1],
        cumulative=judged.cumulative,
    )
    stored = write_rejudged(read, record, board)
    keys = _Keys(record.before, record.after, record.cumulative)
    data = _data(call, ApplyStep.REJUDGED, keys=keys)
    update = {"labels": labels, "rejudged": str(stored.board)}
    return Outcome(command=_COMMAND, answer=Answer.NO, data=data.model_copy(update=update))


def _answer(
    call: _Call, step: ApplyStep, *, changed: list[str] | None = None, not_better: int | None = None
) -> Outcome:
    """A ``no`` for ``step``: nothing written and nothing stored."""
    data = _data(call, step, keys=None)
    update = {"changed": changed or [], "not_better": not_better}
    return Outcome(command=_COMMAND, answer=Answer.NO, data=data.model_copy(update=update))


def _data(call: _Call, step: ApplyStep, *, keys: _Keys | None) -> ApplyReviewData:
    """The call's data, the keys those of what it wrote or stored."""
    read = call.read
    return ApplyReviewData(
        proposal=str(read.folder),
        board=str(call.target),
        step=step,
        trimmed=read.trimmed,
        calls=len(read.changes),
        changed=[],
        not_better=None,
        routed=read.report.routed,
        before=None if keys is None else keys.before,
        after=None if keys is None else keys.after,
        cumulative=[] if keys is None else list(keys.cumulative),
        labels=None,
        rejudged=None,
        write=None,
        seconds=round(time.monotonic() - call.started, 1),
    )
