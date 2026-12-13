"""``schematic apply-review``: write what a schematic review proposed, once the user has looked at it.

A schematic proposal folder (:mod:`~kicad_skill.adapters.operations.schematic_proposal`) lies beside the real root
sheet its report names. Once the folder reads, the generator the caller names must first be the one the review ran
(the same command once normalised, run in the same folder, :func:`_named_setup`). Then every input the review read
(the sheets in the root's folder, the root's project, ``sheet-changes.json`` beside the root, the approved list, the
netlist, the generator's files) must still hold the SHA-256 the report recorded, and no sheet, project or list may
have been added beside the root: the entries are relative to the generator's output, so on a design that changed
since they would move parts nobody judged
(:func:`~kicad_skill.adapters.operations.schematic_proposal.changed_schematic_inputs`).

The list the review kept (``changes.json``, perhaps trimmed by the user) is merged into the ``sheet-changes.json``
beside the root by what each entry moves (D-M3-11, :func:`merge_entries`): the entries of the list beside the root
whose key the proposal does not name come first, in their order, then the proposal's list whole, in its own order,
each of its entries replacing the one of its key: a list holding every approved key merges to itself.

* **As judged** (``changes.json`` holds the entries the review wrote, other spacing or line ends aside, and the
  merge changes none of them): the judged files stored in the proposal are written as they are, through the write
  guard, so what was judged is what is written: the sheets, the root's project, ``sheet-changes.json`` (the
  entries the stored receipt lists as applied) and the receipt, last. Before that the generator runs once with the
  list about to be written, as its next real write will, and must write the same files byte for byte
  (:func:`_redrawn`): the inputs' hashes cover the generator's script, not a module it
  imports, so an edited module would otherwise put sheets beside the root that the generator no longer draws. When
  it does not, the list is judged again as in the next point (``data.reproduced`` false). When that judge ran the
  same list and its run wrote other files again, the generator draws other bytes for the same inputs, so no judged
  drawing of it can ever be written: the answer is ``not-reproducible``, naming those files
  (``data.unreproduced``), and nothing is written or stored. A stored key whose only
  refusals are stale entries (none refused, the netlist the same) is judged again too: its stale entries are
  dropped and reported, the rest judged once more (user decision on lens finding F9, "Drop stale, re-judge rest").
* **Anything else** (entries removed, reordered or edited, or a merge that changes the list): two calls (user
  decision D3). The first judges the merged list again as a whole (generator, netlist, ERC, the receipt's lint; no
  LLM). An entry the generator's receipt lists as stale (its part or label is not where it says) is dropped and
  reported, and the rest is judged once more (user decision on lens finding F9, "Drop stale, re-judge rest"). When
  the result has nothing refused and a key lower than the approved drawing's (the report's ``before``), it is
  stored in the proposal and the answer is ``no`` with its key (``rejudged``); otherwise its key is shown and
  nothing is stored (``refused``, ``not-better``). Then ``--accept`` writes exactly the stored result, refused
  when ``changes.json`` changed again since, when the inputs it was judged from are not the review's, or when
  nothing is stored. ``--accept`` proves the stored files reproduce first, as the first path does; when they do
  not, ``changes.json`` is judged again, the fresh result replaces the stored one (answer ``no``, ``rejudged``,
  ``data.reproduced`` false), and a further ``--accept`` writes that; or, when that judge's run wrote other files
  than the check's with the same list, ``not-reproducible`` as above.

Every write goes through the write guard, every file cleared before any is written: a KiCad lock on the root sheet
refuses them all, and a tracked file with uncommitted changes (``sheet-changes.json`` included) is refused unless
``force``. A refusal writes nothing.

The generator runs only as the caller names it, never as the proposal's ``report.json`` says (user decision on the
final review's D1, "Same as review, must match"): the CLI takes its command as trailing words, as
``schematic review`` does, the MCP tool reads the ``schematic-generator.json`` beside the root
(:func:`~kicad_skill.adapters.operations.schematic_review.project_generator`). The command named is normalised as a
review normalises it (:func:`~kicad_skill.adapters.operations.schematic_review.generator_argv`: the program made
absolute, a path against the folder it runs in, a bare name on ``PATH`` without kicad-skill's own scripts folder)
and must equal the stored ``argv`` word for word, and the folder it runs in the stored ``workdir``; else
:class:`GeneratorDiffersError` names both and nothing runs. The other words are compared as written: a relative path
among them is read against that folder, which is why the folders must be the same. A proposal folder is written by
whoever hands it over, so a command it names alone is never run.
"""

from __future__ import annotations

import hashlib
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel

from kicad_skill.adapters.input_files import InputError, parsed_json, validated
from kicad_skill.adapters.kicad_files.drag_receipt import MAX_RECEIPT_BYTES, RECEIPT, DragReceipt, ReceiptEntry
from kicad_skill.adapters.kicad_files.guarded_write import check_write, find_locks, guarded_write
from kicad_skill.adapters.kicad_files.sheet_changes import (
    MAX_SHEET_CHANGES,
    SHEET_CHANGES,
    AnyEntry,
    EntryKey,
    SheetChangeEntry,
    entry_key,
    entry_of,
    read_sheet_changes,
)
from kicad_skill.adapters.operations.proposal_files import file_sha256
from kicad_skill.adapters.operations.results import Answer, Outcome, RefusedData, WriteData, seconds_since, write_data
from kicad_skill.adapters.operations.schematic_judge import (
    KICAD_CHECKS,
    GeneratorSetup,
    SchematicKey,
    judge_sheet_changes,
    run_generator,
)
from kicad_skill.adapters.operations.schematic_proposal import (
    SchematicRejudgedRecord,
    changed_schematic_inputs,
    drop_schematic_rejudged,
    encode_entries,
    judged_files,
    read_schematic_proposal,
    read_schematic_rejudged,
    setup_path,
    write_schematic_rejudged,
)
from kicad_skill.adapters.operations.schematic_review import NamedGenerator, generator_argv

if TYPE_CHECKING:
    from collections.abc import Sequence

    from kicad_skill.adapters.operations.schematic_judge import DrawingChecks, SchematicJudged
    from kicad_skill.adapters.operations.schematic_proposal import SchematicProposal, StoredFile
    from kicad_skill.domain.write_guard import Decision

__all__ = [
    "COMMAND",
    "GeneratorDiffersError",
    "GeneratorSource",
    "SchematicApplyData",
    "SchematicApplyStep",
    "apply_schematic_review",
    "given_generator",
    "merge_entries",
]

#: The command's name, as its envelope carries it.
COMMAND = "schematic apply-review"

#: What names the generator apply-review may run, given the real root sheet the proposal's report names: the CLI's
#: words (:func:`given_generator`) or the project's generator file beside the root
#: (:func:`~kicad_skill.adapters.operations.schematic_review.project_generator`).
GeneratorSource = Callable[[Path], NamedGenerator]


class GeneratorDiffersError(InputError):
    """The generator the caller names is not the one the review ran, as the proposal's report stores it.

    Attributes:
        named: the command named, its program made absolute as a review makes it.
        named_workdir: the folder it would run in.
        stored: the command the report stores.
        stored_workdir: the folder the report stores.
    """

    def __init__(self, *, named: Sequence[str], named_workdir: str, stored: Sequence[str], stored_workdir: str) -> None:
        self.named = tuple(named)
        self.named_workdir = named_workdir
        self.stored = tuple(stored)
        self.stored_workdir = stored_workdir
        super().__init__(
            f"the generator named, {_shown(named)} in {named_workdir}, is not the one the review ran, "
            f"{_shown(stored)} in {stored_workdir}: apply-review runs only the review's own generator, so name the "
            "command the review ran, from the folder it ran in (MCP: the schematic-generator.json beside the root)"
        )


def _shown(argv: Sequence[str]) -> str:
    """``argv`` as a refusal shows it: each word quoted, so a space inside one is visible."""
    return "[" + ", ".join(repr(word) for word in argv) + "]"


def given_generator(argv: Sequence[str], *, workdir: Path | None = None) -> GeneratorSource:
    """The generator ``argv`` names, run in ``workdir`` (default: the working folder), as the CLI gives it."""
    named = NamedGenerator(argv=tuple(argv), workdir=(workdir if workdir is not None else Path.cwd()).resolve())

    def source(root: Path) -> NamedGenerator:
        del root
        return named

    return source


class SchematicApplyStep(str, Enum):
    """What one ``schematic apply-review`` call did; only ``written`` wrote the design, only ``rejudged`` stored.

    ``not-reproducible``: the generator, run twice with the same list, wrote different files, so no judged drawing
    can ever be written: a generator must draw the same files for the same inputs.
    """

    WRITTEN = "written"
    REJUDGED = "rejudged"
    INPUTS_CHANGED = "inputs-changed"
    STORED_CHANGED = "stored-changed"
    UNCHANGED = "unchanged"
    REFUSED = "refused"
    NOT_BETTER = "not-better"
    NOTHING_TO_ACCEPT = "nothing-to-accept"
    CHANGED_AGAIN = "changed-again"
    NOT_REPRODUCIBLE = "not-reproducible"


class SchematicApplyData(BaseModel, frozen=True):
    """What ``schematic apply-review`` did.

    Attributes:
        proposal: the proposal folder.
        root: the real root sheet it applies to, as the report's setup names it.
        step: what this call did.
        trimmed: whether the entries ``changes.json`` holds differ from those the review wrote.
        entries: how many entries ``changes.json`` holds now.
        changes: the list written (``written``: the entries the stored receipt lists as applied), or the list
            judged last (``rejudged``, ``refused``, ``not-better``: the merge, its stale entries dropped), or the
            merge (``unchanged``); else empty.
        changed: the inputs whose SHA-256 differs from the report's, that are missing, or that were added beside
            the root (``inputs-changed``); else empty.
        stale: the entries dropped as stale before the last judge, each with what was found.
        refused: the entries the last judge (or the stored receipt) refused, each with the reason.
        netlist_same: whether the judged sheets join the board netlist's pins; ``None`` when nothing was judged.
        before: the approved drawing's key, as the review judged it; ``None`` when no key is shown.
        after: the key of what was written, stored or judged; ``None`` when none was.
        rejudged: the folder of the stored re-judge (``rejudged``, and ``written`` from it with ``--accept``);
            else ``None``.
        reproduced: whether the generator, run now with the list the stored files were judged with, wrote them
            byte for byte: ``True`` on ``written``, ``False`` when it did not and the list was judged again
            instead; ``None`` when no stored files were about to be written.
        unreproduced: the files the generator wrote differently in two runs with the same list, the check that it
            reproduces and the judge run after it (``not-reproducible``); else empty.
        writes: each file written, in order (``written``); else empty.
        seconds: wall time.
    """

    proposal: str
    root: str
    step: SchematicApplyStep
    trimmed: bool
    entries: int
    changes: tuple[SheetChangeEntry, ...]
    changed: tuple[str, ...]
    stale: tuple[ReceiptEntry, ...]
    refused: tuple[ReceiptEntry, ...]
    netlist_same: bool | None
    before: SchematicKey | None
    after: SchematicKey | None
    rejudged: str | None
    reproduced: bool | None
    unreproduced: tuple[str, ...]
    writes: tuple[WriteData, ...]
    seconds: float


def _keyed(entries: Sequence[AnyEntry], *, where: str) -> dict[EntryKey, int]:
    """Each entry's key with its index in ``entries``.

    Raises:
        InputError: two entries share a key.
    """
    seen: dict[EntryKey, int] = {}
    for index, entry in enumerate(entries):
        key = entry_key(entry)
        if key in seen:
            raise InputError(
                f"{where} holds two entries for {key} (entries {seen[key]} and {index}); apply-review replaces "
                "entries by what they move, so keep one of them"
            )
        seen[key] = index
    return seen


def merge_entries(approved: Sequence[AnyEntry], changes: Sequence[AnyEntry]) -> tuple[AnyEntry, ...]:
    """``changes`` merged into the ``approved`` list by key (D-M3-11), never two entries of one key.

    The approved entries whose key ``changes`` lacks come first, in the approved order; then ``changes`` whole, in
    its own order, each of its entries replacing the approved one of its key (user decision on the final review's
    D2, "The judged list's order wins"). The judged order is kept because an entry may depend on one before it: a
    turn listed after a move of its unit names in ``from`` where that move put the origin, so moving the turn ahead
    of the move would make it stale. When ``changes`` holds every approved key, the merge is ``changes`` itself.

    Raises:
        InputError: either list holds two entries of one key, or the merge holds more than
            :data:`~kicad_skill.adapters.kicad_files.sheet_changes.MAX_SHEET_CHANGES` entries.

    Example:
        >>> from kicad_skill.adapters.kicad_files.sheet_changes import MoveEntry
        >>> def move(ref: str, dx: float) -> MoveEntry:
        ...     fields = {"kind": "move", "sheet": "top.kicad_sch", "ref": ref, "from": [0, 0], "dx": dx, "dy": 0}
        ...     return MoveEntry.model_validate(fields)
        >>> merged = merge_entries([move("R1", 1.27), move("R2", 2.54)], [move("R3", 1.27), move("R2", 5.08)])
        >>> [(entry.ref, entry.dx) for entry in merged]
        [('R1', 1.27), ('R3', 1.27), ('R2', 5.08)]
    """
    by_key = _keyed(changes, where="changes.json")
    approved_keys = _keyed(approved, where=SHEET_CHANGES)
    untouched = (approved[index] for key, index in approved_keys.items() if key not in by_key)
    merged = (*untouched, *changes)
    if len(merged) > MAX_SHEET_CHANGES:
        raise InputError(
            f"the merged list would hold {len(merged)} entries, more than {MAX_SHEET_CHANGES}: remove entries from "
            "changes.json or from the sheet-changes.json beside the root"
        )
    return merged


@dataclass(frozen=True)
class _Call:
    """One call: the proposal as read, the real root sheet, the generator as named, and when the call started."""

    read: SchematicProposal
    root: Path
    setup: GeneratorSetup
    started: float


@dataclass(frozen=True)
class _Stored:
    """Files stored in the proposal, their folder, the key they were judged with, and whether they are a re-judge."""

    folder: Path
    files: tuple[StoredFile, ...]
    key: SchematicKey
    rejudged: bool = False


@dataclass(frozen=True)
class _Extras:
    """What a step puts in the call's data; each field as :class:`SchematicApplyData` describes it."""

    changes: tuple[AnyEntry, ...] = ()
    changed: tuple[str, ...] = ()
    stale: tuple[ReceiptEntry, ...] = ()
    refused: tuple[ReceiptEntry, ...] = ()
    netlist_same: bool | None = None
    before: SchematicKey | None = None
    after: SchematicKey | None = None
    rejudged: str | None = None
    reproduced: bool | None = None
    unreproduced: tuple[str, ...] = ()
    writes: tuple[WriteData, ...] = ()


def apply_schematic_review(
    proposal: str | Path,
    generator: GeneratorSource,
    *,
    accept: bool = False,
    force: bool = False,
    checks: DrawingChecks = KICAD_CHECKS,
) -> Outcome:
    """Write what the schematic review in the folder ``proposal`` proposed, or judge a changed list again.

    See the module text for the two paths, and for the generator that runs.

    Args:
        proposal: the proposal folder.
        generator: names the generator, given the real root sheet; it must be the one the review ran.
        accept: write the re-judge an earlier call stored for ``changes.json`` as it is now.
        force: overwrite tracked files with uncommitted changes (``.bak`` files keep them); a KiCad lock refuses
            whatever it says.
        checks: the checks of a re-judged drawing that need KiCad (the netlist kicad-cli exports, its ERC).

    Returns:
        ``yes`` when the design was written; ``no`` with ``data.step`` saying why not, a list judged again and
        stored (``rejudged``) included, or with the write guard's refusal (``RefusedData``).

    Raises:
        GeneratorDiffersError: the generator named is not the one the review ran; nothing ran.
        GeneratorFileMissingError: ``generator`` reads the root's generator file and there is none.
        GeneratorMissingError: the program named is neither a file at its path nor on ``PATH``.
        InputError: the folder is not a schematic proposal, or a file in it is missing, too large, malformed or
            changed since it was stored; the root's folder cannot be listed or now holds more sheets than a review
            reads; ``changes.json`` or the ``sheet-changes.json`` beside the root holds two entries of one key, or
            their merge too many.
        GeneratorError: the generator could not produce a drawing, for a re-judge or the check that it reproduces
            the stored files.
        KicadCliError, ReportError: kicad-cli could not export the netlist or check the re-judged sheets.
        WriteRefusedError: KiCad opened the design between the guard's check of every file and the write; the
            files before the refused one are written.
        OSError: a file could not be read or written, or a re-judge could not be stored or removed.
    """
    started = time.monotonic()
    read = read_schematic_proposal(proposal)
    root = setup_path(read.report.setup, read.report.setup.root)
    call = _Call(read, root, _named_setup(read.report.setup, generator(root)), started)
    changed = changed_schematic_inputs(read)
    if changed:
        return _answer(call, SchematicApplyStep.INPUTS_CHANGED, _Extras(changed=tuple(changed)))
    if accept:
        return _accept(call, force=force, checks=checks)
    approved = _approved(call.root)
    merged = merge_entries(approved, read.changes)
    if not read.trimmed and merged == read.changes:
        report = read.report
        return _write_reproduced(call, _Stored(read.judged, report.judged, report.after), force=force, checks=checks)
    return _rejudge(call, approved, merged, checks=checks)


def _named_setup(stored: GeneratorSetup, named: NamedGenerator) -> GeneratorSetup:
    """The setup that runs the ``named`` generator: ``stored`` with the named command and folder, once both equal it.

    Raises:
        GeneratorDiffersError: the normalised command or its folder differs from the stored one.
        GeneratorMissingError: the named program is not there.
    """
    argv = generator_argv(named.argv, named.workdir)
    workdir = named.workdir.resolve()
    if argv != stored.argv or workdir != Path(stored.workdir).resolve():
        raise GeneratorDiffersError(
            named=argv, named_workdir=str(workdir), stored=stored.argv, stored_workdir=stored.workdir
        )
    return GeneratorSetup(
        argv=argv,
        workdir=str(workdir),
        root=stored.root,
        netlist=stored.netlist,
        changes=stored.changes,
        timeout=stored.timeout,
    )


def _approved(root: Path) -> tuple[AnyEntry, ...]:
    """The entries of the ``sheet-changes.json`` beside ``root``; none when there is no such file.

    Raises:
        InputError: the file is too large or malformed.
    """
    path = root.parent / SHEET_CHANGES
    if not path.is_file():
        return ()
    return tuple(entry_of(change) for change in read_sheet_changes(path))


def _accept(call: _Call, *, force: bool, checks: DrawingChecks) -> Outcome:
    """Write the stored re-judge when it is the one of ``changes.json`` as it is now and of the review's inputs."""
    read = call.read
    stored = read_schematic_rejudged(read)
    if stored is None:
        return _answer(call, SchematicApplyStep.NOTHING_TO_ACCEPT, _Extras())
    record = stored.record
    if record.changes_sha256 != read.changes_sha256:
        return _answer(call, SchematicApplyStep.CHANGED_AGAIN, _Extras())
    if record.inputs != read.report.inputs:
        return _answer(call, SchematicApplyStep.STORED_CHANGED, _Extras())
    stored_rejudge = _Stored(stored.folder, record.judged, record.after, rejudged=True)
    return _write_reproduced(call, stored_rejudge, force=force, checks=checks)


def _contents(stored: _Stored) -> dict[str, bytes]:
    """Each stored file's bytes by name.

    Every one was checked against its SHA-256 a moment before, when the proposal (or its re-judge) was read.

    Raises:
        OSError: a file cannot be read.
    """
    return {file.name: (stored.folder / file.name).read_bytes() for file in stored.files}


def _receipt(raw: bytes, source: Path) -> DragReceipt:
    """The stored receipt ``raw`` (read from ``source``), within the receipt's byte cap.

    Raises:
        InputError: it is larger than the cap, not JSON or not a receipt.
    """
    if len(raw) > MAX_RECEIPT_BYTES:
        raise InputError(f"{source} is larger than {MAX_RECEIPT_BYTES} bytes")
    return validated(DragReceipt, parsed_json(raw, source=source), source=source)


@dataclass(frozen=True)
class _Target:
    """One file to write beside the real root: its path, its bytes and their SHA-256."""

    path: Path
    data: bytes
    sha256: str


def _targets(folder: Path, contents: dict[str, bytes], listed: bytes) -> list[_Target]:
    """The files to write into ``folder``: the stored ones but the receipt, the list, then the receipt."""
    named = [(name, data) for name, data in contents.items() if name != RECEIPT]
    ordered = [*named, (SHEET_CHANGES, listed), (RECEIPT, contents[RECEIPT])]
    return [_Target(folder / name, data, hashlib.sha256(data).hexdigest()) for name, data in ordered]


def _holds(target: _Target) -> bool:
    """Whether the file at ``target.path`` holds ``target.data`` already; a file that cannot be read does not."""
    try:
        return file_sha256(target.path) == target.sha256
    except OSError:
        return False


def _first_refusal(root: Path, changed: Sequence[_Target], *, force: bool) -> Decision | None:
    """The guard's refusal of the first of ``changed`` it refuses; a lock on ``root`` refuses them all."""
    if changed and find_locks(root):
        return check_write(root, force=force)
    for target in changed:
        decision = check_write(target.path, force=force)
        if not decision.allowed:
            return decision
    return None


def _stale_only(key: SchematicKey, receipt: DragReceipt) -> bool:
    """Whether every refusal ``key`` counts is a stale entry of ``receipt``.

    The key counts the refused entries, the stale ones and one more for sheets joining other pins than the netlist,
    so a count equal to the stale entries' means none was refused and the netlist is the same.
    """
    return bool(receipt.stale) and key.refused == len(receipt.stale)


@dataclass(frozen=True)
class _Redrawn:
    """The generator's run with the list a write was about to put beside the root: the list and what it wrote."""

    listed: bytes
    files: tuple[StoredFile, ...]


def _redrawn(call: _Call, listed: bytes) -> _Redrawn:
    """The files the generator writes, run now with the list ``listed``, each by its SHA-256.

    ``listed`` is the list a write puts beside the root (the entries the stored receipt lists as applied; a stored
    key that counts no refusal has no other), so this is the generator's next real write. The files are those a
    proposal stores of a judged run (the sheets the receipt names, the root's project, the receipt): exactly the
    files a write puts beside the root, so comparing them with the stored ones by hash holds none of them.

    Raises:
        GeneratorError: the generator could not produce a drawing.
        ValueError: it now writes more sheets than a proposal stores.
        OSError: the temporary folder or a file in it could not be written or read.
    """
    with tempfile.TemporaryDirectory(prefix="kicad_skill_apply_") as tmp:
        staged, out = Path(tmp, "list"), Path(tmp, "out")
        staged.mkdir()
        out.mkdir()
        path = staged / SHEET_CHANGES
        path.write_bytes(listed)
        run = run_generator(call.setup, changes=path, out=out)
        return _Redrawn(listed, judged_files(run))


def _write_reproduced(call: _Call, stored: _Stored, *, force: bool, checks: DrawingChecks) -> Outcome:
    """Write the ``stored`` files when nothing is refused and the generator still draws them; else judge again.

    Raises:
        InputError: the stored receipt is larger than its cap, not JSON or not a receipt, or a list judged again
            holds two entries of one key.
        GeneratorError: the generator could not produce a drawing.
        KicadCliError, ReportError: kicad-cli could not check a drawing judged again.
        WriteRefusedError: the guard refused a file after all were cleared; the files before it are written.
        OSError: a file cannot be read or written, or a re-judge could not be stored or removed.
    """
    path = stored.folder / RECEIPT
    with path.open("rb") as stream:
        receipt = _receipt(stream.read(MAX_RECEIPT_BYTES + 1), path)
    if _stale_only(stored.key, receipt):
        return _rejudge_current(call, checks=checks, redrawn=None)
    if stored.key.refused:
        rejudged = str(stored.folder) if stored.rejudged else None
        shown = _Extras(before=call.read.report.before, after=stored.key, refused=receipt.refused, rejudged=rejudged)
        return _answer(call, SchematicApplyStep.REFUSED, shown)
    applied = tuple(entry.entry for entry in receipt.applied)
    listed = encode_entries(applied)
    redrawn = _redrawn(call, listed)
    if redrawn.files != stored.files:
        return _rejudge_current(call, checks=checks, redrawn=redrawn)
    return _write(call, stored, _Written(applied, listed), force=force)


def _rejudge_current(call: _Call, *, checks: DrawingChecks, redrawn: _Redrawn | None) -> Outcome:
    """``changes.json`` merged into the list beside the root again, and that judged again (:func:`_rejudge`)."""
    approved = _approved(call.root)
    merged = merge_entries(approved, call.read.changes)
    return _rejudge(call, approved, merged, checks=checks, redrawn=redrawn)


def _unreproduced(redrawn: _Redrawn | None, judged: SchematicJudged, entries: Sequence[AnyEntry]) -> tuple[str, ...]:
    """The files ``judged`` wrote other than ``redrawn``'s run, when both ran with the same list; else none.

    A list judged again because the stored files did not reproduce is often the very list that run had, so the
    judge's run is that list's second run: when the two differ, the generator draws other bytes for the same
    inputs, and no judged drawing could ever be written (a later check would fail the same way).
    """
    if redrawn is None or encode_entries(entries) != redrawn.listed:
        return ()
    ours = {file.name: file.sha256 for file in judged_files(judged.run)}
    theirs = {file.name: file.sha256 for file in redrawn.files}
    return tuple(sorted(name for name in ours.keys() | theirs.keys() if ours.get(name) != theirs.get(name)))


@dataclass(frozen=True)
class _Written:
    """The list a write puts beside the root: its entries and their bytes."""

    entries: tuple[AnyEntry, ...]
    listed: bytes


def _write(call: _Call, stored: _Stored, written: _Written, *, force: bool) -> Outcome:
    """Write the ``stored`` files and the list they were judged with beside the real root, through the guard.

    Every file that would change is cleared first, so a refusal writes nothing; a file already holding its bytes
    is left alone. The list is the entries the stored receipt lists as applied: what the judged sheets show.

    Raises:
        WriteRefusedError: the guard refused a file after all were cleared (KiCad opened the design in between);
            the files before it are written.
        OSError: a stored file cannot be read, or a file cannot be written.
    """
    contents = _contents(stored)
    rejudged = str(stored.folder) if stored.rejudged else None
    changed = [t for t in _targets(call.root.parent, contents, written.listed) if not _holds(t)]
    refusal = _first_refusal(call.root, changed, force=force)
    if refusal is not None:
        return Outcome(command=COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(refusal)))
    writes: list[WriteData] = []
    for target in changed:
        done = guarded_write(target.path, target.data, force=force)
        writes.append(write_data(done.decision, done.summary))
    extras = _Extras(
        changes=written.entries,
        before=call.read.report.before,
        after=stored.key,
        rejudged=rejudged,
        reproduced=True,
        writes=tuple(writes),
    )
    return Outcome(command=COMMAND, answer=Answer.YES, data=_data(call, SchematicApplyStep.WRITTEN, extras))


def _judged(call: _Call, entries: Sequence[AnyEntry], *, work: Path, checks: DrawingChecks) -> SchematicJudged:
    """``entries`` judged as the review's judge does, the list in ``work/list/``, the sheets in ``work/out/``."""
    staged, out = work / "list", work / "out"
    staged.mkdir(parents=True)
    out.mkdir()
    listed = staged / SHEET_CHANGES
    listed.write_bytes(encode_entries(entries))
    return judge_sheet_changes(call.setup, listed, out=out, checks=checks)


def _rejudge(
    call: _Call,
    approved: tuple[AnyEntry, ...],
    merged: tuple[AnyEntry, ...],
    *,
    checks: DrawingChecks,
    redrawn: _Redrawn | None = None,
) -> Outcome:
    """Judge ``merged`` whole (its stale entries dropped and the rest judged once more); store it when better.

    ``redrawn`` is the generator's run that did not reproduce the stored files, when that led here (the data's
    ``reproduced`` is then ``False``, else ``None``). When the list judged last is that run's list and the judge's
    run wrote other files, the answer is ``not-reproducible`` and nothing is stored (:func:`_unreproduced`).

    Raises:
        GeneratorError: the generator could not produce a drawing.
        KicadCliError, ReportError: kicad-cli could not export the netlist or check the sheets.
        OSError: the re-judge could not be stored or removed.
    """
    read = call.read
    reproduced = None if redrawn is None else False
    drop_schematic_rejudged(read)
    if merged == approved:
        return _answer(call, SchematicApplyStep.UNCHANGED, _Extras(changes=merged, reproduced=reproduced))
    with tempfile.TemporaryDirectory(prefix="kicad_skill_apply_") as tmp:
        judged = _judged(call, merged, work=Path(tmp, "merged"), checks=checks)
        stale = judged.run.receipt.stale
        dropped = {entry.index for entry in stale}
        rest = tuple(entry for index, entry in enumerate(merged) if index not in dropped)
        if rest == approved:
            unchanged = _Extras(changes=rest, stale=stale, reproduced=reproduced)
            return _answer(call, SchematicApplyStep.UNCHANGED, unchanged)
        if stale:
            judged = _judged(call, rest, work=Path(tmp, "rest"), checks=checks)
        shown = _Extras(
            changes=rest,
            stale=stale,
            refused=judged.run.receipt.refused,
            netlist_same=judged.netlist_same,
            before=read.report.before,
            after=judged.key,
            reproduced=reproduced,
        )
        if unreproduced := _unreproduced(redrawn, judged, rest):
            return _answer(call, SchematicApplyStep.NOT_REPRODUCIBLE, replace(shown, unreproduced=unreproduced))
        return _stored_when_better(call, judged, shown)


def _stored_when_better(call: _Call, judged: SchematicJudged, shown: _Extras) -> Outcome:
    """Store the re-judge ``judged`` in the proposal when nothing is refused and its key beats the approved one.

    Raises:
        OSError: it could not be stored.
    """
    read = call.read
    key = judged.key
    if key.refused:
        return _answer(call, SchematicApplyStep.REFUSED, shown)
    if key.key() >= read.report.before.key():
        return _answer(call, SchematicApplyStep.NOT_BETTER, shown)
    record = SchematicRejudgedRecord(
        changes_sha256=read.changes_sha256, inputs=read.report.inputs, after=key, judged=judged_files(judged.run)
    )
    stored = write_schematic_rejudged(read, record, judged.run)
    return _answer(call, SchematicApplyStep.REJUDGED, replace(shown, rejudged=str(stored.folder)))


def _answer(call: _Call, step: SchematicApplyStep, extras: _Extras) -> Outcome:
    """A ``no`` for ``step``: nothing written."""
    return Outcome(command=COMMAND, answer=Answer.NO, data=_data(call, step, extras))


def _data(call: _Call, step: SchematicApplyStep, extras: _Extras) -> SchematicApplyData:
    """The call's data."""
    read = call.read
    return SchematicApplyData(
        proposal=str(read.folder),
        root=str(call.root),
        step=step,
        trimmed=read.trimmed,
        entries=len(read.changes),
        changes=extras.changes,
        changed=extras.changed,
        stale=extras.stale,
        refused=extras.refused,
        netlist_same=extras.netlist_same,
        before=extras.before,
        after=extras.after,
        rejudged=extras.rejudged,
        reproduced=extras.reproduced,
        unreproduced=extras.unreproduced,
        writes=extras.writes,
        seconds=seconds_since(call.started),
    )
