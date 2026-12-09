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
  first applies what is left, every call in order on a fresh copy of the board with no gate per call, and judges
  the list as a whole (user decision on lens finding F4): when the end result is better than the board as it is,
  an unrouted board's moved labels are placed again, the result is stored in the folder
  (:func:`~kicad_skill.adapters.operations.proposal.write_rejudged`) and the answer is ``no`` with its keys
  (``rejudged``); when it ends no better (an equal key included), its keys are shown and nothing is stored
  (``not-better``). An unrouted copy is judged by its placement key, a misfit counted in it; a routed copy routes
  each call's moved parts again, and a call leaving a part that does not fit cannot be routed, so nothing is stored
  and the call is named (``unfit``). An empty list has nothing to judge. Then ``--accept`` writes exactly the stored
  board, refused when ``changes.json`` changed again since, when the stored board or the inputs it was judged from
  are not the ones recorded, or when nothing is stored.

Every write goes through the write guard: a KiCad lock refuses it, and a tracked board with uncommitted changes is
refused unless ``force``.
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, replace
from enum import Enum
from typing import TYPE_CHECKING

from pydantic import BaseModel

from kicad_skill.adapters.kicad_cli.runner import find_kicad_cli
from kicad_skill.adapters.kicad_files.guarded_write import WriteRefusedError, guarded_write
from kicad_skill.adapters.kicad_files.text_files import read_text
from kicad_skill.adapters.krt.provision import provision
from kicad_skill.adapters.operations.board_moves import MovesData, MovesRequest, apply_board_moves, moves_request
from kicad_skill.adapters.operations.board_score import PlacementKeyData
from kicad_skill.adapters.operations.inputs import InputError
from kicad_skill.adapters.operations.llm_runner import agent_workspace
from kicad_skill.adapters.operations.place_auto import LabelData
from kicad_skill.adapters.operations.placement_review import JudgedCalls, labelled_board, read_inputs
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
from kicad_skill.adapters.operations.routing import stage_board
from kicad_skill.adapters.operations.routing_inputs import Keep, MovesInput, RoleFilesInput
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import apply_moves, decoupling_of
from kicad_skill.domain.pcb.placement_key import placement_key
from kicad_skill.domain.pcb.roles import derive_roles
from kicad_skill.domain.placement import PlacementError

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.adapters.operations.placement_review import ReviewInputs
    from kicad_skill.adapters.operations.proposal import ChangeCall, Proposal
    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.roles import Roles

__all__ = ["AppliedCalls", "ApplyReviewData", "ApplyStep", "Unfit", "apply_all", "apply_review"]

_COMMAND = "board apply-review"


class ApplyStep(str, Enum):
    """What one ``board apply-review`` call did; only ``written`` wrote the board, only ``rejudged`` stored one."""

    WRITTEN = "written"
    REJUDGED = "rejudged"
    INPUTS_CHANGED = "inputs-changed"
    STORED_CHANGED = "stored-changed"
    EMPTY = "empty"
    NOT_BETTER = "not-better"
    UNFIT = "unfit"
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
        unfit: the call, counted from 1, that left a part that does not fit on a routed board (``unfit``); else
            ``None``.
        routed: whether the board was judged routed.
        before: the board's key before the calls written, stored, or judged no better (``not-better``); ``None``
            when none were.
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
    unfit: int | None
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
    """Apply the trimmed list whole on a fresh copy of the board, and store the result when it ends better."""
    read = call.read
    drop_rejudged(read)
    if not read.changes:
        return _answer(call, ApplyStep.EMPTY)
    routed = read.report.routed
    if routed:
        find_kicad_cli()
    installation = provision(settings).installation
    given = read_inputs(call.target, _files(read))
    applied = apply_all(given, read.changes, routed=routed, settings=settings)
    if isinstance(applied, Unfit):
        return _answer(call, ApplyStep.UNFIT, unfit=applied.call)
    keys = _Keys(applied.before, applied.cumulative[-1], applied.cumulative)
    if _rank(keys.after) >= _rank(keys.before):
        return Outcome(command=_COMMAND, answer=Answer.NO, data=_data(call, ApplyStep.NOT_BETTER, keys=keys))
    judged = JudgedCalls(read.changes, applied.before, applied.cumulative, applied.moved, applied.text)
    labels, board = labelled_board(installation, judged, routed=routed)
    record = RejudgedRecord(
        changes_sha256=read.changes_sha256,
        inputs=given.inputs,
        board_sha256=hashlib.sha256(board.encode("utf-8")).hexdigest(),
        routed=routed,
        before=keys.before,
        after=keys.after,
        cumulative=keys.cumulative,
    )
    stored = write_rejudged(read, record, board)
    keys = _Keys(record.before, record.after, record.cumulative)
    data = _data(call, ApplyStep.REJUDGED, keys=keys)
    update = {"labels": labels, "rejudged": str(stored.board)}
    return Outcome(command=_COMMAND, answer=Answer.NO, data=data.model_copy(update=update))


def _answer(call: _Call, step: ApplyStep, *, changed: list[str] | None = None, unfit: int | None = None) -> Outcome:
    """A ``no`` for ``step``: nothing written and nothing stored."""
    data = _data(call, step, keys=None)
    update = {"changed": changed or [], "unfit": unfit}
    return Outcome(command=_COMMAND, answer=Answer.NO, data=data.model_copy(update=update))


@dataclass(frozen=True)
class AppliedCalls:
    """A change list applied whole: the key before it and after each call, the parts it moved, the board after it.

    Attributes:
        before: the board's key as given.
        cumulative: the key after each call, in order.
        moved: every part the calls moved, each once.
        text: the board after them.
    """

    before: BoardKey
    cumulative: tuple[BoardKey, ...]
    moved: tuple[str, ...]
    text: str


@dataclass(frozen=True)
class Unfit:
    """A routed board that could not take a call of the list: a part it moves does not fit, so it was not routed.

    Attributes:
        call: the call, counted from 1; the calls after it were not applied.
    """

    call: int


def apply_all(
    given: ReviewInputs, calls: Sequence[ChangeCall], *, routed: bool, settings: KrtSettings
) -> AppliedCalls | Unfit:
    """Apply ``calls`` (at least one) in order to a fresh copy of the board as ``given``, with no gate per call.

    An unrouted board is judged by its placement key after each call, with the roles derived from the board as that
    call left it (as ``board judge-moves`` derives them): a part a call leaves where it does not fit is counted in
    the key, and a later call may move it clear. A routed copy routes each call's moved parts again
    (:func:`~kicad_skill.adapters.operations.board_moves.apply_board_moves`, keeping its result whatever it scores);
    a call leaving a part that does not fit is refused before routing, so the list stops there (``unfit``).

    Raises:
        InputError: a move names a part the board lacks or cannot move.
        KrtSourceError, ToolMissingError, KrtBuildError, ToolError, KicadCliError, ReportError: a routed copy could
            not be routed or checked.
        ValueError: ``board apply-moves`` on the staged copy answered without a key after the call.
    """
    if routed:
        return _apply_routed(given, calls, settings=settings)
    text = given.text
    board = read_board(text)
    before = PlacementKeyData.of(placement_key(board, roles=_roles(board, given)))
    keys: list[BoardKey] = []
    moved: dict[str, None] = {}
    for call in calls:
        roles = _roles(board, given)
        try:
            applied = apply_moves(text, _moves(call, given).moves, caps=decoupling_of(roles))
        except PlacementError as error:
            raise InputError(str(error)) from error
        text, board = applied.text, read_board(applied.text)
        keys.append(PlacementKeyData.of(placement_key(board, roles=_roles(board, given))))
        moved.update(dict.fromkeys(applied.moved))
    return AppliedCalls(before=before, cumulative=tuple(keys), moved=tuple(moved), text=text)


def _apply_routed(given: ReviewInputs, calls: Sequence[ChangeCall], *, settings: KrtSettings) -> AppliedCalls | Unfit:
    """:func:`apply_all` on a routed board: each call through ``board apply-moves`` on a staged copy."""
    keys: list[BoardKey] = []
    befores: list[BoardKey] = []
    moved: dict[str, None] = {}
    with agent_workspace() as workspace:
        staged = stage_board(given.pcb, workspace.folder, given.text)
        for number, call in enumerate(calls, start=1):
            request = replace(_moves(call, given), keep=Keep.ALWAYS)
            data = apply_board_moves(staged, request, settings=settings, force=True).data
            if isinstance(data, MovesData) and data.misfits:
                return Unfit(call=number)
            if not isinstance(data, MovesData) or data.after is None:
                raise ValueError(f"board apply-moves gave no key after call {number} on the staged copy")
            befores.append(data.before)
            keys.append(data.after)
            moved.update(dict.fromkeys(data.moved))
        text = read_text(staged)
    return AppliedCalls(before=befores[0], cumulative=tuple(keys), moved=tuple(moved), text=text)


def _files(read: Proposal) -> RoleFilesInput:
    """The roles file and the netlist the review read, named relative to the board's folder as its report records."""
    folder = read.folder.parent
    report = read.report
    return RoleFilesInput(
        roles=None if report.roles is None else str(folder / report.roles),
        netlist=None if report.netlist is None else str(folder / report.netlist),
    )


def _moves(call: ChangeCall, given: ReviewInputs) -> MovesRequest:
    """``call``'s moves as a request, with the roles ``given`` read."""
    return replace(moves_request(MovesInput(moves=call.moves)), order=given.order)


def _roles(board: BoardGeometry, given: ReviewInputs) -> Roles:
    """``board``'s roles as ``board judge-moves`` derives them, with the roles ``given`` read."""
    return derive_roles(board, netlist=given.order.netlist, given=given.order.given)


def _rank(key: BoardKey) -> tuple[float, ...]:
    """A key's order, lower better: a placement key's five fields, or a routed key's."""
    return tuple(key.key) if isinstance(key, PlacementKeyData) else key.key()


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
        unfit=None,
        routed=read.report.routed,
        before=None if keys is None else keys.before,
        after=None if keys is None else keys.after,
        cumulative=[] if keys is None else list(keys.cumulative),
        labels=None,
        rejudged=None,
        write=None,
        seconds=round(time.monotonic() - call.started, 1),
    )
