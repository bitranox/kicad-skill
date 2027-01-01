"""``board apply-review``: write what a placement review proposed, once the user has looked at it.

A proposal folder (:mod:`~kicad_skill.adapters.operations.proposal`) lies beside its board, so the board is the
folder's sibling named in the report. Before anything else every input the review read (the board, its project
files, the roles file, the netlist) must still hold the sha256 the report recorded: the moves are relative, so on a
board that changed since (routed, edited, another board put in its place) they would put parts where nobody judged
them. A project file of the board added since is named too: a re-judge would read it, so its result could never
be accepted as made from the review's inputs.

* **Untrimmed** (``changes.json`` holds the calls the review wrote: encoded again as a review writes them, their
  sha256 is the report's, whatever line ends or spacing the file was saved with since): the judged board
  stored in the folder is written as it is, through the write guard, so what was judged is what is written and a
  routed board is not routed again. A stored board that is not the one the review judged (its sha256 differs) is
  refused.
* **Trimmed** (``changes.json`` changed: calls removed, reordered or edited): two calls (user decision D3). The
  first applies what is left, every call in order on a fresh copy of the board with no gate per call, and judges
  the list as a whole (user decision on lens finding F4): when the end result is better than the board as it is,
  the moved parts' labels are placed again, the result is stored in the folder
  (:func:`~kicad_skill.adapters.operations.proposal.write_rejudged`) and the answer is ``no`` with its keys
  (``rejudged``); when it ends no better (an equal key included), its keys are shown and nothing is stored
  (``not-better``). An unrouted copy is judged by its placement key after each call. A routed copy takes every
  call's moves first and is then routed once, every part the list moved routed again, and that end result is judged
  (user decision on final review finding 2). On either, a part the list leaves where it does not fit is named
  (``data.misfits``) and keeps the result from being stored, its keys shown all the same (``not-better``; user
  decision on dedicated review R3.1). A routed board is judged beside the unmoved board too, as
  ``board apply-moves`` judges it (:mod:`~kicad_skill.adapters.operations.moves_judge`).
  A routed block the list moved whole goes along with its tracks; one of which a call moved only some parts is
  routed again once, after the last call, before the nets that leave it. Tracks that come to lie on other copper
  keep the list from being routed at all (``data.copper_misfits``, ``not-better``; the key after it is then that of
  the board with the moves applied and the moved parts' nets left unrouted), a block that
  could not be routed again ends it (``block-not-whole``), and one with another fault is not stored
  (``not-better``). An empty list has nothing to judge. Then ``--accept`` writes
  exactly the stored board, refused when ``changes.json`` changed again since, when the stored board or the inputs
  it was judged from are not the ones recorded, or when nothing is stored.

A stored board on which a routed block lost something is not written (``block-not-whole``).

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

from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.kicad_cli.runner import find_kicad_cli
from kicad_skill.adapters.kicad_files.board_as_read import BoardAsRead
from kicad_skill.adapters.kicad_files.text_files import decoded_text, project_text
from kicad_skill.adapters.operations.block_guard import blocks_not_whole, require_intact_groups
from kicad_skill.adapters.operations.block_route import BlockData
from kicad_skill.adapters.operations.board_moves import (
    applied_calls,
    ground_given_way,
    moved_in_one_call,
    moves_request,
    place_moved_labels,
    unfit,
)
from kicad_skill.adapters.operations.board_score import BoardKey, KeyTrail, MoveScore, PlacementKeyData, board_score
from kicad_skill.adapters.operations.board_texts import texts_note
from kicad_skill.adapters.operations.board_write import write_board
from kicad_skill.adapters.operations.clear_loose import ClearedNet
from kicad_skill.adapters.operations.moves_judge import try_moves
from kicad_skill.adapters.operations.place_auto import LabelData, LabelledBoard
from kicad_skill.adapters.operations.placement_review import JudgedCalls, labelled_board, read_inputs
from kicad_skill.adapters.operations.proposal import (
    Rejudged,
    RejudgedRecord,
    changed_inputs,
    drop_rejudged,
    read_proposal,
    read_rejudged,
    write_rejudged,
)
from kicad_skill.adapters.operations.proposal_files import PROPOSAL_REPORT, file_sha256
from kicad_skill.adapters.operations.results import (
    Answer,
    Outcome,
    Skipped,
    WriteData,
    seconds_since,
)
from kicad_skill.adapters.operations.routed_moves import MovesRun
from kicad_skill.adapters.operations.routing_inputs import MovesInput, RoleFilesInput
from kicad_skill.domain.board import BoardFileError
from kicad_skill.domain.pcb.board_groups import may_hold_block_groups
from kicad_skill.domain.pcb.geometry import BoardGeometryError, read_board
from kicad_skill.domain.pcb.kept_blocks import MovedBlocks, moved_blocks
from kicad_skill.domain.pcb.lint_support import part_fits
from kicad_skill.domain.pcb.placement_key import placement_key
from kicad_skill.domain.sexpr import SexprError

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.adapters.operations.placement_review import ReviewInputs
    from kicad_skill.adapters.operations.proposal import ChangeCall, Proposal
    from kicad_skill.domain.pcb.block_moves import MovedBoard
    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.pcb.moves import BlockMove, PartMove
    from kicad_skill.domain.pcb.roles import Roles

__all__ = ["AppliedCalls", "ApplyReviewData", "ApplyStep", "apply_all", "apply_review"]

_COMMAND = "board apply-review"

#: What the key after a list was measured on whose moved copper lies on other copper, as no router ran.
_NOT_ROUTED = (
    "; nothing was routed: the key after the moves is that of the board with the moves applied and the moved parts' "
    "nets left unrouted"
)


class ApplyStep(str, Enum):
    """What one ``board apply-review`` call did; only ``written`` wrote the board, only ``rejudged`` stored one."""

    WRITTEN = "written"
    REJUDGED = "rejudged"
    INPUTS_CHANGED = "inputs-changed"
    STORED_CHANGED = "stored-changed"
    EMPTY = "empty"
    NOT_BETTER = "not-better"
    BLOCK_NOT_WHOLE = "block-not-whole"
    NOTHING_TO_ACCEPT = "nothing-to-accept"
    CHANGED_AGAIN = "changed-again"


class ApplyReviewData(BaseModel, frozen=True):
    """What ``board apply-review`` did.

    Attributes:
        proposal: the proposal folder.
        board: the board it applies to: the folder's sibling the report names.
        step: what this call did.
        trimmed: whether the calls ``changes.json`` holds differ from those the review wrote.
        calls: the calls ``changes.json`` holds now.
        changed: the inputs whose sha256 differs from the report's, or that are missing (``inputs-changed``).
        misfits: the parts a trimmed list moved that it leaves where they do not fit (``not-better``); else empty.
        copper_misfits: what the tracks and vias of a routed block a trimmed list moved lie on where they may not, and
            which moved copper lies on or too near to a thermal via of a heat part that stays or a locked ground via,
            one clause each (``not-better``; nothing was routed then); else empty.
        blocks: the routed blocks of which a trimmed list moved only some parts, by name, each routed again on its
            cut-out: what it came to. ``written`` is always false, as this call writes none of them.
        not_written: why a board was not written or stored, where the keys do not say it. ``block-not-whole``: what a
            routed block lost on it, or which block could not be routed again. ``not-better``: which tracks do not
            fit, the router run that failed after the moves or the fault of a block routed again, which count even when
            the key came out better, or how the list stands beside the unmoved board (``unmoved``), or why that one
            could not be routed. Else empty.
        deleted_ground: the ground vias that gave way to the copper of a block, moved or routed again, or to a pad
            of a moved part, on the stored board (``rejudged``), by net; else empty.
        routed: whether the board was judged routed.
        before: the board's key before the calls written, stored, or judged and not stored; ``None``
            when none were, a trimmed list with a block that could not be routed again included.
        after: the key after them; ``None`` where ``before`` is. With ``copper_misfits`` nothing was routed, and it is
            that of the board with the moves applied and the moved parts' nets left unrouted.
        unmoved: on a routed board, the key of the board without the moves, routed again the same way:
            what a trimmed list has to beat besides ``before``. ``None`` where it was not asked or could not be routed,
            and with ``accept``, which judges nothing.
        cumulative: the key after each of them; a routed trimmed list's one key, ``after``.
        labels: the label run on the stored re-judged board (``rejudged``): an unrouted board's moved parts' labels
            placed once the list was judged better, a routed one's after it was routed; else ``None``.
        rejudged: the stored re-judged board (``rejudged``, and ``written`` from it with ``--accept``); else ``None``.
        write: the board write (``written``); else ``None``.
        seconds: wall time.
        texts_note: what to do about the texts ``board place-texts`` printed and about those of the board itself, which
            stay where they are and may be false now; empty when the board holds none or nothing was written.
    """

    proposal: str
    board: str
    step: ApplyStep
    trimmed: bool
    calls: int
    changed: list[str]
    misfits: list[str]
    routed: bool
    before: BoardKey | None
    after: BoardKey | None
    cumulative: list[BoardKey]
    labels: LabelData | None
    rejudged: str | None
    write: WriteData | None
    seconds: float
    not_written: str = ""
    texts_note: str = ""
    copper_misfits: list[str] = []
    blocks: list[BlockData] = []
    deleted_ground: list[ClearedNet] = []
    unmoved: MoveScore | None = None


@dataclass(frozen=True)
class _Stored:
    """A board stored in the proposal folder, the sha256 it was judged with, its keys, and whether it is a re-judge."""

    board: Path
    sha256: str
    keys: KeyTrail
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
        settings: the router build: it judges a routed trimmed list.
        accept: write the re-judge an earlier call stored for the trimmed list as it is now.
        force: overwrite a tracked board with uncommitted changes (a ``.bak`` keeps them); a KiCad lock refuses
            whatever it says.

    Returns:
        ``yes`` when the board was written; ``no`` with ``data.step`` saying why not, a trimmed list judged again
        and stored (``rejudged``) included, or with the write guard's refusal (``RefusedData``).

    Raises:
        InputError: the folder is not a proposal, or a file in it is missing, too large or malformed; or a block group
            of the board is broken; or a move of a trimmed list names a part the board lacks or cannot move; or the
            report's ``routed`` is not what the board holds (a trimmed list is judged routed or not by the board
            itself).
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
        return _answer(call, ApplyStep.INPUTS_CHANGED, _Extras(changed=tuple(changed)))
    if accept:
        return _accept(call, force=force)
    if read.trimmed:
        return _rejudge(call, settings=settings)
    report = read.report
    stored = _Stored(read.board, report.judged_sha256, report.trail)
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
    board = _Stored(stored.board, record.board_sha256, record.trail, rejudged=True)
    return _write(call, board, force=force)


def _write(call: _Call, stored: _Stored, *, force: bool) -> Outcome:
    """Write the ``stored`` board to ``target`` through the write guard, if it is the one judged.

    Its bytes are written as they are, but for a member of the user's groups that names nothing on it.

    It is hashed a piece at a time first, so a file grown by hand is never read whole, and its bytes are hashed
    again as read, so a file changed between the two is not written. The board it replaces is hashed as read for the
    same reason, since the check of every input came earlier, and is checked against the stored one: a proposal judged
    by a version that knew no routed blocks can move a part of one and leave its tracks.
    """
    if file_sha256(stored.board) != stored.sha256:
        return _answer(call, ApplyStep.STORED_CHANGED)
    content = stored.board.read_bytes()
    if hashlib.sha256(content).hexdigest() != stored.sha256:
        return _answer(call, ApplyStep.STORED_CHANGED)
    read = BoardAsRead(call.target)
    report = call.read.report
    judged_from = next(entry.sha256 for entry in report.inputs if entry.name == report.board)
    if hashlib.sha256(read.content).hexdigest() != judged_from:
        return _answer(call, ApplyStep.INPUTS_CHANGED, _Extras(changed=(report.board,)))
    text = read.text
    unchecked: tuple[Skipped, ...] = ()
    if may_hold_block_groups(text):
        given = read_inputs(call.target, _files(call.read))
        unchecked = require_intact_groups(text, given.order.block_reading(read_board(text)))
        after = decoded_text(content)
        if lost := blocks_not_whole(text, after, moved=_moved_blocks(text, after)):
            return _answer(call, ApplyStep.BLOCK_NOT_WHOLE, _Extras(not_written=lost), skipped=unchecked)
    note = texts_note(content.decode("utf-8", "replace"))
    done = write_board(read, content, force=force)
    if not done.written:
        return done.refusal(_COMMAND, unchecked)
    rejudged = str(stored.board) if stored.rejudged else None
    extras = _Extras(write=done.data, rejudged=rejudged, texts_note=note)
    data = _data(call, ApplyStep.WRITTEN, keys=stored.keys, extras=extras)
    return Outcome(command=_COMMAND, answer=Answer.YES, data=data, skipped=(*unchecked, *done.skipped))


def _moved_blocks(before: str, after: str) -> MovedBlocks:
    """The blocks the board ``after`` moved; none when it cannot be read, which :func:`blocks_not_whole` then says."""
    try:
        return moved_blocks(before, after)
    except (SexprError, BoardFileError, BoardGeometryError):
        return MovedBlocks()


def _rejudge(call: _Call, *, settings: KrtSettings) -> Outcome:
    """Apply the trimmed list whole on a fresh copy of the board, and store the result when it ends better."""
    read = call.read
    drop_rejudged(read)
    if not read.changes:
        return _answer(call, ApplyStep.EMPTY)
    given = read_inputs(call.target, _files(read))
    unchecked = require_intact_groups(given.text, given.order.block_reading(given.board))
    routed = _routed(read, given)
    if routed:
        find_kicad_cli()
    applied = apply_all(given, read.changes, routed=routed, settings=settings)
    skipped = (*unchecked, *applied.skipped)
    keys = applied.trail
    extras = _Extras(
        misfits=applied.misfits,
        copper_misfits=applied.copper_misfits,
        blocks=applied.blocks,
        unmoved=applied.unmoved,
    )
    if applied.lost:
        extras = replace(extras, not_written=applied.lost)
        return _answer(call, ApplyStep.BLOCK_NOT_WHOLE, extras, keys=keys, skipped=skipped)
    # User decision: a list that ends with a part that does not fit is never stored, routed or not; the routed key
    # does not count a misfit at all, and the placement key counts it but can still come out better.
    if keys is None or applied.unfit or applied.misfits or not applied.better:
        extras = replace(extras, not_written=applied.unfit)
        return _answer(call, ApplyStep.NOT_BETTER, extras, keys=keys, skipped=skipped)
    if applied.labelled is not None:
        labelled = applied.labelled
    else:
        judged = JudgedCalls(read.changes, keys, applied.moved, applied.text)
        labelled = labelled_board(judged, routed=False, limits=given.silk)
    stored = _store(read, given, labelled.text, keys)
    extras = replace(extras, labels=labelled.labels, rejudged=str(stored.board), deleted_ground=applied.deleted_ground)
    return _answer(call, ApplyStep.REJUDGED, extras, keys=keys, skipped=skipped)


def _store(read: Proposal, given: ReviewInputs, board: str, keys: KeyTrail) -> Rejudged:
    """The re-judged ``board`` stored in the proposal for ``--accept``, with what it was judged from and by."""
    record = RejudgedRecord(
        changes_sha256=read.changes_sha256,
        inputs=given.inputs,
        board_sha256=hashlib.sha256(board.encode("utf-8")).hexdigest(),
        routed=given.routed,
        before=keys.before,
        after=keys.after,
        cumulative=keys.cumulative,
    )
    return write_rejudged(read, record, board)


def _answer(
    call: _Call,
    step: ApplyStep,
    extras: _Extras | None = None,
    *,
    keys: KeyTrail | None = None,
    skipped: tuple[Skipped, ...] = (),
) -> Outcome:
    """A ``no`` for ``step``: the board was not written."""
    data = _data(call, step, keys=keys, extras=_Extras() if extras is None else extras)
    return Outcome(command=_COMMAND, answer=Answer.NO, data=data, skipped=skipped)


@dataclass(frozen=True)
class AppliedCalls:
    """A change list applied whole: the keys, the parts it moved and left where they do not fit, the board after it.

    Attributes:
        trail: the board's key as given, then an unrouted board's key after each call, in order; a routed board's
            one key, after every part the list moved was routed again, or, with ``copper_misfits``, with their
            nets left unrouted; ``None`` when a block could not be routed again.
        moved: every part the calls moved, each once.
        misfits: the moved parts that do not fit on the board the list leaves.
        text: the board after them; a routed board routed, its moved parts' labels placed again.
        labelled: a routed board's label run after routing and the board it left (``text``); ``None`` for an
            unrouted board, whose labels are placed once the list is judged better.
        skipped: what routing a routed board again left as it was (``RoutedMoves.skipped``).
        copper_misfits: what moved copper lies on or too near to where it may not, on the board the list leaves.
        blocks: the blocks of which the list moved only some parts, each routed again.
        deleted_ground: the ground vias that gave way to a carried block, one routed again or a pad of a moved part.
        lost: what a routed block lost on ``text``, or why one could not be routed again; ``""`` for neither.
        unfit: why the board is not to be stored whatever its key: the copper that does not fit, the router run that
            failed after the moves, or the fault of a block routed again, or what the comparison with the unmoved board
            says; ``""`` for none. A part that does not fit is in ``misfits``.
        better: whether the board ended better: an unrouted one by its keys, a routed one as ``board apply-moves``
            judges (:func:`~kicad_skill.adapters.operations.moves_judge.judge_moves`); not asked of a routed board
            that is refused for something else.
        unmoved: the score of a routed board without the moves, routed again the same way, where that was asked.
    """

    trail: KeyTrail | None
    moved: tuple[str, ...]
    misfits: tuple[str, ...]
    text: str
    labelled: LabelledBoard | None = None
    skipped: tuple[Skipped, ...] = ()
    copper_misfits: tuple[str, ...] = ()
    blocks: tuple[BlockData, ...] = ()
    deleted_ground: tuple[ClearedNet, ...] = ()
    lost: str = ""
    unfit: str = ""
    better: bool = False
    unmoved: MoveScore | None = None


def apply_all(given: ReviewInputs, calls: Sequence[ChangeCall], *, routed: bool, settings: KrtSettings) -> AppliedCalls:
    """Apply ``calls`` (at least one) in order to a fresh copy of the board as ``given``, with no gate per call.

    Each call's moves go onto the board the call before left, each part with its decoupling caps and each block by
    name with its parts as that board's roles name them (derived as ``board judge-moves`` derives them). An unrouted
    board is judged by its placement key after each call: a part a call leaves where it does not fit is counted in
    the key, and a later call may move it clear; one the last call leaves there is named in ``misfits``. A routed
    board is routed once, after the last call: every part the list moved is routed again
    (:func:`~kicad_skill.adapters.operations.routed_moves.route_anew`, as ``board apply-moves`` routes them) and the
    result scored by ``board apply-moves``' key; a part left where it does not fit is routed too and named in
    ``misfits``.

    A call that takes all parts of a routed block takes its copper along. A block of which any call took only some
    parts is routed again, once, before the nets that leave it, whatever the other calls did with it
    (:meth:`~kicad_skill.domain.pcb.block_moves.MovedBoard.followed_by`). Copper of a block that lies on other copper
    after the last call ends the run before the router starts; what an earlier call left so and a later one cleared
    does not count. The ground vias in a carried block's way go where the last call left it, not at a place it passed.

    Raises:
        InputError: a move names a part the board lacks or cannot move, or a block the board's roles do not name.
        KrtSourceError, ToolMissingError, KrtBuildError, ToolError, KicadCliError, ReportError: a routed copy could
            not be routed or checked.
    """
    text, board = given.text, given.board
    before_roles = roles = _roles(board, given)
    keys: list[BoardKey] = []
    project = project_text(given.pcb)
    done: list[MovedBoard] = []
    passed: set[str] = set()
    for call in calls:
        applied = moved_in_one_call(text, _moves_of(call), roles, project=project, before=passed)
        done.append(applied)
        passed.update(applied.moved)
        text, board = applied.text, read_board(applied.text)
        roles = _roles(board, given)
        if not routed:
            keys.append(PlacementKeyData.of(placement_key(board, roles=roles)))
    left = applied_calls(done, project=project)
    misfits = tuple(ref for ref in left.moved if not part_fits(board, ref, overhang=roles.overhang))
    left = replace(left, misfits=misfits)
    if routed:
        return _routed_once(given, left, before_roles, settings=settings)
    before = PlacementKeyData.of(placement_key(given.board, roles=before_roles))
    lost = blocks_not_whole(given.text, text, moved=left.touched)
    trail = KeyTrail(before, tuple(keys))
    return AppliedCalls(
        trail=trail, moved=left.moved, misfits=left.misfits, text=text, lost=lost, better=trail.better()
    )


def _routed_once(given: ReviewInputs, left: MovedBoard, roles: Roles, *, settings: KrtSettings) -> AppliedCalls:
    """The routed board as the list ``left`` it routed again once, scored beside the board as ``given``.

    First each block the list took only some parts of, on its cut-out, then the nets of every moved part. With copper
    of a block on other copper nothing is routed, and the key after the list is that of the board as it stands then.
    """
    copper = tuple(misfit.message for misfit in left.copper_misfits)
    applied = AppliedCalls(trail=None, moved=left.moved, misfits=left.misfits, text=left.text, copper_misfits=copper)

    def key_of(text: str) -> MoveScore:
        return board_score(given.pcb, text.encode("utf-8"), frozenset(roles.grounds), necked=[], roles=roles)

    before = key_of(given.text)
    if copper:
        trail = KeyTrail(before, (key_of(left.text),))
        return replace(applied, trail=trail, unfit=unfit(left.misfits, copper) + _NOT_ROUTED)
    run = MovesRun(given.pcb, given.text, roles, order=given.order, settings=settings)
    tried = try_moves(run, left, before)
    again, routed, verdict = tried.again, tried.routed, tried.verdict
    applied = replace(applied, blocks=again.blocks, text=again.text, lost=tried.lost, skipped=tried.skipped)
    if routed is None:
        return applied
    labelled = place_moved_labels(routed.text, left.moved, limits=given.silk)
    # Two keys that say it themselves need no words; the caller shows them.
    said = tried.fault if verdict is None or verdict.as_it_was else verdict.why
    return replace(
        applied,
        trail=KeyTrail(before, (routed.score,)),
        text=labelled.text,
        labelled=labelled,
        deleted_ground=tuple(ground_given_way(left, again.text)),
        unfit=said,
        better=verdict is not None and not verdict.why,
        unmoved=tried.unmoved,
    )


def _routed(read: Proposal, given: ReviewInputs) -> bool:
    """Whether the board as read holds a track or a via; the report's ``routed`` must say the same.

    The report is no input whose sha256 is checked, so a ``routed`` edited by hand would have a routed board judged
    by its placement key, its tracks left as they were for the moved parts.

    Raises:
        InputError: the report's ``routed`` is not what the board holds.
    """
    routed = given.routed
    if routed != read.report.routed:
        holds = "holds a track or a via" if routed else "holds no track and no via"
        raise InputError(
            f"{read.folder / PROPOSAL_REPORT}: routed is {str(read.report.routed).lower()}, but the board {holds}"
        )
    return routed


def _files(read: Proposal) -> RoleFilesInput:
    """The roles file and the netlist the review read, named relative to the board's folder as its report records."""
    folder = read.folder.parent
    report = read.report
    return RoleFilesInput(
        roles=None if report.roles is None else str(folder / report.roles),
        netlist=None if report.netlist is None else str(folder / report.netlist),
    )


def _moves_of(call: ChangeCall) -> tuple[PartMove | BlockMove, ...]:
    """``call``'s moves, each checked as a moves file's is.

    Raises:
        InputError: a move moves nothing.
    """
    return moves_request(MovesInput(moves=call.moves)).moves


def _roles(board: BoardGeometry, given: ReviewInputs) -> Roles:
    """``board``'s roles as ``board judge-moves`` derives them, with the roles ``given`` read."""
    return given.order.roles(board)


@dataclass(frozen=True)
class _Extras:
    """What a step puts in the call's data beyond its keys; each field as :class:`ApplyReviewData` describes it."""

    changed: tuple[str, ...] = ()
    misfits: tuple[str, ...] = ()
    labels: LabelData | None = None
    rejudged: str | None = None
    write: WriteData | None = None
    not_written: str = ""
    texts_note: str = ""
    copper_misfits: tuple[str, ...] = ()
    blocks: tuple[BlockData, ...] = ()
    deleted_ground: tuple[ClearedNet, ...] = ()
    unmoved: MoveScore | None = None


def _data(call: _Call, step: ApplyStep, *, keys: KeyTrail | None, extras: _Extras) -> ApplyReviewData:
    """The call's data, the keys those of what it wrote or stored."""
    read = call.read
    return ApplyReviewData(
        proposal=str(read.folder),
        board=str(call.target),
        step=step,
        trimmed=read.trimmed,
        calls=len(read.changes),
        changed=list(extras.changed),
        misfits=list(extras.misfits),
        routed=read.report.routed,
        before=None if keys is None else keys.before,
        after=None if keys is None else keys.after,
        cumulative=[] if keys is None else list(keys.cumulative),
        labels=extras.labels,
        rejudged=extras.rejudged,
        write=extras.write,
        seconds=seconds_since(call.started),
        not_written=extras.not_written,
        texts_note=extras.texts_note,
        copper_misfits=list(extras.copper_misfits),
        blocks=list(extras.blocks),
        deleted_ground=list(extras.deleted_ground),
        unmoved=extras.unmoved,
    )
