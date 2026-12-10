"""The proposal folder a review leaves beside the design: the change list, its report, the judged result, renders.

A review never writes the design (design section 1, "A proposal, never a write"). It leaves a folder beside the
board, ``<stem>.review-<YYYYmmdd-HHMMSS>/`` (:func:`proposal_folder`), holding:

* ``changes.json`` (:data:`PROPOSAL_CHANGES`): the change list, one entry per judged call the review kept, each
  its own list of part moves in the shape ``board judge-moves`` reads (moves interact, so the calls stay as the
  agent ordered them);
* the judged board under the board's own file name: what ``board apply-review`` writes when the list is untouched;
* ``before.png`` and ``after.png``: the whole board as given and as judged;
* ``report.json`` (:data:`PROPOSAL_REPORT`), written last: the sha256 of every input file, the key before and after,
  the cumulative key after each call, the agent's run, the model, the time, the sha256 of the judged board, and the
  sha256 of ``changes.json`` as written, so a reader can tell a list the user has trimmed since (by its calls: the
  file saved again with other line ends or spacing is not trimmed).

When the user trims the list, ``board apply-review`` judges what is left again and stores the result in the
subfolder :data:`REJUDGED_FOLDER`: the re-judged board under the board's file name and its record
(:data:`REJUDGED_RECORD`, :class:`RejudgedRecord`), written last, which ``--accept`` writes from.

The user may edit ``changes.json`` (that is how a change is rejected) and anyone may edit the rest, so
:func:`read_proposal` and :func:`read_rejudged` read the JSON files as untrusted input: each behind a byte cap
checked as it is read, every count capped, every file name checked to stay inside the folder, and every problem a
typed :class:`~kicad_skill.adapters.operations.inputs.InputError`.
"""

from __future__ import annotations

import hashlib
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import TYPE_CHECKING, Annotated, Literal, NamedTuple, Protocol

from pydantic import AwareDatetime, BaseModel, Field, TypeAdapter, ValidationError, model_validator

from kicad_skill.adapters.kicad_cli.render import render_window
from kicad_skill.adapters.krt.router import PROJECT_SUFFIXES
from kicad_skill.adapters.operations.board_moves import parsed_json, validated
from kicad_skill.adapters.operations.board_score import BoardKey, KeyTrail, MoveScore, PlacementKeyData
from kicad_skill.adapters.operations.inputs import InputError
from kicad_skill.adapters.operations.llm_runner import MAX_RUN_CHARS, AgentRunData
from kicad_skill.adapters.operations.routing import stage_board
from kicad_skill.adapters.operations.routing_inputs import PartMoveInput
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.polygon import Box, Point
from kicad_skill.domain.pcb.render import RenderError

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

__all__ = [
    "MAX_CHANGES_BYTES",
    "MAX_CHANGE_CALLS",
    "MAX_MOVES_PER_CALL",
    "MAX_REJUDGED_BYTES",
    "MAX_REPORT_BYTES",
    "PROPOSAL_CHANGES",
    "PROPOSAL_REPORT",
    "REJUDGED_FOLDER",
    "REJUDGED_RECORD",
    "RENDER_AFTER",
    "RENDER_BEFORE",
    "BoardRender",
    "ChangeCall",
    "InputFile",
    "Proposal",
    "ProposalReport",
    "Rejudged",
    "RejudgedRecord",
    "ReviewedBoard",
    "changed_inputs",
    "changes_digest",
    "check_board_name",
    "drop_rejudged",
    "encode_changes",
    "file_sha256",
    "input_name",
    "project_files",
    "proposal_folder",
    "read_proposal",
    "read_rejudged",
    "write_proposal",
    "write_rejudged",
]

#: The change list's file name in a proposal folder.
PROPOSAL_CHANGES = "changes.json"

#: The report's file name in a proposal folder; written last, so a folder without it is incomplete.
PROPOSAL_REPORT = "report.json"

#: The whole board as given, and as judged.
RENDER_BEFORE = "before.png"
RENDER_AFTER = "after.png"

#: The most calls a change list holds. A person reads the list call by call before applying it, and each call of a
#: routed board is routed again when the list is judged (about 7 s on the small KRT test board, minutes on a dense
#: one), so a review keeps at most this many and reports the rest as cut.
MAX_CHANGE_CALLS = 32

#: The most moves one call holds: as many as one ``board judge-moves`` call takes (``MovesInput``).
MAX_MOVES_PER_CALL = 256

#: The largest ``changes.json`` read, in bytes: the largest list :func:`encode_changes` writes (32 calls of 256
#: moves, each with a 256-character reference, about 3.4 MB) fits under it.
MAX_CHANGES_BYTES = 4 << 20

#: The most bytes JSON writes for one character (``\\u0001``).
_JSON_CHAR_BYTES = 6

#: Room in a report for all but the run's texts: the input names (8 of 4096 characters), the stale outlines (64 of
#: 256), the keys and the indented structure (about 0.3 MB together at their bounds), with the rest left for a
#: routed key's narrowed ground nets, which only the board's own net names bound.
_REPORT_FRAME_BYTES = 1 << 20

#: The largest ``report.json`` read, in bytes. Its bulk is the agent's run, whose texts the run data bounds in number
#: and length (:data:`~kicad_skill.adapters.operations.llm_runner.MAX_RUN_CHARS`), so a report of any run fits, at
#: six bytes a character, while a file grown by hand is refused. :func:`write_proposal` checks a report against it
#: before writing anything.
MAX_REPORT_BYTES = _JSON_CHAR_BYTES * MAX_RUN_CHARS + _REPORT_FRAME_BYTES

#: The subfolder holding a trimmed list's re-judged board and its record.
REJUDGED_FOLDER = "rejudged"

#: The re-judge's record in :data:`REJUDGED_FOLDER`; written last, so a subfolder without it holds nothing stored.
REJUDGED_RECORD = "rejudged.json"

#: The largest re-judge record read, in bytes: its bulk is the keys after each call (at most 32, each a few hundred
#: bytes), so a cap far above that refuses only a file grown by hand.
MAX_REJUDGED_BYTES = 1 << 20

#: The most input files a report names: the board, its project files and the roles file.
_MAX_INPUTS = 8

#: How far past the board's outline a render reaches, mm, so the edge is drawn whole.
_RENDER_MARGIN = 2.0

#: Bytes hashed per read: a large file is hashed in pieces, never held whole.
_CHUNK = 1 << 20

_SHA256 = r"^[0-9a-f]{64}$"

#: A board's file name inside the proposal folder: no separator, no drive or stream colon, no control character.
_BOARD_NAME = r"^[^/\\:\x00-\x1f]+\.kicad_pcb$"

#: The board's file name as a report holds it: :data:`_BOARD_NAME`, at most 255 characters.
_BoardName = Annotated[str, Field(max_length=255, pattern=_BOARD_NAME)]

_BOARD_NAME_ADAPTER = TypeAdapter(_BoardName)


class ChangeCall(BaseModel, frozen=True, extra="forbid"):
    """One judged call of the change list: its part moves, applied in order.

    Attributes:
        moves: the moves, in the shape ``board judge-moves`` and ``board apply-moves`` read them.
    """

    moves: tuple[PartMoveInput, ...] = Field(min_length=1, max_length=MAX_MOVES_PER_CALL)


class _ChangeList(BaseModel, frozen=True, extra="forbid"):
    """``changes.json`` as read: the list, wrapped so a refusal names each problem by its place in the list."""

    calls: tuple[ChangeCall, ...] = Field(max_length=MAX_CHANGE_CALLS)


_CHANGES = TypeAdapter(tuple[ChangeCall, ...])


class InputFile(BaseModel, frozen=True, extra="forbid"):
    """One file the review read, as it was when the review started.

    Attributes:
        name: the file, relative to the board's folder when it lies there or below (with ``/``), else absolute.
        sha256: its content's SHA-256, lower-case hex.
    """

    name: str = Field(min_length=1, max_length=4096)
    sha256: str = Field(pattern=_SHA256)


class ProposalReport(BaseModel, frozen=True, extra="forbid"):
    """``report.json``: what a review judged, and how its run went.

    Attributes:
        kind: what was reviewed.
        board: the board's file name; the judged board is stored under it in the folder.
        inputs: every file the review read, as it was when the review started.
        routed: whether the board held a track or a via: its keys are then the routed ones (``MoveScore``), else
            placement keys (``PlacementKeyData``).
        before: the board's key as given.
        after: the judged board's key.
        cumulative: the key after each call of the change list, in order; the last is ``after``.
        stale_outlines: ground nets whose ``place`` pour outline was drawn for the parts' old positions and is
            carried unchanged (``route all`` pours a ground as its outline is drawn).
        roles: the roles file's name among ``inputs``; ``None`` when the review read none.
        netlist: the netlist's name among ``inputs``; ``None`` when the review read none.
        judged_sha256: the SHA-256 of the judged board as the review stored it.
        changes_sha256: the SHA-256 of ``changes.json`` as the review wrote it.
        run: how the agent's run went: its calls, denials, cost, turns, and whether it was cut off.
        model: the model the agent ran on.
        created: when the review started.
    """

    kind: Literal["placement"] = "placement"
    board: _BoardName
    inputs: tuple[InputFile, ...] = Field(min_length=1, max_length=_MAX_INPUTS)
    routed: bool
    before: BoardKey
    after: BoardKey
    cumulative: tuple[BoardKey, ...] = Field(min_length=1, max_length=MAX_CHANGE_CALLS)
    stale_outlines: tuple[Annotated[str, Field(max_length=256)], ...] = Field(default=(), max_length=64)
    roles: str | None = Field(default=None, max_length=4096)
    netlist: str | None = Field(default=None, max_length=4096)
    judged_sha256: str = Field(pattern=_SHA256)
    changes_sha256: str = Field(pattern=_SHA256)
    run: AgentRunData
    model: str = Field(max_length=64)
    created: AwareDatetime

    @model_validator(mode="after")
    def _one_kind_of_key(self) -> ProposalReport:
        """Every key is of the kind ``routed`` says (a routed board's keys and a placement key never compare), and
        ``after`` is the last of ``cumulative``."""
        _check_keys(self.after, self.cumulative, before=self.before, routed=self.routed)
        return self

    @property
    def trail(self) -> KeyTrail:
        """The key before the first call and after each."""
        return KeyTrail(self.before, self.cumulative)

    @model_validator(mode="after")
    def _board_and_roles_are_inputs(self) -> ProposalReport:
        """The board, the roles file and the netlist are among the inputs, so their sha256 is checked before anything
        is applied."""
        names = {entry.name for entry in self.inputs}
        named = (self.board, self.roles, self.netlist)
        missing = [name for name in named if name is not None and name not in names]
        if missing:
            raise ValueError(f"{', '.join(missing)} must be among the inputs")
        return self


def _check_keys(after: BoardKey, cumulative: Sequence[BoardKey], *, before: BoardKey, routed: bool) -> None:
    """Refuse the keys unless every one is of the kind ``routed`` says and ``after`` is the last of ``cumulative``.

    Raises:
        ValueError: a key of the other kind, or an ``after`` that is not the last key after each call.
    """
    kind = MoveScore if routed else PlacementKeyData
    if any(type(key) is not kind for key in (before, after, *cumulative)):
        raise ValueError(f"routed is {str(routed).lower()}, so every key must be a {kind.__name__}")
    if after != cumulative[-1]:
        raise ValueError("after must be the last of cumulative, the key after the last call")


@dataclass(frozen=True)
class Proposal:
    """A proposal folder as read.

    Attributes:
        folder: the folder.
        report: its report.
        changes: its change list as it is now, perhaps trimmed by the user.
        changes_sha256: the SHA-256 of ``changes.json`` as it is now.
    """

    folder: Path
    report: ProposalReport
    changes: tuple[ChangeCall, ...]
    changes_sha256: str

    @property
    def board(self) -> Path:
        """The judged board stored in the folder."""
        return self.folder / self.report.board

    @property
    def trimmed(self) -> bool:
        """Whether the calls ``changes.json`` holds differ from those the review wrote.

        Decided on the calls as read, encoded again as a review writes them: an editor that changes only line ends,
        the last line end or the spacing has trimmed nothing. :attr:`changes_sha256` stays the raw file's, so a
        stored re-judge is accepted only for the very file it was judged from.
        """
        return changes_digest(self.changes) != self.report.changes_sha256


def check_board_name(board: Path) -> None:
    """Refuse ``board`` unless a report can hold its file name, so a review is refused before its agent runs.

    Raises:
        InputError: the name holds a separator, a colon or a control character, or is longer than 255 characters.
    """
    try:
        _BOARD_NAME_ADAPTER.validate_python(board.name)
    except ValidationError:
        raise InputError(
            f"a proposal report cannot name the board {board.name!r}: rename it without '/', '\\', ':' or a control "
            "character, in at most 255 characters"
        ) from None


def proposal_folder(board: Path, now: datetime) -> Path:
    """Create the empty proposal folder ``<stem>.review-<YYYYmmdd-HHMMSS>`` beside ``board``, named for ``now``.

    The folder is created here, not later, so a review that cannot have one is refused before its agent runs, and
    two reviews of one board can never share one: the second to start in the same second is refused.

    Raises:
        InputError: the folder exists already, or cannot be created (the board's folder is not writable).
    """
    folder = board.with_name(f"{board.stem}.review-{now:%Y%m%d-%H%M%S}")
    try:
        folder.mkdir()
    except FileExistsError:
        raise InputError(f"{folder} exists already: another review started in the same second") from None
    except OSError as error:
        raise InputError(f"cannot create the proposal folder {folder}: {error.strerror}") from None
    return folder


def encode_changes(changes: Sequence[ChangeCall]) -> bytes:
    """``changes.json`` as a review writes it: the calls, two-space indented, one line end at the end."""
    return _CHANGES.dump_json(tuple(changes), indent=2) + b"\n"


def changes_digest(changes: Sequence[ChangeCall]) -> str:
    """The SHA-256 of ``changes.json`` as :func:`encode_changes` writes it: what the report records."""
    return hashlib.sha256(encode_changes(changes)).hexdigest()


def input_name(path: PurePath, board_dir: PurePath) -> str:
    """How a report names an input file: relative to ``board_dir`` (with ``/``) when it lies there or below.

    Example:
        >>> from pathlib import PurePosixPath as P
        >>> input_name(P("/p/b/x.kicad_pcb"), P("/p/b")), input_name(P("/r/roles.toml"), P("/p/b"))
        ('x.kicad_pcb', '/r/roles.toml')
    """
    try:
        return path.relative_to(board_dir).as_posix()
    except ValueError:
        return str(path)


def file_sha256(path: Path) -> str:
    """The SHA-256 of the file ``path``, read a piece at a time so a large file is never held whole.

    Raises:
        OSError: ``path`` is not a regular file (a missing one, a folder, a device or a pipe), or cannot be read.
    """
    if not path.is_file():
        raise FileNotFoundError(f"{path} is not a regular file")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while piece := stream.read(_CHUNK):
            digest.update(piece)
    return digest.hexdigest()


def project_files(board: Path) -> list[Path]:
    """The board's project files that exist as files now (``.kicad_pro``, ``.kicad_dru``): a review's inputs."""
    candidates = (board.with_suffix(suffix) for suffix in PROJECT_SUFFIXES if suffix != board.suffix)
    return [path for path in candidates if path.is_file()]


def changed_inputs(proposal: Proposal, board_dir: Path) -> list[str]:
    """The input files of ``proposal`` that are missing from ``board_dir`` or differ from what the review read, then
    the board's project files there that the review did not read (created since).

    A file that cannot be read counts as changed: the moves are relative, so they must not be applied to a design
    whose state is not known. A project file created since is a change too: a re-judge reads it as an input, so
    ``--accept`` would refuse every re-judge as made from other inputs than the review's.
    """
    changed: list[str] = []
    for entry in proposal.report.inputs:
        try:
            same = file_sha256(board_dir / entry.name) == entry.sha256
        except OSError:
            same = False
        if not same:
            changed.append(entry.name)
    named = {entry.name for entry in proposal.report.inputs}
    added = project_files(board_dir / proposal.report.board)
    return changed + [path.name for path in added if path.name not in named]


class BoardRender(Protocol):
    """What draws a board's window into a PNG: :func:`~kicad_skill.adapters.kicad_cli.render.render_window`."""

    def __call__(self, board: Path, box: tuple[float, float, float, float], out: Path, /, *, mark_centre: bool) -> Path:
        """Write the PNG ``out`` and return it; ``mark_centre`` draws a cross at the window's centre."""
        ...


@dataclass(frozen=True)
class ReviewedBoard:
    """The board a review was given and the one it judged.

    Attributes:
        path: the board file; its project files are put beside each board drawn.
        before: the board as given.
        judged: the judged board.
    """

    path: Path
    before: str
    judged: str


def write_proposal(
    folder: Path,
    *,
    report: ProposalReport,
    changes: Sequence[ChangeCall],
    board: ReviewedBoard,
    render: BoardRender = render_window,
) -> Proposal:
    """Write the proposal into the empty ``folder``: the change list, the judged board, both renders, the report last.

    Args:
        folder: the folder :func:`proposal_folder` created.
        report: the report; its ``changes_sha256`` is :func:`changes_digest` of ``changes``.
        changes: the change list.
        board: the board file, the board as given and the judged board.
        render: draws a board's window into a PNG (:func:`~kicad_skill.adapters.kicad_cli.render.render_window`),
            asked to leave the centre cross out: a whole board has no one place to mark.

    Raises:
        ValueError: ``report`` names another change list than ``changes``, or another judged board than
            ``board.judged``, or it is larger than :data:`MAX_REPORT_BYTES`, so it could not be read back; each is
            refused before anything is written.
        KicadCliError, RenderError: a board could not be drawn.
        OSError: a file could not be written.
    """
    files = _proposal_files(report, changes, board)
    (folder / PROPOSAL_CHANGES).write_bytes(files.changes)
    (folder / report.board).write_bytes(files.judged)
    _render_both(folder, board, render)
    (folder / PROPOSAL_REPORT).write_bytes(files.report)
    return Proposal(folder=folder, report=report, changes=tuple(changes), changes_sha256=report.changes_sha256)


class _ProposalFiles(NamedTuple):
    """The bytes a proposal is written with: its change list, its judged board, its report."""

    changes: bytes
    judged: bytes
    report: bytes


def _proposal_files(report: ProposalReport, changes: Sequence[ChangeCall], board: ReviewedBoard) -> _ProposalFiles:
    """The bytes of the proposal's files, each checked against the report before anything is written.

    Raises:
        ValueError: as :func:`write_proposal` says.
    """
    encoded = encode_changes(changes)
    if hashlib.sha256(encoded).hexdigest() != report.changes_sha256:
        raise ValueError("the report's changes_sha256 is not the digest of the change list it is written with")
    judged = board.judged.encode("utf-8")
    if hashlib.sha256(judged).hexdigest() != report.judged_sha256:
        raise ValueError("the report's judged_sha256 is not the digest of the judged board it is written with")
    report_bytes = report.model_dump_json(indent=2).encode("utf-8") + b"\n"
    if len(report_bytes) > MAX_REPORT_BYTES:
        raise ValueError(f"the report is {len(report_bytes)} bytes, larger than the {MAX_REPORT_BYTES} it is read with")
    return _ProposalFiles(encoded, judged, report_bytes)


def _render_both(folder: Path, board: ReviewedBoard, render: BoardRender) -> None:
    """The board as given and as judged, each drawn whole into ``folder``, each from a copy beside its project.

    Both are drawn in one window (:func:`_board_box` of both), so the two pictures line up part for part.
    """
    box = _board_box(board.before, board.judged)
    with tempfile.TemporaryDirectory(prefix="kicad_skill_proposal_") as tmp:
        for name, text in ((RENDER_BEFORE, board.before), (RENDER_AFTER, board.judged)):
            staged = Path(tmp) / name
            staged.mkdir()
            render(stage_board(board.path, staged, text), box, folder / name, mark_centre=False)


def _board_box(*texts: str) -> tuple[float, float, float, float]:
    """The window a whole-board render shows: the outline's box and every courtyard's, of each board, with a margin.

    A part may stand past the edge (an overhang part, or one a move put there), so the outline alone could crop it
    out of the picture the user judges the proposal by.

    Raises:
        RenderError: no board has an outline or a part.
    """
    corners: list[Box] = []
    for text in texts:
        geo = read_board(text)
        corners += [] if geo.outline is None else [geo.outline.box]
        corners += [fp.courtyard_box for fp in geo.footprints]
    if not corners:
        raise RenderError("the board has no outline and no part to draw")
    box = Box.around(Point(x, y) for c in corners for x, y in ((c.x0, c.y0), (c.x1, c.y1)))
    return (box.x0 - _RENDER_MARGIN, box.y0 - _RENDER_MARGIN, box.x1 + _RENDER_MARGIN, box.y1 + _RENDER_MARGIN)


def read_proposal(folder: str | Path) -> Proposal:
    """The proposal in ``folder``, read as untrusted input.

    Raises:
        InputError: the folder is missing; ``report.json`` or ``changes.json`` is missing, larger than its cap, not
            JSON or does not fit its shape (one ``field: reason`` per problem); or the judged board is missing.
    """
    resolved = Path(folder).expanduser().resolve()
    if not resolved.is_dir():
        raise InputError(f"proposal {resolved} is not a folder")
    report_file = resolved / PROPOSAL_REPORT
    report = validated(ProposalReport, _capped_json(report_file, MAX_REPORT_BYTES).value, source=report_file)
    listed = _capped_json(resolved / PROPOSAL_CHANGES, MAX_CHANGES_BYTES)
    changes = validated(_ChangeList, {"calls": listed.value}, source=resolved / PROPOSAL_CHANGES).calls
    digest = hashlib.sha256(listed.raw).hexdigest()
    proposal = Proposal(folder=resolved, report=report, changes=changes, changes_sha256=digest)
    if not proposal.board.is_file():
        raise InputError(f"proposal {resolved} holds no judged board {report.board}")
    return proposal


class RejudgedRecord(BaseModel, frozen=True, extra="forbid"):
    """``rejudged/rejudged.json``: a trimmed change list judged again, kept for ``board apply-review --accept``.

    Attributes:
        changes_sha256: the SHA-256 of ``changes.json`` as it was judged.
        inputs: the input files as the re-judge read them.
        board_sha256: the SHA-256 of the re-judged board stored beside the record.
        routed: whether the board held a track or a via, which decides the kind of every key.
        before: the board's key before the first call.
        after: the key after the last call.
        cumulative: the key after each call, in order (a routed board's one key, after the whole list was
            routed once); the last is ``after``.
    """

    changes_sha256: str = Field(pattern=_SHA256)
    inputs: tuple[InputFile, ...] = Field(min_length=1, max_length=_MAX_INPUTS)
    board_sha256: str = Field(pattern=_SHA256)
    routed: bool
    before: BoardKey
    after: BoardKey
    cumulative: tuple[BoardKey, ...] = Field(min_length=1, max_length=MAX_CHANGE_CALLS)

    @model_validator(mode="after")
    def _one_kind_of_key(self) -> RejudgedRecord:
        """Every key is of the kind ``routed`` says, and ``after`` is the last of ``cumulative``."""
        _check_keys(self.after, self.cumulative, before=self.before, routed=self.routed)
        return self

    @property
    def trail(self) -> KeyTrail:
        """The key before the first call and after each."""
        return KeyTrail(self.before, self.cumulative)


@dataclass(frozen=True)
class Rejudged:
    """A stored re-judge as read.

    Attributes:
        record: its record.
        board: the re-judged board file.
    """

    record: RejudgedRecord
    board: Path


def write_rejudged(proposal: Proposal, record: RejudgedRecord, board: str) -> Rejudged:
    """Store ``board``, a trimmed list's re-judged board, and its ``record`` in the proposal, the record last.

    A re-judge stored before is removed first: only the last one can be accepted.

    Raises:
        ValueError: ``record`` names another board than ``board``.
        OSError: a file could not be written.
    """
    encoded = board.encode("utf-8")
    if hashlib.sha256(encoded).hexdigest() != record.board_sha256:
        raise ValueError("the record's board_sha256 is not the digest of the board it is stored with")
    drop_rejudged(proposal)
    folder = proposal.folder / REJUDGED_FOLDER
    folder.mkdir()
    (folder / proposal.report.board).write_bytes(encoded)
    (folder / REJUDGED_RECORD).write_bytes(record.model_dump_json(indent=2).encode("utf-8") + b"\n")
    return Rejudged(record=record, board=folder / proposal.report.board)


def read_rejudged(proposal: Proposal) -> Rejudged | None:
    """The re-judge stored in ``proposal``, read as untrusted input; ``None`` when none is stored.

    A subfolder without its record holds nothing stored: the record is written last.

    Raises:
        InputError: the record cannot be read, is larger than its cap, is not JSON or does not fit its shape; or the
            re-judged board is missing.
    """
    folder = proposal.folder / REJUDGED_FOLDER
    record_file = folder / REJUDGED_RECORD
    try:
        record_file.lstat()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise InputError(f"cannot read {record_file}: {error.strerror}") from None
    record = validated(RejudgedRecord, _capped_json(record_file, MAX_REJUDGED_BYTES).value, source=record_file)
    board = folder / proposal.report.board
    if not board.is_file():
        raise InputError(f"{folder} holds no re-judged board {proposal.report.board}")
    return Rejudged(record=record, board=board)


def drop_rejudged(proposal: Proposal) -> None:
    """Remove the re-judge stored in ``proposal``, if one is.

    Raises:
        OSError: it could not be removed.
    """
    try:
        shutil.rmtree(proposal.folder / REJUDGED_FOLDER)
    except FileNotFoundError:
        return


class _CappedJson(NamedTuple):
    """A JSON file read under its cap: its bytes, and the value they hold."""

    raw: bytes
    value: object


def _capped_json(path: Path, cap: int) -> _CappedJson:
    """The bytes of the JSON file ``path`` and what they hold; no more than ``cap + 1`` bytes are ever read.

    Raises:
        InputError: the file is missing, not a regular file or unreadable, larger than ``cap`` bytes, holds more
            values than any file a review writes, nests too deep, or is not UTF-8 or not JSON
            (:func:`~kicad_skill.adapters.operations.board_moves.parsed_json`).
    """
    if not path.is_file():
        raise InputError(f"{path} is missing or not a regular file")
    try:
        with path.open("rb") as stream:
            raw = stream.read(cap + 1)
    except OSError as error:
        raise InputError(f"cannot read {path}: {error.strerror}") from None
    if len(raw) > cap:
        raise InputError(f"{path} is larger than {cap} bytes")
    return _CappedJson(raw, parsed_json(raw, source=path))
