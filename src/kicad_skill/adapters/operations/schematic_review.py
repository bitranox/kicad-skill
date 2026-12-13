"""``schematic review``: Claude Code, run headless, reviews a generated schematic and leaves a proposal beside it.

A schematic drawn by a generator program (a Python script that builds the design with kicad_skill and writes it)
changes only through a change list the generator applies to its own output (``sheet-changes.json``, Tasks 13-15).
The review first runs the generator once itself with the list approved so far (``sheet-changes.json`` beside the
root, or none): that is the drawing as the user has it (F13), and its key is the one to beat. The run is the
judge's own (:func:`~kicad_skill.adapters.operations.schematic_judge.judge_listed`), so a generator whose
kicad_skill ignores ``KICAD_SKILL_DESIGN_OUT`` is refused here, before the agent costs anything (D-M3-4), and so is a
drawing whose sheets join other pins than the board's netlist (:class:`NetlistDiffersError`): every list the agent
made would be judged against that netlist, so none could be proposed.

The agent then works in a folder of its own (:func:`~kicad_skill.adapters.operations.llm_runner.agent_workspace`),
staged with (:func:`stage_review`):

* ``schematic-setup.json``: how the judge runs the generator (its argv, the program resolved here against the
  folder the review started in, that folder, the real root, the board's netlist, the approved list);
* ``judge-best.json``: the approved drawing's key, so the judge's first call needs no extra generator run;
* ``proposals/changes.json``: the approved list, which the judge merges each of the agent's lists into;
* ``drawing/``: the approved drawing's sheets, project and receipt, read-only, and ``drawing.pdf``, its pages;
* ``schematic-readability.md``: the rules page;

and its brief (:func:`review_brief`). Its fence (:func:`agent_rules`): Bash only for ``schematic judge-changes``,
``schematic check`` and ``schematic --help``, writes only under ``proposals/``.

What the agent says decides nothing. The lists its judge kept are read from the journal the commands write, outside
the agent's reach (:func:`read_review_calls`); the agent's best is the kept list with the lowest key, not the one
journaled last (overlapping judge calls journal in another order than they kept in). The best that holds one entry
per key (:func:`~kicad_skill.adapters.kicad_files.sheet_changes.entry_key`; a list with two for one is one
``schematic apply-review`` refuses), the later of equal keys, is judged again here, by the same judge on a fresh
folder, and only when its key is lower than the approved drawing's and its sheets join the board's pins is a proposal
folder written beside the root (:func:`~kicad_skill.adapters.operations.schematic_proposal.write_schematic_proposal`),
answer ``yes``; otherwise nothing is written and the answer is ``no``. The sheets are never written:
``schematic apply-review`` writes the list once the user has looked.

A run stopped at its timeout or its cost cap is judged on what its journal holds by then. A run that did not end
normally and journaled no judge call is an error (:class:`~kicad_skill.adapters.operations.llm_runner.AgentRunError`),
never a ``no``; so is a run whose every judge call ended in an error (M2's user decision on failure-modes finding
F3). Everything that can refuse the review is checked before the generator or the agent runs: the root sheet and its
file name (one a report can hold), the netlist, the generator's program, the approved list, ``claude``,
``kicad-skill``, ``kicad-cli``, and the proposal folder, created first so no second review of the root can take its
name.

The CLI takes the generator's command after the root. The MCP tool takes none: it runs only the project's own
generator, which :data:`GENERATOR_FILE` beside the root names (:func:`project_review`), and refuses without that file.

Memory and time: the review holds the setup, the approved list (capped by its reader) and the inputs' hashes (one
per input, at most :data:`~kicad_skill.adapters.operations.schematic_proposal.MAX_INPUTS`); the staged sheets are
copied a file at a time, never held. The journal is read as a stream after the agent's run: the counts, the first
error and the one best kept list with one entry per key (at most 256 entries) are held, nothing else of a call, so
the number of judge calls does not decide the memory. Time: two generator runs and their KiCad checks (the approved
list and the re-judge), three PDF plots (the staged drawing, before and after), and the agent's run.
"""

from __future__ import annotations

import os
import shutil
import stat
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from kicad_skill.adapters.claude_code.rules import SCHEMATIC_RULES_PAGE, schematic_rules
from kicad_skill.adapters.input_files import InputError, capped_json, existing_file, validated
from kicad_skill.adapters.kicad_cli.render import schematic_pdf
from kicad_skill.adapters.kicad_cli.runner import find_kicad_cli
from kicad_skill.adapters.kicad_files.sheet_changes import (
    SHEET_CHANGES,
    AnyEntry,
    SheetFile,
    entry_key,
)
from kicad_skill.adapters.operations.judge_journal import require_judged
from kicad_skill.adapters.operations.llm_config import DEFAULT_LLM_MODEL
from kicad_skill.adapters.operations.llm_runner import (
    PROPOSALS,
    TARGET_CHARS,
    AgentRunData,
    AgentSettings,
    Workspace,
    agent_ready,
    agent_workspace,
    fence,
    iter_journal,
    review_with_llm,
)
from kicad_skill.adapters.operations.proposal_files import proposal_folder
from kicad_skill.adapters.operations.results import Answer, Outcome, seconds_since
from kicad_skill.adapters.operations.schematic_judge import (
    BEST_FOLDER,
    KICAD_CHECKS,
    MAX_ARGS,
    SETUP,
    DrawingChecks,
    GeneratorSetup,
    GeneratorWord,
    JudgeBest,
    KeptList,
    SchematicJudged,
    SchematicKey,
    approved_list,
    generator_path,
    judge_calls,
    judge_listed,
    write_best,
)
from kicad_skill.adapters.operations.schematic_judge import COMMAND as JUDGE_COMMAND
from kicad_skill.adapters.operations.schematic_proposal import (
    ReviewedDrawing,
    SchematicInputs,
    SchematicRender,
    SchematicReport,
    encode_entries,
    entries_digest,
    judged_files,
    schematic_inputs,
    write_schematic_proposal,
)
from kicad_skill.domain.schematic.lint import FIELD_DISTANCE, POWER_CLEARANCE
from kicad_skill.domain.schematic.reroute import TURN_LENGTH_FACTOR, TURN_MAX_PINS

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Mapping, Sequence

    from kicad_skill.adapters.operations.judge_journal import JudgeCalls
    from kicad_skill.adapters.operations.llm_config import LlmSettings

__all__ = [
    "APPROVED_NAME",
    "COMMAND",
    "DRAWING_FOLDER",
    "DRAWING_PDF",
    "ENTRY_KINDS",
    "GENERATOR_FILE",
    "KICAD_TOOLS",
    "MAX_GENERATOR_FILE_BYTES",
    "GeneratorFile",
    "GeneratorFileMissingError",
    "GeneratorMissingError",
    "NamedGenerator",
    "NetlistDiffersError",
    "ProjectReview",
    "ReviewSchematicInput",
    "ReviewSchematicToolInput",
    "SchematicReviewData",
    "SchematicReviewRequest",
    "SchematicTools",
    "StagedReview",
    "agent_rules",
    "generator_argv",
    "project_generator",
    "project_review",
    "read_generator_file",
    "read_review_calls",
    "review_brief",
    "review_schematic",
    "schematic_review_request",
    "stage_review",
]

#: The command's name, as its envelope carries it.
COMMAND = "schematic review"

#: The approved list's name under ``proposals/`` in the agent's folder: the list its own lists start from.
APPROVED_NAME = "changes.json"

#: The folder in the agent's folder holding the approved drawing's sheets, read-only.
DRAWING_FOLDER = "drawing"

#: The approved drawing's pages, one a sheet, in the agent's folder.
DRAWING_PDF = "drawing.pdf"

#: The file beside the root sheet that names the project's own generator: the only program the MCP tool runs.
GENERATOR_FILE = "schematic-generator.json"

#: The most bytes :data:`GENERATOR_FILE` may hold; one names a command of a few words.
MAX_GENERATOR_FILE_BYTES = 1 << 16

#: :data:`GENERATOR_FILE`'s format, as a refusal shows it.
_GENERATOR_FILE_FORMAT = (
    '{"argv": ["python", "attiny/schematic.py", "smd"], "workdir": "../.."} (argv: the program and its arguments, '
    'run without a shell; workdir: the folder it runs in, relative to this file\'s folder, default ".")'
)

#: The entry kinds a change list may hold, as the agent's brief names them. A task that adds a kind extends this
#: one text and nothing else of the brief.
ENTRY_KINDS = (
    'a symbol move `{"kind": "move", "sheet": "top.kicad_sch", "ref": "R2", "unit": 1, "from": [76.2, 50.8], '
    '"dx": 2.54, "dy": 0}` (`unit` 1 for a single-unit part), a symbol turn `{"kind": "turn", "sheet": '
    '"top.kicad_sch", "ref": "R2", "unit": 1, "from": [76.2, 50.8], "angle": 90}` (counterclockwise about the '
    "symbol's origin, which stays where it is: 90, 180 or 270; the part's wires are deleted and routed again; the "
    "turn is refused when it adds a lint error, a wire crossing or a stretch of wire 1.27 mm beside another, when "
    f"its new wires are {TURN_LENGTH_FACTOR:g} times as long as the deleted ones or longer and the lint (errors, "
    "then warnings, then crossings) does not get lower, when the part has more than "
    f"{TURN_MAX_PINS} wired pins, or when the turns of the list have used up its route search budget), a label "
    'move `{"kind": "label", "sheet": "top.kicad_sch", "net": "MID", "from": [63.5, 50.8], '
    '"dx": 2.54, "dy": 0}` (a label, hierarchical label or power symbol; one on a wire\'s middle may only slide '
    'along that wire) and a block move or turn `{"kind": "block", "sheet": "top.kicad_sch", "block": "mcu", '
    '"from": [101.6, 76.2], "dx": 0, "dy": 5.08, "angle": 0}` (the units of the netlist block `block`, named as '
    'the board names it, or of the parts `"parts": ["R1", "C1"]` given instead of `block`; the block turns by '
    "`angle`, counterclockwise 0, 90, 180 or 270, about its centre `from`, then shifts by `dx` and `dy`; its "
    "centre is the centre of the box around the members' symbol bodies (their outlines, pins left out) where the "
    "generator draws them, snapped to the nearest 1.27 mm grid point; wires among the members, and a frame "
    "holding the members and no other part, move with them, and wires to other parts are dragged for a move and "
    "routed again for a turn, which is refused as a symbol turn is, and when more than "
    f"{TURN_MAX_PINS} member pins are on such wires) and a text move "
    '`{"kind": "field", "sheet": "top.kicad_sch", "ref": "U3", "unit": 1, "field": "value", "from": [152.4, 83.82], '
    '"dx": -2.54, "dy": 0}` (the part\'s `reference` or `value` text, `from` its symbol\'s origin; refused when the '
    "text then lies over other text, a body (its own part's too), a power symbol, a label or a wire, stands more "
    f"than {FIELD_DISTANCE:g} mm from its own body or nearer another part's body than its own, or lies over a pin's "
    "line) and a flag move "
    '`{"kind": "flag", "sheet": "top.kicad_sch", "from": [113.03, 105.41], "dx": -2.54, "dy": 0}` (the '
    "`PWR_FLAG` standing at `from`: the point where its own wire leaves its line slides by `dx` and `dy` along "
    "that line, the wire is drawn again from there and the flag stands at its end; a flag drawn on its line "
    "itself gets a wire of its own, even with `dx` and `dy` 0; refused when the new point is on no wire through "
    f"the old one or the flag then stands closer than {POWER_CLEARANCE:g} mm to a part's body). Each entry applies "
    "to the drawing the entries before it left, so a turn or a text move listed after a move of its unit names in "
    "`from` where that move put the origin, and a flag an earlier entry carried names in `from` where it stands "
    "after that entry. A list holds at most one move and one turn for a part's unit (its `sheet`, `ref` and "
    "`unit`), one entry for a "
    "label (its `sheet`, `net` and `from`), one for a block (its `sheet` and its `block`, or its `parts` in any "
    "order), one for a part's text (its `sheet`, `ref`, `unit` and `field`) and one for a flag (its `sheet` and "
    "`from`): a list with two for one is never proposed"
)

_BRIEF = """You review how readable a KiCad schematic is, with the `kicad-skill` command line. A generator \
program draws the schematic; you change the drawing only through a change list the generator applies to its own \
output. You work in the current folder, which holds everything you need; shell commands other than `kicad-skill \
schematic judge-changes ...`, `kicad-skill schematic check ...` and `--help` are blocked. First read the readability \
rules in `{rules}`, in this folder. The drawing as it is now is in `{drawing}/` (read-only copies; the root sheet is \
`{root}`) and drawn in `{pdf}`, one page a sheet. A change list is a JSON file `{{"changes": [...]}}` whose entries \
apply in order: {kinds}. `sheet` is a sheet's file name; every number lies on the 1.27 mm grid, y pointing down. \
`from` is where the symbol's origin, the label, the block's centre or the flag stands when its entry comes: where the \
generator itself puts it, unless an earlier entry of the list moved it. `{approved}` holds the \
list approved so far, already applied in `{drawing}/`: a part, label or flag it moves sits at its `from` plus that \
entry's shift (a flag drawn on its line itself one flag wire further, at that wire's free end), and a text move shifts \
only the text, its `from` staying the symbol's origin; so change that entry rather than adding a second one for it. A \
list you judge is merged with `{approved}`: each of its entries replaces the approved entry for the same thing (a move \
or a turn of one unit, a label, a block, a part's text, a flag), \
and the approved entries it holds none for stay, ahead of its own (`data.restored` names them, `data.changes` is the \
list judged); so a list holds one entry per thing, and leaving an approved entry out keeps it. Judge a list with \
`kicad-skill schematic \
judge-changes --changes {proposals}/<file>.json --json`: it runs the generator with the list and keeps the list only \
when the drawing gets better (`data.kept`; `data.before` and `data.after` count, most important first, the entries \
refused or stale, ERC errors, lint errors, lint warnings and crossings); `data.refused` and `data.stale` name the \
entries that could not be applied and why, and the sheets of the list kept last are in `{proposals}/{best}/`. \
`kicad-skill schematic check <sheet> --json` runs KiCad's ERC on a sheet. Keep going while you find changes that make \
the drawing better; stop when you find none. Report every list you judged (the file you sent and whether it was \
kept) and why you made it.
Write the JSON files you send, and nothing else, in `{proposals}/`."""

#: A model name as the CLI and the MCP tool take it (the board review's rule).
_MODEL = r"^[A-Za-z0-9][A-Za-z0-9._\[\]-]*$"

#: A staged drawing file's mode while the agent runs (on Windows: the read-only attribute), and after it.
_READ_ONLY = stat.S_IREAD
_WRITABLE = stat.S_IREAD | stat.S_IWRITE

_SHEET_FILE: TypeAdapter[str] = TypeAdapter(SheetFile)


class GeneratorMissingError(RuntimeError):
    """The generator's program is neither a file at the path its command names nor a program on ``PATH``.

    Attributes:
        program: the program as the command names it.
    """

    def __init__(self, program: str, message: str) -> None:
        self.program = program
        super().__init__(message)


class NetlistDiffersError(InputError):
    """The approved drawing's sheets join other pins than the board's netlist: no list the agent makes could be
    proposed, since every one would be judged against that netlist.

    Attributes:
        netlist: the board's netlist the review was given (``--netlist``, or ``<root stem>.net`` beside the root).
        root: the root sheet reviewed.
    """

    def __init__(self, *, netlist: Path, root: Path) -> None:
        self.netlist = netlist
        self.root = root
        super().__init__(
            f"the approved drawing of {root} joins other pins than the netlist {netlist}: update the board's "
            "netlist from the schematic, or name the right one with --netlist"
        )


class GeneratorFileMissingError(InputError):
    """The root sheet has no :data:`GENERATOR_FILE` beside it, so the MCP tool has no program it may run.

    Attributes:
        path: where the file was looked for.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        super().__init__(
            f"no {path}: the MCP tool runs only the generator that file names; commit one beside the root sheet, "
            f"such as {_GENERATOR_FILE_FORMAT}"
        )


class GeneratorFile(BaseModel, frozen=True, extra="forbid"):
    """:data:`GENERATOR_FILE`: the project's own generator, as committed beside its root sheet.

    Attributes:
        argv: the program and its arguments, run as they are (no shell); a program named with a path is read
            against ``workdir``, a bare one looked up on ``PATH``.
        workdir: the folder the generator runs in, relative to the file's folder.
    """

    argv: tuple[GeneratorWord, ...] = Field(min_length=1, max_length=MAX_ARGS)
    workdir: GeneratorWord = "."


class ReviewSchematicToolInput(BaseModel, frozen=True, extra="forbid"):
    """A schematic review by Claude Code, as the MCP tool takes it: the generator comes from :data:`GENERATOR_FILE`.

    Attributes:
        netlist: the board's ``.net`` (or ``.kicad_pcb``) the judged sheets must join the pins of; ``None`` takes
            ``<root stem>.net`` beside the root.
        llm_model: the model the agent runs on.
        llm_max_usd: the most the run may spend, US dollars; ``None`` takes the configured cap (``[llm] max_usd``).
    """

    netlist: str | None = Field(default=None, max_length=4096)
    llm_model: str = Field(default=DEFAULT_LLM_MODEL, max_length=64, pattern=_MODEL)
    llm_max_usd: float | None = Field(default=None, gt=0, le=1000)


class ReviewSchematicInput(ReviewSchematicToolInput, frozen=True, extra="forbid"):
    """A schematic review by Claude Code, as the CLI takes it: the generator's command given.

    Attributes:
        generator: the generator's command, the program and its arguments, run as they are (no shell); a relative
            path is read against the folder the review starts in.
    """

    generator: tuple[GeneratorWord, ...] = Field(min_length=1, max_length=MAX_ARGS)


@dataclass(frozen=True)
class SchematicReviewRequest:
    """How the review runs.

    Attributes:
        generator: the generator's command, as given.
        netlist_file: the board's netlist; ``None`` takes ``<root stem>.net`` beside the root.
        settings: how the agent runs: model, cost cap, timeout and agent program.
    """

    generator: tuple[str, ...]
    netlist_file: str | None = None
    settings: AgentSettings = field(default_factory=AgentSettings)


@dataclass(frozen=True)
class NamedGenerator:
    """A generator as a caller names it: its command and the folder it runs in.

    Attributes:
        argv: the program and its arguments as given; :func:`generator_argv` makes the program absolute.
        workdir: the folder it runs in, absolute; a relative path in ``argv`` is read against it.
    """

    argv: tuple[str, ...]
    workdir: Path


@dataclass(frozen=True)
class ProjectReview:
    """A review of the project's own generator, as the MCP tool runs it.

    Attributes:
        root: the root sheet, absolute.
        request: the generator :data:`GENERATOR_FILE` names, the netlist (absolute) and how the agent runs.
        workdir: the folder the generator runs in, absolute.
    """

    root: Path
    request: SchematicReviewRequest
    workdir: Path


@dataclass(frozen=True)
class SchematicTools:
    """What the review needs of KiCad, and the one seam where a test hands it stand-ins.

    Attributes:
        checks: the judged drawing's netlist comparison and ERC (the review's own two judge runs).
        render: draws a design's sheets into a PDF (the staged drawing and the proposal's two PDFs).
        ready: refuses a missing kicad-cli before anything runs (the agent's judge calls need it too).
    """

    checks: DrawingChecks = KICAD_CHECKS
    render: SchematicRender = schematic_pdf
    ready: Callable[[], object] = find_kicad_cli


#: The review's tools unless a test hands it others: kicad-cli's.
KICAD_TOOLS = SchematicTools()


class SchematicReviewData(BaseModel, frozen=True):
    """What the review did.

    Attributes:
        root: the root sheet reviewed; it is never written.
        model: the model the agent ran on.
        judged: the agent's ``schematic judge-changes`` calls in its folder.
        kept: those its judge kept.
        entries: the entries of the list judged again here (the kept one with the lowest key holding one entry per
            :func:`~kicad_skill.adapters.kicad_files.sheet_changes.entry_key`); 0 when there is none.
        before: the approved drawing's key.
        after: the key of the list judged again here; ``None`` when there is none.
        proposal: the proposal folder; ``None`` when none was written.
        run: how the agent's run went: its calls, denials, cost, turns, and whether it was cut off.
        seconds: wall time.
        errored: how many of the ``judged`` calls ended in an error (their envelope carries one).
        first_error: the first of those errors, ``<type>: <message>``; ``None`` when none.
    """

    root: str
    model: str
    judged: int
    kept: int
    entries: int
    before: SchematicKey
    after: SchematicKey | None
    proposal: str | None
    run: AgentRunData
    seconds: float
    errored: int
    first_error: str | None = Field(max_length=TARGET_CHARS)


@dataclass(frozen=True)
class StagedReview:
    """The names the agent's brief gives what was staged in its folder.

    Attributes:
        root: the root sheet's file name in :data:`DRAWING_FOLDER`.
        drawing: the folder of the approved drawing's sheets.
        pdf: their pages.
        rules: the rules page.
        approved: the approved list, under ``proposals/``.
    """

    root: str
    drawing: str
    pdf: str
    rules: str
    approved: str


@dataclass(frozen=True)
class _Given:
    """The review's inputs as read up front: the generator's setup, the inputs hashed, the approved list's bytes."""

    setup: GeneratorSetup
    inputs: SchematicInputs
    approved: bytes


@dataclass(frozen=True)
class _Review:
    """One review before its proposal is written: the approved drawing, the agent's run and calls, the re-judge."""

    before: SchematicJudged
    run: AgentRunData
    calls: JudgeCalls[KeptList]
    after: SchematicJudged | None

    @property
    def better(self) -> bool:
        """Whether the list judged again here beat the approved drawing and its sheets join the board's pins."""
        return self.after is not None and self.after.netlist_same and self.after.key.key() < self.before.key.key()


def _agent_settings(args: ReviewSchematicToolInput, llm: LlmSettings) -> AgentSettings:
    """The agent's model and cap from ``args``; ``llm``'s cap applies unless ``args`` names one."""
    cap = llm.max_usd if args.llm_max_usd is None else args.llm_max_usd
    return AgentSettings(model=args.llm_model, max_usd=cap)


def schematic_review_request(args: ReviewSchematicInput, *, llm: LlmSettings) -> SchematicReviewRequest:
    """The request from the CLI's arguments; ``llm``'s cap applies unless ``args`` names one."""
    settings = _agent_settings(args, llm)
    return SchematicReviewRequest(generator=args.generator, netlist_file=args.netlist, settings=settings)


def read_generator_file(root: Path) -> GeneratorFile:
    """The :data:`GENERATOR_FILE` beside ``root``, read within :data:`MAX_GENERATOR_FILE_BYTES`.

    Raises:
        GeneratorFileMissingError: there is no such file.
        InputError: it is larger than the cap, not JSON, or not a :class:`GeneratorFile` (an empty or missing
            ``argv``, a word holding a control character, a field it does not know).
    """
    path = root.parent / GENERATOR_FILE
    if not path.is_file():
        raise GeneratorFileMissingError(path)
    source, data = capped_json(path, role="generator file", max_bytes=MAX_GENERATOR_FILE_BYTES)
    return validated(GeneratorFile, data, source=source)


def project_generator(sheet: Path) -> NamedGenerator:
    """The generator :data:`GENERATOR_FILE` beside the root ``sheet`` names, its workdir read against the file's
    folder: the only program the MCP tools run.

    Raises:
        GeneratorFileMissingError: the root has no generator file beside it.
        InputError: the file cannot be read (:func:`read_generator_file`), or its ``workdir`` is not a folder.
    """
    generator = read_generator_file(sheet)
    workdir = Path(sheet.parent, generator.workdir).resolve()
    if not workdir.is_dir():
        raise InputError(f"{sheet.parent / GENERATOR_FILE}: its workdir {workdir} is not a folder")
    return NamedGenerator(argv=generator.argv, workdir=workdir)


def project_review(
    root: str | Path, args: ReviewSchematicToolInput, *, llm: LlmSettings, cwd: Path | None = None
) -> ProjectReview:
    """The MCP tool's review of ``root``: the generator its :data:`GENERATOR_FILE` names, run in that file's workdir.

    ``root`` and ``args.netlist`` are read against ``cwd`` (default: the working folder); the generator file's
    ``workdir`` against the file's own folder. Nothing runs here.

    Raises:
        InputError: the root is missing or not a ``.kicad_sch``, the generator file cannot be read
            (:func:`read_generator_file`), or its ``workdir`` is not a folder.
        GeneratorFileMissingError: the root has no generator file beside it.
    """
    folder = (cwd if cwd is not None else Path.cwd()).resolve()
    sheet = existing_file(Path(folder, Path(root).expanduser()), suffixes=(".kicad_sch",), role="root sheet")
    generator = project_generator(sheet)
    netlist = None if args.netlist is None else str(Path(folder, Path(args.netlist).expanduser()))
    request = SchematicReviewRequest(
        generator=generator.argv, netlist_file=netlist, settings=_agent_settings(args, llm)
    )
    return ProjectReview(root=sheet, request=request, workdir=generator.workdir)


def review_brief(staged: StagedReview) -> str:
    """The agent's brief with its own names: the drawing, its root and pages, the rules page, the approved list."""
    return _BRIEF.format(
        rules=staged.rules,
        drawing=staged.drawing,
        root=staged.root,
        pdf=staged.pdf,
        kinds=ENTRY_KINDS,
        approved=staged.approved,
        proposals=PROPOSALS,
        best=BEST_FOLDER,
    )


def agent_rules() -> tuple[str, ...]:
    """The agent's permission rules: its judge, the schematic check, the schematic help, the runner's."""
    return fence(
        (
            f"Bash(kicad-skill {JUDGE_COMMAND} *)",
            "Bash(kicad-skill schematic check *)",
            "Bash(kicad-skill schematic --help)",
        )
    )


def generator_argv(argv: Sequence[str], workdir: Path, *, env: Mapping[str, str] = os.environ) -> tuple[str, ...]:
    """``argv`` with its program made absolute, as the judge will run it from any folder with any ``PATH``.

    A program named with a path (it holds a separator) is read against ``workdir``; a bare name is looked up now on
    ``env``'s ``PATH`` with kicad-skill's own scripts folder taken off
    (:func:`~kicad_skill.adapters.operations.schematic_judge.generator_path`): ``uv run`` and ``uvx`` put that
    folder first, where a bare ``python`` names kicad-skill's interpreter rather than the one the user's shell runs,
    and the agent's commands run with it first too. So the CLI and the MCP tool, each started with its own
    ``PATH``, find the same program for one name. The path is made absolute but its links are kept: a venv's
    ``python`` is a link, and the interpreter it points to runs without the venv.

    Raises:
        GeneratorMissingError: no file is at the path, or no such program is on that ``PATH`` (the message says so
            when the name is found only in kicad-skill's own scripts folder).
    """
    program = argv[0]
    separators = [os.sep, *([os.altsep] if os.altsep else [])]
    if any(separator in program for separator in separators):
        path = Path(os.path.abspath(Path(workdir, program)))  # noqa: PTH100 - absolute without resolving links
        if not path.is_file():
            raise GeneratorMissingError(program, f"the generator {path} is not a file")
        return (str(path), *argv[1:])
    search = generator_path(env)
    found = shutil.which(program, path=os.defpath if search.value is None else search.value)
    if found is None:
        raise GeneratorMissingError(program, _not_found(program, search.skipped))
    return (os.path.abspath(found), *argv[1:])  # noqa: PTH100 - absolute without resolving links


def _not_found(program: str, skipped: Sequence[str]) -> str:
    """Why the bare ``program`` was not found: not on ``PATH``, or only in the ``skipped`` entries."""
    own = next((entry for entry in skipped if shutil.which(program, path=entry) is not None), None)
    if own is None:
        return f"the generator {program} is not on PATH; name it with its path"
    return (
        f"the generator {program} is on PATH only in kicad-skill's own environment {own}, which a generator's name "
        f"is not looked up in (there {program} is kicad-skill's, not the one your shell runs); name it with its path"
    )


def _check_root_name(root: Path) -> None:
    """Refuse ``root`` unless a report can hold its file name, so a review is refused before anything runs.

    Raises:
        InputError: the name is not a sheet's bare file name a change list can name.
    """
    try:
        _SHEET_FILE.validate_python(root.name)
    except ValidationError:
        raise InputError(
            f"a proposal report cannot name the root sheet {root.name!r}: rename it to a name that does not start "
            "with '.' and holds no control character, in at most 255 characters"
        ) from None


def _given(root: str | Path, request: SchematicReviewRequest, *, workdir: Path) -> _Given:
    """The root, the netlist, the generator and the approved list, read and checked; every input hashed.

    Raises:
        InputError: the root or the netlist is missing or of the wrong kind, the root's name is one a report cannot
            hold, the generator's command is not one the judge can run, or the approved list is malformed.
        GeneratorMissingError: the generator's program is not there.
    """
    sheet = existing_file(Path(workdir, Path(root).expanduser()), suffixes=(".kicad_sch",), role="root sheet")
    _check_root_name(sheet)
    named = request.netlist_file
    netlist = sheet.with_suffix(".net") if named is None else Path(workdir, Path(named).expanduser())
    if named is None and not netlist.is_file():
        raise InputError(f"no netlist {netlist} beside the root sheet: name the board's netlist with --netlist")
    netlist = existing_file(netlist, suffixes=(".net", ".kicad_pcb"), role="netlist")
    argv = generator_argv(request.generator, workdir)
    approved = sheet.parent / SHEET_CHANGES
    try:
        setup = GeneratorSetup(
            argv=argv,
            workdir=str(workdir),
            root=str(sheet),
            netlist=str(netlist),
            changes=str(approved) if approved.is_file() else None,
        )
    except ValidationError as error:
        reasons = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors())
        raise InputError(f"the generator's command cannot be run: {reasons}") from None
    return _Given(setup=setup, inputs=schematic_inputs(setup), approved=approved_list(setup))


@contextmanager
def _scratch() -> Generator[Path, None, None]:
    """A new folder for the review's own judge runs, removed when the block ends as far as it can be.

    What cannot be removed stays behind, unreported, as the shared runner's folders do: a Windows process the
    generator started can still hold a file, and raising here would discard a run that has already cost money.
    """
    folder = Path(tempfile.mkdtemp(prefix="kicad_skill_review_"))
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _local_now() -> datetime:
    return datetime.now().astimezone()


def review_schematic(
    root: str | Path,
    request: SchematicReviewRequest,
    *,
    tools: SchematicTools = KICAD_TOOLS,
    workdir: Path | None = None,
    now: Callable[[], datetime] = _local_now,
) -> Outcome:
    """Let the agent review the schematic ``root`` and write a proposal beside it when its list makes it better.

    Args:
        root: the root sheet the generator writes; it is read, never written.
        request: the generator, the netlist and how the agent runs.
        tools: KiCad's checks, the PDF drawer and the kicad-cli check (:data:`KICAD_TOOLS`).
        workdir: the folder the generator runs in, against which relative paths are read; default: the working
            folder.
        now: the clock the proposal folder and the report are stamped with.

    Returns:
        ``yes`` with the proposal folder in ``data.proposal`` when a proposal was written, else ``no``.

    Raises:
        InputError: the root or the netlist is missing or of the wrong kind, the root's file name is one a report
            cannot hold, the approved list is malformed, or the proposal folder exists already.
        GeneratorMissingError: the generator's program is not there.
        ToolMissingError: ``claude``, or ``kicad-skill`` beside this interpreter or in its scripts folder, is
            missing.
        KicadCliError: kicad-cli is missing, or failed checking or drawing a judged drawing.
        GeneratorError: the generator could not produce the approved drawing or the re-judged one, or the real
            sheets changed while it ran: it wrote them (its kicad_skill ignores ``KICAD_SKILL_DESIGN_OUT``) or
            another process did (:class:`~kicad_skill.adapters.operations.schematic_judge.RealFolderWrittenError`).
        AgentRunError: the agent did not end normally and journaled no judge call, or every judge call it journaled
            ended in an error.
    """
    started = time.monotonic()
    folder_in = (workdir if workdir is not None else Path.cwd()).resolve()
    given = _given(root, request, workdir=folder_in)
    agent_ready(request.settings)
    tools.ready()
    created = now()
    sheet = Path(given.setup.root)
    folder = proposal_folder(sheet, created)
    try:
        with _scratch() as work:
            review = _review(given, request, tools=tools, work=work)
            if not review.better or review.after is None:
                shutil.rmtree(folder)
                return Outcome(command=COMMAND, answer=Answer.NO, data=_data(sheet, request, review, started=started))
            kept = review.after.changes
            report = SchematicReport(
                root=sheet.name,
                setup=given.setup,
                inputs=given.inputs.files,
                netlist=given.inputs.netlist,
                approved=given.inputs.approved,
                before=review.before.key,
                after=review.after.key,
                judged=judged_files(review.after.run),
                changes_sha256=entries_digest(kept),
                run=review.run,
                model=request.settings.model,
                created=created,
            )
            drawing = ReviewedDrawing(before=review.before.run.root, after=review.after.run)
            write_schematic_proposal(folder, report=report, changes=kept, drawing=drawing, render=tools.render)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    data = _data(sheet, request, review, proposal=folder, started=started)
    return Outcome(command=COMMAND, answer=Answer.YES, data=data)


def _review(given: _Given, request: SchematicReviewRequest, *, tools: SchematicTools, work: Path) -> _Review:
    """Judge the approved drawing, run the agent on it, and judge again the best kept list with one entry per key.

    Raises:
        GeneratorError: the generator could not produce the approved drawing or the re-judged one.
        AgentRunError: the agent did not end normally and journaled no judge call, or every one ended in an error.
    """
    before = judge_listed(given.setup, given.approved, work=work, name="approved", checks=tools.checks)
    if not before.netlist_same:
        raise NetlistDiffersError(netlist=Path(given.setup.netlist), root=Path(given.setup.root))
    run, calls = _run_agent(given, before, request, tools=tools)
    require_judged(run, calls, command=JUDGE_COMMAND)
    if not calls.kept:
        return _Review(before=before, run=run, calls=calls, after=None)
    listed = encode_entries(calls.kept[-1].changes)
    after = judge_listed(given.setup, listed, work=work, name="rejudged", checks=tools.checks)
    return _Review(before=before, run=run, calls=calls, after=after)


def _one_entry_per_key(entries: Sequence[AnyEntry]) -> bool:
    """Whether no two of ``entries`` move the same thing (one entry per key, D-M3-11)."""
    return len({entry_key(entry) for entry in entries}) == len(entries)


def stage_review(
    workspace: Workspace, setup: GeneratorSetup, before: SchematicJudged, *, approved: bytes, render: SchematicRender
) -> StagedReview:
    """Stage in the agent's folder what it and its judge read, and return the names its brief gives them.

    The setup and the key to beat beside ``proposals/`` (the judge reads them there), the approved list under
    ``proposals/`` as the agent's starting list, the approved drawing's files (``before``'s run: its sheets, the
    root's project and its receipt) read-only in :data:`DRAWING_FOLDER`, their pages as :data:`DRAWING_PDF`, and
    the rules page. Each file is copied as a stream.

    Args:
        workspace: the agent's folder and journal.
        setup: how the judge runs the generator.
        before: the approved drawing as the judge produced it.
        approved: the approved list's bytes, as the approved drawing was judged with them.
        render: draws the drawing's pages.

    Raises:
        KicadCliError: the pages could not be drawn.
        OSError: a file could not be written.
    """
    folder = workspace.folder
    (folder / SETUP).write_text(setup.model_dump_json(indent=2), encoding="utf-8")
    write_best(folder, JudgeBest(key=before.key))
    (folder / PROPOSALS / APPROVED_NAME).write_bytes(approved)
    drawing = folder / DRAWING_FOLDER
    drawing.mkdir()
    source = before.run.root.parent
    for stored in judged_files(before.run):
        copy = drawing / stored.name
        shutil.copyfile(source / stored.name, copy)
        copy.chmod(_READ_ONLY)
    render(before.run.root, folder / DRAWING_PDF)
    (folder / SCHEMATIC_RULES_PAGE).write_text(schematic_rules(), encoding="utf-8")
    return StagedReview(
        root=before.run.root.name,
        drawing=DRAWING_FOLDER,
        pdf=DRAWING_PDF,
        rules=SCHEMATIC_RULES_PAGE,
        approved=f"{PROPOSALS}/{APPROVED_NAME}",
    )


def _writable(folder: Path) -> None:
    """Make the staged drawing's files writable again, so its folder can be removed (Windows refuses a read-only
    file's removal)."""
    if not folder.is_dir():
        return
    for path in folder.iterdir():
        path.chmod(_WRITABLE)


def _run_agent(
    given: _Given, before: SchematicJudged, request: SchematicReviewRequest, *, tools: SchematicTools
) -> tuple[AgentRunData, JudgeCalls[KeptList]]:
    """Stage the workspace, run the agent in it, and read its judge calls back from the journal."""
    with agent_workspace() as workspace:
        try:
            staged = stage_review(workspace, given.setup, before, approved=given.approved, render=tools.render)
            run = review_with_llm(
                workspace,
                prompt=review_brief(staged),
                allowed=agent_rules(),
                settings=request.settings,
                commands=(),
            )
        finally:
            _writable(workspace.folder / DRAWING_FOLDER)
        return run.data, read_review_calls(workspace.journal, workspace.folder.resolve())


def read_review_calls(journal: Path, workspace: Path) -> JudgeCalls[KeptList]:
    """The agent's judge calls in ``workspace`` (resolved), read from ``journal`` as a stream.

    Of the kept lists only the one with the lowest key that holds one entry per key is held (the one judged again;
    the later of equal keys), so a kept list moving one thing twice never displaces it; every call is counted. The
    journal is read a line at a time and nothing else of a call is held, so the calls a run makes do not decide the
    memory the review takes.
    """
    envelopes = iter_journal(journal, commands=(JUDGE_COMMAND,))
    return judge_calls(envelopes, workspace, accepts=_one_entry_per_key)


def _data(
    sheet: Path, request: SchematicReviewRequest, review: _Review, *, proposal: Path | None = None, started: float
) -> SchematicReviewData:
    """The review's data; ``proposal`` is the folder written, ``None`` when none was."""
    after = review.after
    return SchematicReviewData(
        root=str(sheet),
        model=request.settings.model,
        judged=review.calls.judged,
        kept=review.calls.kept_count,
        entries=0 if after is None else len(after.changes),
        before=review.before.key,
        after=None if after is None else after.key,
        proposal=None if proposal is None else str(proposal),
        run=review.run,
        seconds=seconds_since(started),
        errored=review.calls.errored,
        first_error=review.calls.first_error,
    )
