"""Judge a schematic change list by running the user's generator with it, and keep the list only when it is better.

``schematic judge-changes --changes FILE`` is the judging command of a schematic review. The review stages its
workspace: ``schematic-setup.json`` (:data:`SETUP`: the generator's argv and working folder, the real root sheet,
the board's netlist, the approved change list, the generator's timeout) and ``judge-best.json`` (:data:`BEST`: the
key the candidate must beat), both beside ``proposals/``, the only folder the agent may write. A call:

1. reads the candidate list (the shared caps of ``sheet-changes.json``) and stages it, as read, in a fresh
   temporary folder, so what is judged is what the call recorded, whatever happens to the file meanwhile;
2. runs the generator (:func:`run_generator`) with ``KICAD_SKILL_SHEET_CHANGES`` naming the staged list and
   ``KICAD_SKILL_DESIGN_OUT`` a fresh, empty output folder, set in the child's environment only. The generator runs
   with an argument list (no shell parses it) in a session of its own (on Windows a process group), its output to
   a file of which only the end is read, and on timeout it is killed with everything it started. Every file of the
   real root's folder that a design write touches is hashed before and after: a run during which one changed is
   refused naming them (D-M3-4), whether the generator wrote them (its kicad_skill ignores
   ``KICAD_SKILL_DESIGN_OUT``) or another process did meanwhile. Its receipt ``drag-receipt.json`` must be there
   and speak protocol 1;
3. ranks the result by :class:`SchematicKey`: entries refused or stale plus one when the netlist kicad-cli exports
   from the judged sheets joins other pins than the board's netlist, then ERC errors, then the receipt's lint after
   the list (errors, warnings, crossings), each lower being better (:func:`judge_sheet_changes`);
4. keeps the list (``proposals/best-changes.json``, and the judged sheets with their project and receipt under
   ``proposals/best/``) and its key (``judge-best.json``) only when the key is lower than the best so far and the
   judged sheets join the board netlist's pins: a list that changes what is connected is never kept, however few
   entries it leaves refused. The best so far is read again for that comparison, and the list stored, under a lock
   beside ``judge-best.json``: calls may overlap, and one that read the best key before another kept a better list
   would otherwise keep a worse list over it.

A workspace at or under the ``proposals/`` folder of a folder holding ``schematic-setup.json`` is refused before
any file in it is read (:class:`ProposalsWorkspaceError`): ``proposals/`` is where the agent writes, and a setup it
wrote there would run a program of its choosing. A receipt that does not read (another protocol, another shape)
names the kicad_skill version that wrote it beside the judge's when the two differ.

The key to beat is the drawing as the user has it: the generator with the APPROVED list applied (or an empty list
when there is none), produced the same way as every candidate's. A workspace with no ``judge-best.json`` gets it
from the call itself: it judges the approved list first and stores that key, so a person can try a list by hand
with nothing staged but the setup; a review stages the key and saves the extra generator run.

The call is journaled as every command is (``KICAD_SKILL_JOURNAL``); its data holds the candidate list as judged,
so the review takes the kept list from the journal (:func:`judge_calls`, the reviews' shared reader), never from
``proposals/``, which the agent can write.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import signal
import subprocess  # nosec B404 - the generator's argv comes from the staged setup, and no shell parses it
import sys
import tempfile
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import IO, TYPE_CHECKING, Annotated, Protocol, cast

from filelock import FileLock, Timeout
from pydantic import AfterValidator, BaseModel, Field, ValidationError

from kicad_skill import __init__conf__
from kicad_skill.adapters.input_files import InputError, capped_json, validated
from kicad_skill.adapters.kicad_cli.checks import erc
from kicad_skill.adapters.kicad_files.drag_receipt import (
    MAX_RECEIPT_BYTES,
    RECEIPT,
    RECEIPT_PROTOCOL,
    DragReceipt,
    ReceiptEntry,
)
from kicad_skill.adapters.kicad_files.schematic_files import DESIGN_OUT_VARIABLE, SHEET_CHANGES_VARIABLE
from kicad_skill.adapters.kicad_files.sheet_changes import (
    SHEET_CHANGES,
    SheetChangeEntry,
    change_of,
    encode_sheet_changes,
    entry_of,
    merge_by_key,
    read_sheet_changes,
)
from kicad_skill.adapters.operations.checks import check_netlist_same, failing_count
from kicad_skill.adapters.operations.judge_journal import JudgeCalls, LowestKept, read_judge_calls
from kicad_skill.adapters.operations.llm_runner import PROPOSALS, JournalEnvelope
from kicad_skill.adapters.operations.proposal_files import file_sha256
from kicad_skill.adapters.operations.results import Answer, Outcome, seconds_since
from kicad_skill.domain.check.report import Severity
from kicad_skill.domain.write_guard import is_design_sheet

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence

    from kicad_skill.domain.schematic.changes import SheetChange

__all__ = [
    "BEST",
    "BEST_CHANGES",
    "BEST_FOLDER",
    "BEST_LOCK_TIMEOUT",
    "COMMAND",
    "DEFAULT_GENERATOR_TIMEOUT",
    "GENERATOR_WORD_CHARS",
    "KICAD_CHECKS",
    "LOG_BYTES",
    "LOG_LINES",
    "MAX_ARGS",
    "MAX_GENERATOR_TIMEOUT",
    "SETUP",
    "DrawingChecks",
    "GeneratorError",
    "GeneratorFailedError",
    "GeneratorPath",
    "GeneratorRun",
    "GeneratorSetup",
    "GeneratorTimeoutError",
    "GeneratorWord",
    "JudgeBest",
    "JudgeBusyError",
    "KeptList",
    "KicadChecks",
    "ProposalsWorkspaceError",
    "RealFolderWrittenError",
    "ReceiptMissingError",
    "ReceiptProtocolError",
    "SchematicJudgeData",
    "SchematicJudged",
    "SchematicKey",
    "approved_list",
    "generator_path",
    "judge_calls",
    "judge_changes",
    "judge_listed",
    "judge_sheet_changes",
    "own_scripts_folder",
    "read_best",
    "read_setup",
    "run_generator",
    "write_best",
]

#: The command's name, as its envelope and the journal carry it.
COMMAND = "schematic judge-changes"

#: The setup a review stages in its workspace, beside ``proposals/``.
SETUP = "schematic-setup.json"

#: The key to beat, in the workspace beside ``proposals/``.
BEST = "judge-best.json"

#: The list kept last, under ``proposals/``.
BEST_CHANGES = "best-changes.json"

#: The sheets judged for the list kept last, under ``proposals/``.
BEST_FOLDER = "best"

#: How long a call waits for another call in the same workspace to finish comparing and storing its list, in
#: seconds. The lock is held only while the best key is read again and a kept list is stored, never while a generator
#: or kicad-cli runs, so a wait this long means the call holding it is stuck.
BEST_LOCK_TIMEOUT = 120.0

#: A generator's time limit when the setup names none, in seconds: pwm's takes about 4 s.
DEFAULT_GENERATOR_TIMEOUT = 300.0

#: The longest time limit a setup may name, in seconds: a review's agent has an hour in all.
MAX_GENERATOR_TIMEOUT = 3600.0

#: The end of the generator's output read for an error, in bytes; the output itself goes to a file.
LOG_BYTES = 8192

#: The last lines of that end kept.
LOG_LINES = 20

#: The largest setup or best-key file read, in bytes: a setup holds an argv and four paths.
_MAX_SMALL_JSON = 64 << 10

#: The most words a generator's command may hold (the program and its arguments).
MAX_ARGS = 64

#: The longest word of a generator's command, or path the judge is given, in characters.
GENERATOR_WORD_CHARS = 4096

# Windows has no sessions: a new process group lets taskkill /T reach the tree. The constant exists only on
# Windows; elsewhere Popen requires creationflags to be 0.
_NEW_GROUP: int = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)


def _no_nul(value: str) -> str:
    """Refuse a NUL character: no argument or path can carry one to the operating system."""
    if "\x00" in value:
        raise ValueError("must not hold a NUL character")
    return value


def _no_control(value: str) -> str:
    """Refuse a control character (NUL, a line break, an escape): none belongs in a command's word or a folder."""
    if any(unicodedata.category(character) == "Cc" for character in value):
        raise ValueError("must not hold a control character")
    return value


#: A word of a generator's command (the program, an argument) or the folder it runs in, wherever one is given: on the
#: CLI, in ``schematic-generator.json`` or in a judge's setup. A word with a line break could not be written into
#: ``schematic-generator.json``, so a proposal a CLI review made with one could never be applied over MCP.
GeneratorWord = Annotated[str, Field(min_length=1, max_length=GENERATOR_WORD_CHARS), AfterValidator(_no_control)]
_PathText = Annotated[str, Field(min_length=1, max_length=GENERATOR_WORD_CHARS), AfterValidator(_no_nul)]
_Count = Annotated[int, Field(strict=True, ge=0)]


class GeneratorSetup(BaseModel, frozen=True, extra="forbid"):
    """How to run the user's generator, as a review stages it in ``schematic-setup.json``.

    Paths are absolute as a review stages them; a relative one is read against the folder the command runs in.

    Attributes:
        argv: the program and its arguments, run as they are (no shell).
        workdir: the folder it runs in.
        root: the real root ``.kicad_sch`` the generator writes; only its name and folder are used.
        netlist: the board's netlist (``.net`` or ``.kicad_pcb``) the judged sheets must join the pins of.
        changes: the approved ``sheet-changes.json``; ``None`` when there is none yet.
        timeout: seconds the generator may run before it is killed with everything it started.
    """

    argv: tuple[GeneratorWord, ...] = Field(min_length=1, max_length=MAX_ARGS)
    workdir: _PathText
    root: _PathText
    netlist: _PathText
    changes: _PathText | None = None
    timeout: Annotated[float, Field(gt=0, le=MAX_GENERATOR_TIMEOUT)] = DEFAULT_GENERATOR_TIMEOUT


class SchematicKey(BaseModel, frozen=True, extra="forbid"):
    """How good a judged drawing is; a lower :meth:`key` is better.

    Attributes:
        refused: entries the receipt lists as refused or stale, plus one when the judged sheets join other pins
            than the board's netlist.
        erc_errors: ERC errors on the judged sheets (the project's severities).
        lint_errors: readability lint errors after the list, as the receipt counts them.
        lint_warnings: lint warnings after the list.
        crossings: wires crossing without a junction after the list.
    """

    refused: _Count
    erc_errors: _Count
    lint_errors: _Count
    lint_warnings: _Count
    crossings: _Count

    def key(self) -> tuple[int, ...]:
        """The comparison key, most important first.

        Example:
            >>> SchematicKey(refused=0, erc_errors=1, lint_errors=0, lint_warnings=2, crossings=0).key()
            (0, 1, 0, 2, 0)
        """
        return (self.refused, self.erc_errors, self.lint_errors, self.lint_warnings, self.crossings)


class JudgeBest(BaseModel, frozen=True, extra="forbid"):
    """The key to beat, as ``judge-best.json`` holds it.

    Attributes:
        key: the best key so far.
        changes_sha256: the SHA-256 of the list kept with it; ``None`` for the approved drawing.
    """

    key: SchematicKey
    changes_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] | None = None


class GeneratorError(RuntimeError):
    """The generator did not produce a drawing the judge can rank.

    Attributes:
        log: the last lines of its output (stdout and stderr), at most :data:`LOG_LINES`.
    """

    def __init__(self, message: str, *, log: str) -> None:
        self.log = log
        super().__init__(f"{message}; its output ended with:\n{log}" if log else message)


class GeneratorFailedError(GeneratorError):
    """The generator could not start, exited with an error, or wrote no root the judge can read."""


class GeneratorTimeoutError(GeneratorError):
    """The generator ran past its time limit and was killed with everything it started."""


class RealFolderWrittenError(GeneratorError):
    """Files beside the real root changed while the generator ran.

    The hashes taken before and after the run cannot tell who wrote: the generator, whose kicad_skill ignores
    ``KICAD_SKILL_DESIGN_OUT``, or another process (the user regenerating, an editor saving) meanwhile. The message
    names both.

    Attributes:
        files: the names of the files added, changed or removed.
    """

    def __init__(self, message: str, *, log: str, files: Sequence[str]) -> None:
        self.files = tuple(files)
        super().__init__(message, log=log)


class ReceiptMissingError(GeneratorError):
    """The generator wrote no ``drag-receipt.json``: its kicad_skill does not apply a change list, or it writes with
    ``Sheet.write``, which applies none."""


class ReceiptProtocolError(GeneratorError):
    """The generator's receipt speaks another protocol than this kicad_skill reads."""


class ProposalsWorkspaceError(InputError):
    """The workspace is at or under the ``proposals/`` folder of a folder holding ``schematic-setup.json``.

    Attributes:
        path: the workspace, resolved.
    """

    def __init__(self, message: str, *, path: Path) -> None:
        self.path = path
        super().__init__(message)


class JudgeBusyError(RuntimeError):
    """Another judge call in the same workspace held the best key's lock past :data:`BEST_LOCK_TIMEOUT`."""


class _ReceiptWriter(BaseModel, frozen=True, extra="ignore"):
    """The one field read from a receipt that does not read as :class:`DragReceipt`: the version that wrote it."""

    kicad_skill: Annotated[str, Field(strict=True, min_length=1, max_length=64)]


@dataclass(frozen=True)
class GeneratorRun:
    """One finished generator run.

    Attributes:
        receipt: its receipt.
        root: the judged root sheet in the output folder.
        log: the last lines of its output.
        seconds: wall time.
    """

    receipt: DragReceipt
    root: Path
    log: str
    seconds: float


@dataclass(frozen=True)
class SchematicJudged:
    """One judged change list.

    Attributes:
        changes: the list as judged.
        run: the generator's run.
        netlist_same: whether the judged sheets join the board netlist's pins.
        erc_errors: ERC errors on the judged sheets.
        key: the result's key.
    """

    changes: tuple[SheetChangeEntry, ...]
    run: GeneratorRun
    netlist_same: bool
    erc_errors: int
    key: SchematicKey


class DrawingChecks(Protocol):
    """The checks of a judged drawing that need KiCad: the pins it joins, and its ERC."""

    def netlist_same(self, netlist: Path, root: Path) -> bool:
        """Whether the sheets under ``root`` join the same pins as ``netlist``."""
        ...

    def erc_errors(self, root: Path) -> int:
        """How many ERC errors the sheets under ``root`` have."""
        ...


class KicadChecks:
    """The checks through kicad-cli: :func:`~.checks.check_netlist_same` and the ERC adapter."""

    def netlist_same(self, netlist: Path, root: Path) -> bool:
        """Whether kicad-cli's netlist of ``root`` joins the same pins as ``netlist`` (net names ignored).

        Raises:
            InputError: ``netlist`` is not an existing ``.net``, ``.kicad_sch`` or ``.kicad_pcb``.
            KicadCliError: kicad-cli could not read a schematic.
        """
        return check_netlist_same(netlist, root).answer is Answer.YES

    def erc_errors(self, root: Path) -> int:
        """KiCad's ERC errors on ``root``, its project's severities applied.

        Raises:
            KicadCliError: kicad-cli is missing or could not check the file.
            ReportError: the report is not the JSON shape KiCad 10 writes.
        """
        return failing_count(erc(root), Severity.ERROR)


#: The checks a judge uses unless a test hands it others.
KICAD_CHECKS = KicadChecks()


class SchematicJudgeData(BaseModel, frozen=True):
    """What one ``schematic judge-changes`` call found.

    Attributes:
        workspace: the folder the call judged in (its setup and best key are there).
        changes: the list as judged, entry by entry: the approved entries the candidate does not replace, then the
            candidate in its own order (``restored`` are the former); what a review takes from the journal.
        before: the key it had to beat.
        after: its own key.
        kept: whether it was kept (its key lower than ``before``).
        applied: how many entries the generator applied.
        stale: the entries it skipped as stale, each with what was found.
        refused: the entries it refused, each with the reason.
        netlist_same: whether the judged sheets join the board netlist's pins.
        best: ``proposals/best-changes.json`` when the list was kept; ``None`` otherwise.
        seconds: wall time.
        restored: the approved entries the candidate named no entry for, judged with it.
    """

    workspace: str
    changes: tuple[SheetChangeEntry, ...]
    before: SchematicKey
    after: SchematicKey
    kept: bool
    applied: int
    stale: tuple[ReceiptEntry, ...]
    refused: tuple[ReceiptEntry, ...]
    netlist_same: bool
    best: str | None
    seconds: float
    restored: tuple[SheetChangeEntry, ...] = ()


def read_setup(path: Path) -> GeneratorSetup:
    """The setup ``path`` holds.

    Raises:
        InputError: the file is missing, larger than 64 KiB, not JSON or not a setup (one ``field: reason`` each).
    """
    source, held = capped_json(path, role="schematic setup", max_bytes=_MAX_SMALL_JSON)
    return validated(GeneratorSetup, held, source=source)


def read_best(workspace: Path) -> JudgeBest | None:
    """The key to beat in ``workspace``; ``None`` when it holds no ``judge-best.json``.

    Raises:
        InputError: the file is larger than 64 KiB, not JSON or not a best key.
    """
    path = workspace / BEST
    if not path.exists():
        return None
    source, held = capped_json(path, role="best key", max_bytes=_MAX_SMALL_JSON)
    return validated(JudgeBest, held, source=source)


def write_best(workspace: Path, best: JudgeBest) -> Path:
    """Write ``best`` as ``judge-best.json`` into ``workspace`` and return its path."""
    path = workspace / BEST
    path.write_bytes(best.model_dump_json(indent=2).encode("utf-8") + b"\n")
    return path


@dataclass(frozen=True)
class GeneratorPath:
    """The ``PATH`` a generator's name is looked up on and its run inherits: kicad-skill's own scripts folder off.

    Attributes:
        value: ``PATH`` without those entries, the rest in its order; ``None`` when the environment has no ``PATH``.
        skipped: the entries taken off, as ``PATH`` spelled them.
    """

    value: str | None
    skipped: tuple[str, ...]


def own_scripts_folder() -> Path | None:
    """The scripts folder of the environment kicad-skill runs in (``bin``, on Windows ``Scripts``, below
    ``sys.prefix``); ``None`` when that is no venv.

    A ``uv run`` project venv and a ``uvx`` archive are venvs. A system interpreter is not: its scripts folder is
    where every other program lives too (``/usr/bin``), so it is never taken off.
    """
    if sys.prefix == sys.base_prefix:
        return None
    return Path(sys.prefix, "Scripts" if sys.platform == "win32" else "bin")


def _resolved(entry: str) -> Path | None:
    """A ``PATH`` entry resolved; ``None`` for an empty one or one that cannot be resolved."""
    if not entry:
        return None
    try:
        return Path(entry).resolve()
    except (OSError, RuntimeError, ValueError):
        return None


def generator_path(env: Mapping[str, str] = os.environ) -> GeneratorPath:
    """``env``'s ``PATH`` with kicad-skill's own scripts folder (:func:`own_scripts_folder`) taken off.

    ``uv run`` and ``uvx`` put that folder first on the ``PATH`` of kicad-skill and of every command the review's
    agent runs, so a bare ``python`` there names kicad-skill's interpreter, not the one the user's shell runs (user
    decision on the M3 failure-modes F4, "Skip kicad-skill's own env"). Entries are compared once resolved, so a
    spelling with a link or a trailing separator is taken off too; every other entry keeps its place.

    Example:
        >>> generator_path({}).value is None
        True
    """
    path = env.get("PATH")
    own = own_scripts_folder()
    if path is None or own is None:
        return GeneratorPath(value=path, skipped=())
    target = own.resolve()
    entries = path.split(os.pathsep)
    skipped = tuple(entry for entry in entries if _resolved(entry) == target)
    kept = [entry for entry in entries if entry not in skipped]
    return GeneratorPath(value=os.pathsep.join(kept), skipped=skipped)


def _touched(folder: Path, root: Path) -> dict[str, str]:
    """The SHA-256 of every file in ``folder`` a design write to ``root`` can touch, by name.

    The sheets (``*.kicad_sch``, the children are written beside the root, KiCad's autosave copies not:
    :func:`~kicad_skill.domain.write_guard.is_design_sheet`), the root's ``.kicad_pro``, the change list and the
    receipt. Only these are held, one hash each, however many other files the folder holds.
    """
    names = {root.with_suffix(".kicad_pro").name, SHEET_CHANGES, RECEIPT}
    if not folder.is_dir():
        return {}
    return {
        entry.name: file_sha256(entry)
        for entry in folder.iterdir()
        if (is_design_sheet(entry.name) or entry.name in names) and entry.is_file()
    }


def _differing(before: dict[str, str], after: dict[str, str]) -> list[str]:
    return sorted(name for name in before.keys() | after.keys() if before.get(name) != after.get(name))


def _tail(stream: IO[bytes]) -> str:
    """The last :data:`LOG_LINES` lines of the output file, read from its last :data:`LOG_BYTES` bytes only.

    When the output is longer, the first of those lines can be cut at its start: it is shown as it was read.
    """
    size = stream.seek(0, os.SEEK_END)
    stream.seek(max(0, size - LOG_BYTES))
    lines = stream.read(LOG_BYTES).decode("utf-8", errors="replace").splitlines()
    return "\n".join(lines[-LOG_LINES:]).strip()


def _stop_tree(process: subprocess.Popen[bytes]) -> None:
    """Kill ``process`` and everything it started (its session's process group, or on Windows its tree)."""
    if sys.platform == "win32":
        subprocess.run(  # noqa: S603  # nosec B603 B607 - taskkill with a pid this module started
            ["taskkill", "/T", "/F", "/PID", str(process.pid)],  # noqa: S607
            capture_output=True,
            check=False,
        )
    else:
        with contextlib.suppress(ProcessLookupError):  # every process of the group is gone already
            os.killpg(process.pid, signal.SIGKILL)
    process.wait()


def _empty_folder(out: Path) -> Path:
    resolved = out.resolve()
    if not resolved.is_dir():
        raise InputError(f"output folder {resolved} does not exist")
    if any(resolved.iterdir()):
        raise InputError(f"output folder {resolved} is not empty: a receipt left there would be read as this run's")
    return resolved


def _launch(setup: GeneratorSetup, env: dict[str, str], output: IO[bytes]) -> subprocess.Popen[bytes]:
    try:
        # Trust boundary: the argv is the user's own generator command, fixed when the review was staged; no shell
        # parses it, and it runs as the user who started the review.
        return subprocess.Popen(  # noqa: S603  # nosec B603
            setup.argv,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            cwd=setup.workdir,
            env=env,
            start_new_session=sys.platform != "win32",
            creationflags=_NEW_GROUP,
        )
    except (OSError, ValueError) as exc:
        raise GeneratorFailedError(f"cannot start the generator {setup.argv[0]}: {exc}", log="") from None


def _child_environment(base: Mapping[str, str], *, changes: Path, out: Path) -> dict[str, str]:
    """``base`` with the two variables set and kicad-skill's own scripts folder off ``PATH``
    (:func:`generator_path`)."""
    child = {**base, SHEET_CHANGES_VARIABLE: str(changes), DESIGN_OUT_VARIABLE: str(out)}
    path = generator_path(base).value
    if path is not None:
        child["PATH"] = path
    return child


def _run(setup: GeneratorSetup, *, changes: Path, out: Path, env: Mapping[str, str]) -> tuple[int | None, str]:
    """Run the generator to its end or its timeout; its exit code (``None`` when killed) and its output's end."""
    child = _child_environment(env, changes=changes, out=out)
    with tempfile.TemporaryFile() as output:
        process = _launch(setup, child, output)
        try:
            code: int | None = process.wait(timeout=setup.timeout)
        except subprocess.TimeoutExpired:
            _stop_tree(process)
            code = None
        return code, _tail(output)


def _protocol(held: object) -> object:
    """The ``protocol`` a receipt's JSON names; ``None`` when it is not an object or names none."""
    return cast("dict[str, object]", held).get("protocol") if isinstance(held, dict) else None


def _version_skew(held: object) -> str:
    """The receipt writer's version beside the judge's, when the receipt ``held`` names another than this one.

    Empty when it names this version, or none that reads.
    """
    try:
        theirs = _ReceiptWriter.model_validate(held).kicad_skill
    except ValidationError:
        return ""
    if theirs == __init__conf__.version:
        return ""
    return f" (written by kicad_skill {theirs}, this judge runs kicad_skill {__init__conf__.version})"


def _receipt(out: Path, *, log: str) -> DragReceipt:
    path = out / RECEIPT
    if not path.is_file():
        raise ReceiptMissingError(
            f"the generator wrote no {RECEIPT} into {out}: its kicad_skill does not apply a change list (update the "
            "kicad_skill the generator imports), or the generator writes with Sheet.write, which applies none (a "
            "review needs a design written with Schematic.write)",
            log=log,
        )
    source, held = capped_json(path, role="drag receipt", max_bytes=MAX_RECEIPT_BYTES)
    if (protocol := _protocol(held)) != RECEIPT_PROTOCOL:
        raise ReceiptProtocolError(
            f"the generator's {RECEIPT} speaks protocol {protocol!r}, this kicad_skill reads {RECEIPT_PROTOCOL}"
            f"{_version_skew(held)}: use the same kicad_skill for the generator and the review",
            log=log,
        )
    try:
        return validated(DragReceipt, held, source=source)
    except InputError as error:
        if not (skew := _version_skew(held)):
            raise
        raise InputError(f"{error}{skew}: use the same kicad_skill for the generator and the review") from error


def run_generator(
    setup: GeneratorSetup, *, changes: Path, out: Path, env: Mapping[str, str] = os.environ
) -> GeneratorRun:
    """Run the generator with the list ``changes`` into the empty folder ``out`` and read its receipt.

    The generator's environment is ``env`` with the two variables set and kicad-skill's own scripts folder taken
    off ``PATH`` (:func:`generator_path`), so a program it starts by name is the one the user's shell would start.
    The files beside the real root that a design write touches are hashed before and after the run, whatever way
    it ended.

    Raises:
        InputError: ``out`` is missing or not empty, or the receipt is not JSON within its caps or not a receipt.
        RealFolderWrittenError: a file beside the real root was added, changed or removed while the generator ran,
            by it or by another process.
        GeneratorTimeoutError: the generator ran past ``setup.timeout`` and was killed with its children.
        GeneratorFailedError: it could not start, exited non-zero, or its receipt names no root of ``setup.root``'s
            name.
        ReceiptMissingError: it wrote no receipt into ``out``.
        ReceiptProtocolError: its receipt speaks another protocol.
    """
    started = time.monotonic()
    folder_out = _empty_folder(out)
    root = Path(setup.workdir, setup.root).resolve()
    before = _touched(root.parent, root)
    code, log = _run(setup, changes=changes, out=folder_out, env=env)
    if changed := _differing(before, _touched(root.parent, root)):
        raise RealFolderWrittenError(
            f"{', '.join(changed)} beside {root} changed while the generator ran: either its kicad_skill ignores "
            f"{DESIGN_OUT_VARIABLE} and wrote the real sheets (update the kicad_skill the generator imports), or the "
            "generator writes with Sheet.write, which an older kicad_skill lets write the real sheet (a review needs a "
            "design written with Schematic.write), or another process wrote them meanwhile (run again once nothing "
            "else writes the design)",
            log=log,
            files=changed,
        )
    if code is None:
        raise GeneratorTimeoutError(f"the generator ran longer than {setup.timeout:g} s and was killed", log=log)
    if code != 0:
        # No receipt exists to name the generator's version; a generator importing another kicad_skill can fail on
        # the change list this one staged, so the judge's own version is the half of the comparison it can give.
        raise GeneratorFailedError(
            f"the generator exited with {code} (this judge runs kicad_skill {__init__conf__.version})", log=log
        )
    receipt = _receipt(folder_out, log=log)
    if not receipt.written or receipt.written[0] != root.name:
        raise GeneratorFailedError(
            f"the generator's root is {receipt.written[0] if receipt.written else 'missing'}, not {root.name}: the "
            "setup's root must be the file the generator writes",
            log=log,
        )
    return GeneratorRun(receipt=receipt, root=folder_out / root.name, log=log, seconds=seconds_since(started))


def judge_sheet_changes(
    setup: GeneratorSetup, changes: Path, *, out: Path, checks: DrawingChecks = KICAD_CHECKS
) -> SchematicJudged:
    """Run the generator with the list ``changes`` into ``out`` and rank the drawing it writes.

    Raises:
        InputError: the list is missing or malformed (Task 14's caps), ``out`` is missing or not empty, or the
            netlist is not an existing ``.net`` or ``.kicad_pcb``.
        GeneratorError: the generator could not produce a drawing (see :func:`run_generator`).
        KicadCliError, ReportError: kicad-cli could not export the netlist or check the sheets.
    """
    entries = tuple(entry_of(change) for change in read_sheet_changes(changes))
    run = run_generator(setup, changes=changes, out=out)
    receipt = run.receipt
    same = checks.netlist_same(Path(setup.workdir, setup.netlist).resolve(), run.root)
    errors = checks.erc_errors(run.root)
    key = SchematicKey(
        refused=len(receipt.refused) + len(receipt.stale) + (0 if same else 1),
        erc_errors=errors,
        lint_errors=receipt.lint_after.errors,
        lint_warnings=receipt.lint_after.warnings,
        crossings=receipt.lint_after.crossings,
    )
    return SchematicJudged(changes=entries, run=run, netlist_same=same, erc_errors=errors, key=key)


def _staged(listed: bytes, folder: Path) -> Path:
    """``listed`` written as a change list in the fresh folder ``folder``."""
    folder.mkdir()
    path = folder / SHEET_CHANGES
    path.write_bytes(listed)
    return path


def judge_listed(
    setup: GeneratorSetup, listed: bytes, *, work: Path, name: str, checks: DrawingChecks = KICAD_CHECKS
) -> SchematicJudged:
    """The change list ``listed`` (its bytes) judged in its own new folders under ``work``.

    ``<name>/`` holds the list as ``sheet-changes.json``, ``<name>-out/`` the sheets the generator writes; both must
    not exist yet. The review judges the approved list and the list it kept this way, as every call here does.

    Raises:
        InputError, GeneratorError, KicadCliError, ReportError: as :func:`judge_sheet_changes`.
        FileExistsError: one of the two folders exists already.
    """
    out = work / f"{name}-out"
    out.mkdir()
    return judge_sheet_changes(setup, _staged(listed, work / name), out=out, checks=checks)


def approved_list(setup: GeneratorSetup) -> bytes:
    """The approved list's bytes as a judge stages them (read within the list's caps, encoded again); an empty list
    when the setup names none.

    Raises:
        InputError: the approved list is missing or malformed.
    """
    return encode_sheet_changes(_approved_changes(setup))


def _approved_changes(setup: GeneratorSetup) -> tuple[SheetChange, ...]:
    """The approved list's changes; none when the setup names no list.

    Raises:
        InputError: the approved list is missing or malformed.
    """
    if setup.changes is None:
        return ()
    return read_sheet_changes(Path(setup.workdir, setup.changes))


@dataclass(frozen=True)
class _Merged:
    """A candidate merged with the approved list: the bytes judged, and the approved entries it kept."""

    listed: bytes
    restored: tuple[SheetChangeEntry, ...]


def _merged(setup: GeneratorSetup, changes: str | Path) -> _Merged:
    """The candidate ``changes`` merged into the approved list by key, as ``schematic apply-review`` merges a review's
    list (:func:`~kicad_skill.adapters.kicad_files.sheet_changes.merge_by_key`).

    An agent that leaves out an approved entry it does not mean to change would otherwise be judged without it, and
    a proposal of such a list would never apply as judged: apply-review puts the entry back (failure-modes F5).

    Raises:
        InputError: the approved list or the candidate is missing or malformed, either holds two entries for one
            thing, or the merge holds more entries than a list may.
    """
    approved = tuple(entry_of(change) for change in _approved_changes(setup))
    candidate = tuple(entry_of(change) for change in read_sheet_changes(changes))
    merged = merge_by_key(approved, candidate, changes_name=str(changes))
    # merge_by_key puts the approved entries the candidate lacks first, then the candidate whole.
    restored = merged[: len(merged) - len(candidate)]
    return _Merged(encode_sheet_changes(tuple(change_of(entry) for entry in merged)), restored)


def _replace(path: Path) -> None:
    """Make room for a file or folder at ``path``: whatever is there goes, a link itself rather than its target."""
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def _keep(workspace: Path, listed: bytes, judged: SchematicJudged) -> Path:
    """Store the kept list and its judged sheets under ``proposals/``; return the list's path."""
    proposals = workspace / PROPOSALS
    proposals.mkdir(exist_ok=True)
    kept = proposals / BEST_CHANGES
    _replace(kept)
    kept.write_bytes(listed)
    best = proposals / BEST_FOLDER
    _replace(best)
    best.mkdir()
    root = judged.run.root
    names = [*judged.run.receipt.written, root.with_suffix(".kicad_pro").name, RECEIPT]
    for name in names:
        if (root.parent / name).is_file():
            shutil.copyfile(root.parent / name, best / name)
    return kept


def _best_lock(folder: Path) -> FileLock:
    """The lock a call holds from reading the best key again to storing its kept list, beside ``judge-best.json``.

    The operating system releases it when its holder dies, so a lock file left behind blocks nobody.
    """
    return FileLock(folder / f".{BEST}.lock", timeout=BEST_LOCK_TIMEOUT)


def _decide(folder: Path, listed: bytes, judged: SchematicJudged, *, first: JudgeBest) -> tuple[JudgeBest, Path | None]:
    """The best key ``judged`` had to beat, and the kept list's path when it beat it (``None`` otherwise).

    Calls in one workspace may overlap (an agent may start several judge calls at once). Each judges without the
    lock, then reads the best key again under it, so a list kept meanwhile by another call is the one to beat: a
    worse list is never kept over a better one, and ``judge-best.json`` names the list ``best-changes.json`` holds.
    ``first`` is the key the call read (or judged) before it ran; it stands in when ``judge-best.json`` is gone.

    Raises:
        JudgeBusyError: another call held the lock past :data:`BEST_LOCK_TIMEOUT`.
        InputError: the best key is larger than 64 KiB, not JSON or not a best key.
    """
    lock = _best_lock(folder)
    try:
        with lock:
            best = read_best(folder)
            if best is None:
                best = first
                write_best(folder, best)
            if not (judged.netlist_same and judged.key.key() < best.key.key()):
                return best, None
            path = _keep(folder, listed, judged)
            write_best(folder, JudgeBest(key=judged.key, changes_sha256=hashlib.sha256(listed).hexdigest()))
            return best, path
    except Timeout as exc:
        raise JudgeBusyError(
            f"another judge call in {folder} has held {lock.lock_file} for {BEST_LOCK_TIMEOUT:.0f} s; it is stuck: "
            "stop it, then judge the list again"
        ) from exc


def _refuse_proposals(folder: Path) -> None:
    """Refuse ``folder`` (resolved) when it, or a folder above it, is the ``proposals/`` of a folder with a setup.

    Raises:
        ProposalsWorkspaceError: it is.
    """
    for above in (folder, *folder.parents):
        if above.name == PROPOSALS and (above.parent / SETUP).is_file():
            raise ProposalsWorkspaceError(
                f"{folder} is at or under {above}, where a review's agent writes: a judge runs only in the "
                f"workspace beside it, {above.parent}",
                path=folder,
            )


def judge_changes(
    changes: str | Path, *, workspace: Path | None = None, checks: DrawingChecks = KICAD_CHECKS
) -> Outcome:
    """Judge the candidate list ``changes`` in ``workspace`` (default: the working folder); keep it when better.

    The candidate is judged merged with the approved list (:func:`_merged`): an approved entry stays unless the
    candidate holds an entry for the same thing (a move or a turn of one unit, a label, a block, a part's text, a flag),
    which replaces it; ``data.restored`` names the approved entries kept, ``data.changes`` the whole list judged. The
    answer is ``yes`` when the list was kept (its key lower than the best so far, its sheets joining the board
    netlist's pins), ``no`` otherwise. The best so far is read again once the candidate is judged, under a lock
    (:func:`_decide`), so of two overlapping calls the one comparing second has to beat what the other kept.

    Raises:
        ProposalsWorkspaceError: ``workspace`` is at or under the ``proposals/`` folder of a folder holding a setup.
        InputError: the setup, the best key, the approved list or the candidate is missing or malformed, the
            candidate holds two entries for one thing, or the merge holds more entries than a list may.
        GeneratorError: the generator could not produce a drawing for the approved list or the candidate.
        KicadCliError, ReportError: kicad-cli could not export the netlist or check the sheets.
        JudgeBusyError: another call in the workspace held the best key's lock past :data:`BEST_LOCK_TIMEOUT`.
    """
    started = time.monotonic()
    folder = (workspace if workspace is not None else Path.cwd()).resolve()
    _refuse_proposals(folder)
    setup = read_setup(folder / SETUP)
    merged = _merged(setup, changes)
    listed = merged.listed
    with tempfile.TemporaryDirectory(prefix="kicad_skill_judge_") as tmp:
        work = Path(tmp)
        first = read_best(folder)
        if first is None:
            first = JudgeBest(
                key=judge_listed(setup, approved_list(setup), work=work, name="approved", checks=checks).key
            )
        judged = judge_listed(setup, listed, work=work, name="candidate", checks=checks)
        best, path = _decide(folder, listed, judged, first=first)
    kept = path is not None
    receipt = judged.run.receipt
    data = SchematicJudgeData(
        workspace=str(folder),
        changes=judged.changes,
        before=best.key,
        after=judged.key,
        kept=kept,
        applied=len(receipt.applied),
        stale=receipt.stale,
        refused=receipt.refused,
        netlist_same=judged.netlist_same,
        best=None if path is None else str(path),
        seconds=seconds_since(started),
        restored=merged.restored,
    )
    return Outcome(command=COMMAND, answer=Answer.YES if kept else Answer.NO, data=data)


def _any_list(entries: tuple[SheetChangeEntry, ...]) -> bool:
    del entries
    return True


@dataclass(frozen=True)
class KeptList:
    """A kept judge call's list and the key it was kept with, as the journal holds them.

    Attributes:
        changes: the list as judged.
        after: its key.
    """

    changes: tuple[SheetChangeEntry, ...]
    after: SchematicKey


def judge_calls(
    envelopes: Iterable[JournalEnvelope],
    workspace: Path,
    *,
    accepts: Callable[[tuple[SheetChangeEntry, ...]], bool] = _any_list,
) -> JudgeCalls[KeptList]:
    """The ``schematic judge-changes`` calls in ``workspace`` (resolved) among ``envelopes``, and the best kept.

    Read once, as a stream, by the reviews' shared reader
    (:func:`~kicad_skill.adapters.operations.judge_journal.read_judge_calls`). A kept call answered yes with
    :class:`SchematicJudgeData` saying so. A call that could not run and one whose data does not read as
    :class:`SchematicJudgeData` are judged but not kept; a call in another workspace is not counted at all. Of the
    kept lists only the one ``accepts`` takes with the lowest key is held, the later of equal keys
    (:class:`~kicad_skill.adapters.operations.judge_journal.LowestKept`: overlapping calls journal in another order
    than they kept in); every kept call is counted.

    Args:
        envelopes: the judge command's envelopes, in the order they ran.
        workspace: the review's workspace, resolved.
        accepts: whether a kept list may be the one held; by default every one may.
    """
    return read_judge_calls(
        envelopes,
        model=SchematicJudgeData,
        ours=lambda data: data.workspace == str(workspace),
        kept=lambda data: KeptList(data.changes, data.after) if data.kept else None,
        policy=LowestKept[KeptList](accepts=lambda kept: accepts(kept.changes), rank=lambda kept: kept.after.key()),
    )
