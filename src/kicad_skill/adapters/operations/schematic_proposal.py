"""The proposal folder a schematic review leaves beside the root sheet: the change list, its report, the judged sheets.

A review never writes the design (design section 1, "A proposal, never a write"). It leaves a folder beside the
real root sheet, ``<stem>.review-<YYYYmmdd-HHMMSS>/`` (:func:`~.proposal_files.proposal_folder`), holding:

* ``changes.json`` (:data:`~.proposal_files.PROPOSAL_CHANGES`): the change list the review kept, a whole list in
  the shape of ``sheet-changes.json`` (it starts as a copy of the approved list, F13);
* ``judged/`` (:data:`JUDGED_FOLDER`): the judged sheets, the root's project and the generator's receipt, as the
  judge's run wrote them: what ``schematic apply-review`` writes when the list is untouched;
* ``before.pdf`` and ``after.pdf``: every sheet of the approved drawing and of the judged one, one page a sheet;
* ``report.json`` (:data:`~.proposal_files.PROPOSAL_REPORT`), written last (:class:`SchematicReport`): the SHA-256
  of every input file, the generator's setup, the key before and after, the judged files with their SHA-256, the
  SHA-256 of ``changes.json`` as written, the agent's run, the model and the time.

The inputs (:func:`schematic_inputs`) are what the generator's drawing depends on that a person can change: every
sheet in the real root's folder, the root's project, ``sheet-changes.json`` beside the root, the approved list, the
board's netlist and every file the generator's argv names (its script). ``schematic apply-review`` refuses when one
of them changed since (:func:`changed_schematic_inputs`): the entries are relative to the generator's output.

When the user trims the list, ``schematic apply-review`` judges what is left again and stores the result in
``rejudged/`` (:func:`write_schematic_rejudged`): the re-judged files and their record
(:class:`SchematicRejudgedRecord`), written last, which ``--accept`` writes from.

The user may edit ``changes.json`` (that is how a change is rejected) and anyone may edit the rest, so
:func:`read_schematic_proposal` and :func:`read_schematic_rejudged` read the JSON files as untrusted input: each
behind a byte cap checked as it is read, every count capped, every stored file named by a bare name and checked
against its SHA-256, and every problem a typed :class:`~kicad_skill.adapters.input_files.InputError`.

The module is the schematic side's own (D-M3-8): it shares the folder layout and the input hashing with the board
review through ``proposal_files``, never through ``proposal``, whose board report and renderer it does not need.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal, Protocol, TypeVar

from pydantic import AfterValidator, AwareDatetime, BaseModel, Field, StringConstraints, model_validator

from kicad_skill.adapters.input_files import InputError, validated
from kicad_skill.adapters.kicad_cli.render import schematic_pdf
from kicad_skill.adapters.kicad_files.drag_receipt import RECEIPT
from kicad_skill.adapters.kicad_files.sheet_changes import (
    MAX_SHEET_CHANGES_BYTES,
    SHEET_CHANGES,
    AnyEntry,
    SheetChangeEntry,
    SheetChangesFile,
    SheetFile,
)
from kicad_skill.adapters.operations.llm_runner import MAX_RUN_CHARS, AgentRunData
from kicad_skill.adapters.operations.proposal_files import (
    MAX_INPUT_NAME,
    PROPOSAL_CHANGES,
    PROPOSAL_REPORT,
    REJUDGED_FOLDER,
    REJUDGED_RECORD,
    SHA256_PATTERN,
    InputFile,
    drop_rejudged_folder,
    file_sha256,
    input_name,
    read_capped_json,
)
from kicad_skill.adapters.operations.schematic_judge import MAX_ARGS, GeneratorRun, GeneratorSetup, SchematicKey
from kicad_skill.domain.write_guard import is_design_sheet

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

__all__ = [
    "JUDGED_FOLDER",
    "MAX_INPUTS",
    "MAX_REJUDGED_BYTES",
    "MAX_REPORT_BYTES",
    "MAX_SHEETS",
    "MAX_STORED",
    "PDF_AFTER",
    "PDF_BEFORE",
    "ReviewedDrawing",
    "SchematicInputs",
    "SchematicProposal",
    "SchematicRejudged",
    "SchematicRejudgedRecord",
    "SchematicRender",
    "SchematicReport",
    "StoredFile",
    "at_most",
    "changed_schematic_inputs",
    "drop_schematic_rejudged",
    "encode_entries",
    "entries_digest",
    "judged_files",
    "read_schematic_proposal",
    "read_schematic_rejudged",
    "schematic_inputs",
    "setup_path",
    "write_schematic_proposal",
    "write_schematic_rejudged",
]

#: Every sheet of the approved drawing and of the judged one, one PDF page a sheet.
PDF_BEFORE = "before.pdf"
PDF_AFTER = "after.pdf"

#: The subfolder holding the judged sheets, the root's project and the receipt.
JUDGED_FOLDER = "judged"

#: The most sheets a review reads in the real root's folder, and stores of a judged run. A design drawn by a
#: generator has tens of sheets (pwm: seven); a folder holding more is refused before the agent runs.
MAX_SHEETS = 256

#: The most input files a report names: the folder's sheets, the root's project, the list beside the root, the
#: approved list, the netlist and one file per argument of the generator's argv.
MAX_INPUTS = MAX_SHEETS + 4 + MAX_ARGS

#: The most files a proposal stores of a judged run: its sheets, the root's project, the receipt.
MAX_STORED = MAX_SHEETS + 2

#: The most bytes JSON writes for one character (``\\u0001``).
_JSON_CHAR_BYTES = 6

#: The longest bare file name, in characters.
_MAX_FILE_NAME = 255

#: A report's input names at their bound (each name, its hash and the JSON around it).
_INPUTS_BYTES = MAX_INPUTS * (_JSON_CHAR_BYTES * MAX_INPUT_NAME + 128)

#: A report's stored files at their bound.
_STORED_BYTES = MAX_STORED * (_JSON_CHAR_BYTES * _MAX_FILE_NAME + 128)

#: The setup's argv and paths, and the report's netlist and approved names, at their bound.
_SETUP_BYTES = (MAX_ARGS + 6) * (_JSON_CHAR_BYTES * MAX_INPUT_NAME + 16)

#: The keys, the model, the time and the indented structure around everything.
_FRAME_BYTES = 64 << 10

#: The largest ``report.json`` read, in bytes: the sum of every field's bound, each of the character JSON writes
#: widest (about 16.4 MB; the agent's run 6.2 MB of it), so any report a review writes reads back.
MAX_REPORT_BYTES = _JSON_CHAR_BYTES * MAX_RUN_CHARS + _INPUTS_BYTES + _STORED_BYTES + _SETUP_BYTES + _FRAME_BYTES

#: The largest re-judge record read, in bytes: its inputs and stored files at their bound (about 8.5 MB).
MAX_REJUDGED_BYTES = _INPUTS_BYTES + _STORED_BYTES + _FRAME_BYTES

#: A character that makes a name more than a bare file name: a separator, a drive or stream colon, a control.
_NOT_BARE = re.compile(r"[/\\:\x00-\x1f]")

_T = TypeVar("_T")


def _bare(value: str) -> str:
    """Refuse a name that is a path or a folder reference, so a stored file stays inside its folder."""
    if value in {".", ".."} or _NOT_BARE.search(value):
        raise ValueError("must be a bare file name: no '/', '\\', ':' or control character, and not '.' or '..'")
    return value


_FileName = Annotated[str, StringConstraints(min_length=1, max_length=_MAX_FILE_NAME), AfterValidator(_bare)]


class StoredFile(BaseModel, frozen=True, extra="forbid"):
    """A file a proposal stores of a judged run.

    Attributes:
        name: its bare file name in the folder it is stored in.
        sha256: its content's SHA-256, lower-case hex.
    """

    name: _FileName
    sha256: str = Field(pattern=SHA256_PATTERN)


def _check_judged(files: Sequence[StoredFile], root: str) -> None:
    """Refuse stored files whose names repeat, or whose first is not the root sheet ``root``.

    Raises:
        ValueError: a name repeats, or the first file is not ``root``.
    """
    names = [file.name for file in files]
    if len(set(names)) != len(names):
        raise ValueError("the judged files' names must not repeat")
    if names[0] != root:
        raise ValueError(f"the first judged file must be the root sheet {root}")


class SchematicReport(BaseModel, frozen=True, extra="forbid"):
    """``report.json`` of a schematic review: what it judged, and how its run went.

    Attributes:
        kind: what was reviewed.
        root: the root sheet's file name; the judged root is stored under it in :data:`JUDGED_FOLDER`.
        setup: how the generator was run: its argv and working folder, the real root, the netlist, the approved
            list, the timeout. A re-judge runs it the same way.
        inputs: every file the review read, as it was when the review started (:func:`schematic_inputs`).
        netlist: the netlist's name among ``inputs``.
        approved: the approved list's name among ``inputs``; ``None`` when the setup names none.
        before: the approved drawing's key.
        after: the judged drawing's key.
        judged: the files stored in :data:`JUDGED_FOLDER`, each with its SHA-256: the sheets (the root first), the
            root's project when the generator wrote one, the receipt.
        changes_sha256: the SHA-256 of ``changes.json`` as the review wrote it.
        run: how the agent's run went: its calls, denials, cost, turns, and whether it was cut off.
        model: the model the agent ran on.
        created: when the review started.
    """

    kind: Literal["schematic"] = "schematic"
    root: SheetFile
    setup: GeneratorSetup
    inputs: tuple[InputFile, ...] = Field(min_length=1, max_length=MAX_INPUTS)
    netlist: str = Field(min_length=1, max_length=MAX_INPUT_NAME)
    approved: str | None = Field(default=None, min_length=1, max_length=MAX_INPUT_NAME)
    before: SchematicKey
    after: SchematicKey
    judged: tuple[StoredFile, ...] = Field(min_length=1, max_length=MAX_STORED)
    changes_sha256: str = Field(pattern=SHA256_PATTERN)
    run: AgentRunData
    model: str = Field(max_length=64)
    created: AwareDatetime

    @model_validator(mode="after")
    def _named_files_are_there(self) -> SchematicReport:
        """The root is the setup's and among the judged files; the netlist and the approved list are inputs, so
        their SHA-256 is checked before anything is applied."""
        _check_judged(self.judged, self.root)
        if Path(self.setup.root).name != self.root:
            raise ValueError(f"root must be the file name of the setup's root {self.setup.root}")
        names = {entry.name for entry in self.inputs}
        missing = [name for name in (self.netlist, self.approved) if name is not None and name not in names]
        if missing:
            raise ValueError(f"{', '.join(missing)} must be among the inputs")
        return self


@dataclass(frozen=True)
class SchematicProposal:
    """A schematic proposal folder as read.

    Attributes:
        folder: the folder.
        report: its report.
        changes: its change list as it is now, perhaps trimmed by the user.
        changes_sha256: the SHA-256 of ``changes.json`` as it is now.
    """

    folder: Path
    report: SchematicReport
    changes: tuple[SheetChangeEntry, ...]
    changes_sha256: str

    @property
    def judged(self) -> Path:
        """The folder holding the judged sheets, the project and the receipt."""
        return self.folder / JUDGED_FOLDER

    @property
    def root(self) -> Path:
        """The judged root sheet stored in the folder."""
        return self.judged / self.report.root

    @property
    def trimmed(self) -> bool:
        """Whether the entries ``changes.json`` holds differ from those the review wrote.

        Decided on the entries as read, encoded again as a review writes them: an editor that changes only line
        ends, the last line end or the spacing has trimmed nothing. :attr:`changes_sha256` stays the raw file's, so
        a stored re-judge is accepted only for the very file it was judged from.
        """
        return entries_digest(self.changes) != self.report.changes_sha256


@dataclass(frozen=True)
class SchematicInputs:
    """The files a schematic review reads, as :class:`SchematicReport` names them.

    Attributes:
        files: each file with its SHA-256.
        netlist: the netlist's name among ``files``.
        approved: the approved list's name among ``files``; ``None`` when the setup names none.
    """

    files: tuple[InputFile, ...]
    netlist: str
    approved: str | None


@dataclass(frozen=True)
class ReviewedDrawing:
    """The drawing a review was given and the one it judged.

    Attributes:
        before: the root sheet of the approved drawing as the judge produced it (the generator with the approved
            list applied), in the judge's output folder.
        after: the judge's run of the list the review kept.
    """

    before: Path
    after: GeneratorRun


class SchematicRender(Protocol):
    """What draws a design's sheets into a PDF: :func:`~kicad_skill.adapters.kicad_cli.render.schematic_pdf`."""

    def __call__(self, root: Path, out: Path, /) -> Path:
        """Write every sheet under the root sheet ``root`` into the PDF ``out`` and return it."""
        ...


def setup_path(setup: GeneratorSetup, value: str) -> Path:
    """``value``, a path of ``setup``, absolute: read against the setup's working folder when relative."""
    return Path(setup.workdir, value).resolve()


def at_most(items: Iterable[_T], cap: int, *, what: str) -> list[_T]:
    """The ``items``, refused past ``cap``: no more than ``cap + 1`` of them are ever read.

    Raises:
        InputError: there are more than ``cap``.

    Example:
        >>> at_most(iter("ab"), 2, what="letters")
        ['a', 'b']
    """
    held: list[_T] = []
    for item in items:
        if len(held) == cap:
            raise InputError(f"more than {cap} {what}")
        held.append(item)
    return held


def _folder_sheets(folder: Path) -> list[Path]:
    """The sheets in ``folder``, sorted; the listing stops past :data:`MAX_SHEETS`.

    A sheet is a ``*.kicad_sch`` file other than KiCad's autosave copy of one
    (:func:`~kicad_skill.domain.write_guard.is_design_sheet`).

    Raises:
        InputError: the folder cannot be listed, or holds more than :data:`MAX_SHEETS` sheets.
    """
    try:
        with os.scandir(folder) as entries:
            sheets = (Path(entry.path) for entry in entries if is_design_sheet(entry.name) and entry.is_file())
            found = at_most(sheets, MAX_SHEETS, what=f"sheets in {folder}")
    except OSError as error:
        raise InputError(f"cannot list the root sheet's folder {folder}: {error.strerror}") from None
    return sorted(found)


def _regular(path: Path) -> bool:
    """Whether ``path`` is a regular file. A name that cannot be one is not; one that cannot be looked at is refused.

    Raises:
        InputError: looking at ``path`` was not permitted.
    """
    try:
        mode = path.stat().st_mode
    except PermissionError as error:
        raise InputError(f"cannot read the input {path}: {error.strerror}") from None
    except (OSError, ValueError):
        return False
    return stat.S_ISREG(mode)


def _hashed(path: Path, folder: Path) -> InputFile:
    """``path`` as a report names it (relative to the root sheet's ``folder`` when it lies there), with its SHA-256.

    Raises:
        InputError: the file cannot be read.
    """
    try:
        digest = file_sha256(path)
    except OSError as error:
        raise InputError(f"cannot read the input {path}: {error.strerror or error}") from None
    return InputFile(name=input_name(path, folder), sha256=digest)


def schematic_inputs(setup: GeneratorSetup) -> SchematicInputs:
    """Every file the generator's drawing depends on that a person can change, each with its SHA-256.

    The sheets in the real root's folder, the root's project, ``sheet-changes.json`` beside the root (each when
    there), the approved list and the netlist (both required), and every regular file the generator's argv names
    (its script; the interpreter too, as a file the argv names). Names are relative to the root's folder when they
    lie there or below, else absolute; a file named twice is hashed once.

    Raises:
        InputError: the netlist or the approved list is not a file; the root's folder cannot be listed or holds more
            than :data:`MAX_SHEETS` sheets; a file cannot be read.
    """
    root = setup_path(setup, setup.root)
    folder = root.parent
    netlist = setup_path(setup, setup.netlist)
    approved = None if setup.changes is None else setup_path(setup, setup.changes)
    for required, role in ((netlist, "netlist"), (approved, "approved change list")):
        if required is not None and not _regular(required):
            raise InputError(f"the {role} {required} is not a file")
    beside = (root.with_suffix(".kicad_pro"), folder / SHEET_CHANGES)
    named = (Path(setup.workdir, arg) for arg in setup.argv)
    optional = [path.resolve() for path in (*beside, *named) if _regular(path)]
    candidates: list[Path] = [*_folder_sheets(folder), *optional, netlist, *([] if approved is None else [approved])]
    paths: dict[Path, None] = dict.fromkeys(candidates)
    return SchematicInputs(
        files=tuple(_hashed(path, folder) for path in paths),
        netlist=input_name(netlist, folder),
        approved=None if approved is None else input_name(approved, folder),
    )


def _named_path(name: str, folder: Path) -> Path:
    """The file an input ``name`` stands for: absolute as it is, else below the root sheet's ``folder``."""
    path = Path(name)
    return path if path.is_absolute() else folder / name


def _same(path: Path, sha256: str) -> bool:
    """Whether ``path`` is a file with the SHA-256 ``sha256``; a file that cannot be read is not."""
    try:
        return file_sha256(path) == sha256
    except OSError:
        return False


def changed_schematic_inputs(proposal: SchematicProposal) -> list[str]:
    """The inputs of ``proposal`` that are missing or differ from what the review read, then the sheets, the root's
    project and the ``sheet-changes.json`` beside the root that are there now and the review did not read.

    A file that cannot be read counts as changed: the entries are relative to the generator's output, so they must
    not be applied to a design whose state is not known. A file created since is a change too: the generator draws
    with it.

    Raises:
        InputError: the root sheet's folder cannot be listed or now holds more than :data:`MAX_SHEETS` sheets.
    """
    report = proposal.report
    root = setup_path(report.setup, report.setup.root)
    folder = root.parent
    changed = [entry.name for entry in report.inputs if not _same(_named_path(entry.name, folder), entry.sha256)]
    named = {entry.name for entry in report.inputs}
    beside = [path for path in (root.with_suffix(".kicad_pro"), folder / SHEET_CHANGES) if _regular(path)]
    present = [input_name(path, folder) for path in (*_folder_sheets(folder), *beside)]
    return changed + [name for name in present if name not in named]


def encode_entries(entries: Sequence[AnyEntry]) -> bytes:
    """``changes.json`` as a review writes it: ``entries`` in the shape of ``sheet-changes.json``.

    The bytes are those :func:`~kicad_skill.adapters.kicad_files.sheet_changes.encode_sheet_changes` writes for the
    same changes, so the list can be copied beside the root as it is.

    Raises:
        ValidationError: more than :data:`~kicad_skill.adapters.kicad_files.sheet_changes.MAX_SHEET_CHANGES`
            entries.
    """
    return SheetChangesFile(changes=tuple(entries)).model_dump_json(indent=2).encode("utf-8") + b"\n"


def entries_digest(entries: Sequence[AnyEntry]) -> str:
    """The SHA-256 of ``changes.json`` as :func:`encode_entries` writes it: what the report records."""
    return hashlib.sha256(encode_entries(entries)).hexdigest()


def judged_files(run: GeneratorRun) -> tuple[StoredFile, ...]:
    """The files a proposal stores of the judged ``run``, each with its SHA-256.

    The sheets the receipt names as written (the root first), the root's project when the run wrote one, and the
    receipt, all from the run's output folder.

    Raises:
        ValueError: the run wrote more than :data:`MAX_SHEETS` sheets.
        OSError: a file cannot be read.
    """
    folder = run.root.parent
    written = run.receipt.written
    if len(written) > MAX_SHEETS:
        raise ValueError(f"the run wrote {len(written)} sheets, more than the {MAX_SHEETS} a proposal stores")
    project = run.root.with_suffix(".kicad_pro").name
    names = [*written, *([project] if (folder / project).is_file() else []), RECEIPT]
    return tuple(StoredFile(name=name, sha256=file_sha256(folder / name)) for name in names)


def _store(files: Sequence[StoredFile], source: Path, target: Path) -> None:
    """Copy ``files`` from the folder ``source`` into the new folder ``target``, each streamed, never held whole."""
    target.mkdir()
    for file in files:
        shutil.copyfile(source / file.name, target / file.name)


def _check_stored(folder: Path, files: Sequence[StoredFile]) -> None:
    """Refuse unless each of ``files`` is in ``folder`` with its SHA-256.

    Raises:
        InputError: a file is missing, unreadable or changed since it was stored.
    """
    for file in files:
        path = folder / file.name
        try:
            same = file_sha256(path) == file.sha256
        except OSError:
            raise InputError(f"{folder} holds no readable {file.name}") from None
        if not same:
            raise InputError(f"{path} changed since it was stored")


def write_schematic_proposal(
    folder: Path,
    *,
    report: SchematicReport,
    changes: Sequence[AnyEntry],
    drawing: ReviewedDrawing,
    render: SchematicRender = schematic_pdf,
) -> SchematicProposal:
    """Write the proposal into the empty ``folder``: the change list, the judged files, both PDFs, the report last.

    Args:
        folder: the folder :func:`~kicad_skill.adapters.operations.proposal_files.proposal_folder` created beside
            the real root sheet.
        report: the report; its ``changes_sha256`` is :func:`entries_digest` of ``changes``, its ``judged`` is
            :func:`judged_files` of ``drawing.after``.
        changes: the change list the review kept.
        drawing: the approved drawing's root sheet and the kept list's run.
        render: draws a design's sheets into a PDF (:func:`~kicad_skill.adapters.kicad_cli.render.schematic_pdf`):
            the approved drawing from the judge's folder, the judged one from the copy stored in the proposal.

    Raises:
        ValueError: ``report`` names another change list than ``changes``, or other judged files than
            ``drawing.after``'s; each is refused before anything is written. (A report is never larger than
            :data:`MAX_REPORT_BYTES`: every field it holds is bounded, and the cap is their sum.)
        KicadCliError: a PDF could not be drawn.
        OSError: a file could not be read or written.
    """
    encoded = encode_entries(changes)
    if hashlib.sha256(encoded).hexdigest() != report.changes_sha256:
        raise ValueError("the report's changes_sha256 is not the digest of the change list it is written with")
    if judged_files(drawing.after) != report.judged:
        raise ValueError("the report's judged files are not those of the run it is written with")
    (folder / PROPOSAL_CHANGES).write_bytes(encoded)
    _store(report.judged, drawing.after.root.parent, folder / JUDGED_FOLDER)
    render(drawing.before, folder / PDF_BEFORE)
    render(folder / JUDGED_FOLDER / report.root, folder / PDF_AFTER)
    (folder / PROPOSAL_REPORT).write_bytes(report.model_dump_json(indent=2).encode("utf-8") + b"\n")
    return SchematicProposal(folder=folder, report=report, changes=tuple(changes), changes_sha256=report.changes_sha256)


def read_schematic_proposal(folder: str | Path) -> SchematicProposal:
    """The schematic proposal in ``folder``, read as untrusted input.

    Raises:
        InputError: the folder is missing; ``report.json`` or ``changes.json`` is missing, larger than its cap, not
            JSON or does not fit its shape (one ``field: reason`` per problem); or a judged file is missing or
            changed since the review stored it.
    """
    resolved = Path(folder).expanduser().resolve()
    if not resolved.is_dir():
        raise InputError(f"proposal {resolved} is not a folder")
    report_file = resolved / PROPOSAL_REPORT
    report = validated(SchematicReport, read_capped_json(report_file, MAX_REPORT_BYTES).value, source=report_file)
    changes_file = resolved / PROPOSAL_CHANGES
    listed = read_capped_json(changes_file, MAX_SHEET_CHANGES_BYTES)
    changes = validated(SheetChangesFile, listed.value, source=changes_file).changes
    _check_stored(resolved / JUDGED_FOLDER, report.judged)
    digest = hashlib.sha256(listed.raw).hexdigest()
    return SchematicProposal(folder=resolved, report=report, changes=changes, changes_sha256=digest)


class SchematicRejudgedRecord(BaseModel, frozen=True, extra="forbid"):
    """``rejudged/rejudged.json``: a trimmed change list judged again, kept for ``schematic apply-review --accept``.

    Attributes:
        changes_sha256: the SHA-256 of ``changes.json`` as it was judged.
        inputs: the input files as the re-judge read them.
        after: the re-judged drawing's key.
        judged: the files stored beside the record, each with its SHA-256: the sheets (the root first), the root's
            project when the generator wrote one, the receipt.
    """

    changes_sha256: str = Field(pattern=SHA256_PATTERN)
    inputs: tuple[InputFile, ...] = Field(min_length=1, max_length=MAX_INPUTS)
    after: SchematicKey
    judged: tuple[StoredFile, ...] = Field(min_length=1, max_length=MAX_STORED)


@dataclass(frozen=True)
class SchematicRejudged:
    """A stored re-judge as read.

    Attributes:
        record: its record.
        folder: the folder holding it and the re-judged files.
    """

    record: SchematicRejudgedRecord
    folder: Path

    @property
    def root(self) -> Path:
        """The re-judged root sheet: the first of the record's files."""
        return self.folder / self.record.judged[0].name


def write_schematic_rejudged(
    proposal: SchematicProposal, record: SchematicRejudgedRecord, run: GeneratorRun
) -> SchematicRejudged:
    """Store the files of ``run``, a trimmed list's re-judge, and its ``record`` in the proposal, the record last.

    A re-judge stored before is removed first: only the last one can be accepted.

    Raises:
        ValueError: ``record`` names other files than ``run``'s, its names repeat, or its first file is not the
            proposal's root sheet; each is refused before anything is removed or written.
        OSError: a file could not be read or written.
    """
    if judged_files(run) != record.judged:
        raise ValueError("the record's judged files are not those of the run it is stored with")
    _check_judged(record.judged, proposal.report.root)
    drop_rejudged_folder(proposal.folder)
    folder = proposal.folder / REJUDGED_FOLDER
    _store(record.judged, run.root.parent, folder)
    (folder / REJUDGED_RECORD).write_bytes(record.model_dump_json(indent=2).encode("utf-8") + b"\n")
    return SchematicRejudged(record=record, folder=folder)


def read_schematic_rejudged(proposal: SchematicProposal) -> SchematicRejudged | None:
    """The re-judge stored in ``proposal``, read as untrusted input; ``None`` when none is stored.

    A subfolder without its record holds nothing stored: the record is written last.

    Raises:
        InputError: the record cannot be read, is larger than its cap, is not JSON or does not fit its shape; its
            files repeat a name or their first is not the proposal's root; or a file is missing or changed since
            it was stored.
    """
    folder = proposal.folder / REJUDGED_FOLDER
    record_file = folder / REJUDGED_RECORD
    try:
        record_file.lstat()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise InputError(f"cannot read {record_file}: {error.strerror}") from None
    record = validated(
        SchematicRejudgedRecord, read_capped_json(record_file, MAX_REJUDGED_BYTES).value, source=record_file
    )
    try:
        _check_judged(record.judged, proposal.report.root)
    except ValueError as error:
        raise InputError(f"{record_file}: {error}") from None
    _check_stored(folder, record.judged)
    return SchematicRejudged(record=record, folder=folder)


def drop_schematic_rejudged(proposal: SchematicProposal) -> None:
    """Remove the re-judge stored in ``proposal``, if one is.

    Raises:
        OSError: it could not be removed.
    """
    drop_rejudged_folder(proposal.folder)
