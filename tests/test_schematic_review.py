"""``schematic review`` with a stand-in agent and the stand-in generator, without KiCad.

The generator is test_schematic_judge's ``stand_in_generator.py``, run as a real subprocess: it draws its chain and
writes it with kicad_skill, so the approved list and the re-judged one travel through the judge as they do for a
user's generator. The KiCad parts come in through the review's ``tools`` seam: the judge's checks as
test_schematic_judge's stand-in, the PDF drawer as one that records what it drew, and no kicad-cli check. The agent
is a Python script started through this interpreter; it does what the real agent's judge calls leave behind by
appending ``schematic judge-changes`` envelopes to the journal itself (what a fenced agent cannot do), so the review
reads its kept lists exactly as it reads real ones. ``test_schematic_review_kicad.py`` runs the real judge calls and
kicad-cli. Nothing of kicad_skill is patched.

The real design: a root sheet in ``real/`` (its content is never read: the generator writes its sheets into the
judge's folder), the board's netlist beside it, and the approved list moving R2 twelve grid steps right, so the
drawing as approved has three lint errors and a warning (:data:`CROWDED`); R2 two steps right is clean.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import tracemalloc
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from click.testing import CliRunner
from pydantic import ValidationError
from review_agent import RESULT
from test_schematic_judge import CLEAN, CROWDED, STAND_IN, TOP, Checks, attempt, change_list, move

from kicad_skill.adapters.claude_code.rules import SCHEMATIC_RULES_PAGE, schematic_rules
from kicad_skill.adapters.cli.root import cli
from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.kicad_cli.runner import KicadCliError, ToolMissingError, find_kicad_cli
from kicad_skill.adapters.kicad_files.drag_receipt import RECEIPT
from kicad_skill.adapters.kicad_files.sheet_changes import (
    SHEET_CHANGES,
    LabelEntry,
    LabelKey,
    MoveEntry,
    SheetChangesFile,
    SymbolKey,
    entry_key,
)
from kicad_skill.adapters.operations.llm_config import LlmSettings
from kicad_skill.adapters.operations.llm_runner import (
    AGENT_TIMEOUT,
    PROPOSALS,
    RUNNER_RULES,
    AgentRunError,
    AgentSettings,
    agent_workspace,
)
from kicad_skill.adapters.operations.proposal_files import PROPOSAL_CHANGES, PROPOSAL_REPORT
from kicad_skill.adapters.operations.results import Answer
from kicad_skill.adapters.operations.schematic_judge import (
    BEST,
    COMMAND,
    GENERATOR_WORD_CHARS,
    SETUP,
    GeneratorSetup,
    JudgeBest,
    RealFolderWrittenError,
    SchematicJudgeData,
    judge_listed,
)
from kicad_skill.adapters.operations.schematic_proposal import (
    JUDGED_FOLDER,
    PDF_AFTER,
    PDF_BEFORE,
    changed_schematic_inputs,
    encode_entries,
    read_schematic_proposal,
)
from kicad_skill.adapters.operations.schematic_review import (
    APPROVED_NAME,
    DRAWING_FOLDER,
    DRAWING_PDF,
    ENTRY_KINDS,
    GENERATOR_FILE,
    MAX_GENERATOR_FILE_BYTES,
    GeneratorFile,
    GeneratorFileMissingError,
    GeneratorMissingError,
    NetlistDiffersError,
    ReviewSchematicInput,
    ReviewSchematicToolInput,
    SchematicReviewData,
    SchematicReviewRequest,
    SchematicTools,
    StagedReview,
    agent_rules,
    generator_argv,
    project_review,
    read_generator_file,
    read_review_calls,
    review_brief,
    review_schematic,
    schematic_review_request,
    stage_review,
)
from kicad_skill.composition import build_testing
from kicad_skill.domain.schematic.lint import FIELD_DISTANCE, POWER_CLEARANCE
from kicad_skill.domain.schematic.reroute import TURN_LENGTH_FACTOR

if TYPE_CHECKING:
    from kicad_skill.adapters.operations.results import Outcome

pytestmark = pytest.mark.os_agnostic

NOW = datetime(2026, 12, 8, 11, 22, 33, tzinfo=timezone(timedelta(hours=1)))
FOLDER = "top.review-20261208-112233"
NETLIST = "top.net"
#: rich-click's box borders, which break wrapped help lines.
BOX = "[" + chr(0x2500) + "-" + chr(0x257F) + "]"


@dataclass
class Drawer:
    """A stand-in for ``schematic_pdf``: records the root of each drawing it is asked to draw and where to."""

    drawn: list[tuple[Path, Path]] = field(default_factory=list[tuple[Path, Path]])

    def __call__(self, root: Path, out: Path, /) -> Path:
        self.drawn.append((root, out))
        out.write_bytes(b"%PDF stand-in")
        return out


@dataclass(frozen=True)
class Design:
    """A design as a user has it: its folder (where the generator runs), the root sheet, the board's netlist."""

    folder: Path
    root: Path
    netlist: Path


def design(tmp_path: Path, *, approved: tuple[dict[str, Any], ...] | None = (move(12),)) -> Design:
    """The real design under ``tmp_path``, with ``approved`` as its approved list beside the root (``None``: none)."""
    real = tmp_path / "real"
    real.mkdir(parents=True)
    root = real / TOP
    root.write_text("(kicad_sch)\n", encoding="utf-8")
    netlist = real / NETLIST
    netlist.write_text("(export)\n", encoding="utf-8")
    if approved is not None:
        change_list(real / SHEET_CHANGES, *approved)
    return Design(tmp_path, root, netlist)


def hashes(folder: Path) -> dict[str, str]:
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.iterdir()) if p.is_file()}


#: The agent's own helpers: judge a list for real, append an envelope to the journal, note what it saw.
PRELUDE = [
    "import json, os, pathlib, shutil, subprocess, sys, time",
    "def judge(entries, name):",
    "    pathlib.Path('proposals', name).write_text(json.dumps({'changes': entries}))",
    "    args = ['kicad-skill', 'schematic', 'judge-changes', '--changes', f'proposals/{name}', '--json']",
    "    subprocess.run(args, check=False, capture_output=True)",
    "def journal(envelope):",
    "    data = envelope['data']",
    "    if isinstance(data, dict) and not data['workspace']:",
    "        data['workspace'] = str(pathlib.Path.cwd().resolve())",
    "    with open(os.environ['KICAD_SKILL_JOURNAL'], 'a', encoding='utf-8') as stream:",
    "        stream.write(json.dumps(envelope) + '\\n')",
]


def stand_in(tmp_path: Path, lines: list[str]) -> tuple[str, ...]:
    """An agent that marks that it started, runs ``lines`` in its folder, and ends with a result event."""
    marker = f"pathlib.Path({str(tmp_path / 'started')!r}).write_text('yes')"
    body = [*PRELUDE, marker, *lines, f"print(json.dumps({RESULT!r}))"]
    script = tmp_path / "agent.py"
    script.write_text("\n".join(body) + "\n", encoding="utf-8")
    return (sys.executable, str(script))


def kept(*entries: dict[str, Any], is_kept: bool = True, workspace: str = "") -> str:
    """The agent's line appending a ``schematic judge-changes`` envelope that judged ``entries`` in its folder (or
    in ``workspace``) and kept them (or not)."""
    data = SchematicJudgeData(
        workspace=workspace,
        changes=SheetChangesFile.model_validate({"changes": list(entries)}).changes,
        before=CROWDED,
        after=CLEAN,
        kept=is_kept,
        applied=len(entries),
        stale=(),
        refused=(),
        netlist_same=True,
        best=None,
        seconds=0.1,
    )
    answer = "yes" if is_kept else "no"
    envelope: dict[str, object] = {
        "ok": True,
        "command": COMMAND,
        "answer": answer,
        "data": data.model_dump(mode="json"),
    }
    return f"journal({envelope!r})"


def errored(message: str) -> str:
    """The agent's line appending the envelope of a ``schematic judge-changes`` call that could not run."""
    error = {"type": "GeneratorFailedError", "message": message}
    envelope: dict[str, object] = {"ok": False, "command": COMMAND, "answer": None, "data": None, "error": error}
    return f"journal({envelope!r})"


def tools(checks: Checks | None = None, drawer: Drawer | None = None) -> SchematicTools:
    """The review's tools without KiCad: the checks' stand-in, the drawer's, no kicad-cli check."""
    return SchematicTools(checks=checks or Checks(), render=drawer or Drawer(), ready=lambda: None)


def run_review(
    found: Design,
    lines: list[str] | None = None,
    *,
    agent: tuple[str, ...] | None = None,
    generator: tuple[str, ...] | None = None,
    netlist: str | None = None,
    timeout: float = 600.0,
    review_tools: SchematicTools | None = None,
) -> Outcome:
    """``found`` reviewed by a stand-in running ``lines`` (or by ``agent``), with the stand-in generator."""
    command = generator or (sys.executable, str(STAND_IN), str(found.root))
    settings = AgentSettings(agent=agent or stand_in(found.folder, lines or []), timeout=timeout)
    request = SchematicReviewRequest(generator=command, netlist_file=netlist, settings=settings)
    return review_schematic(found.root, request, tools=review_tools or tools(), workdir=found.folder, now=lambda: NOW)


def review_data(outcome: Outcome) -> SchematicReviewData:
    assert isinstance(outcome.data, SchematicReviewData), outcome.data
    return outcome.data


# -- the fence, the brief, the request ----------------------------------------------------------------------------


def test_the_agent_may_run_its_judge_the_schematic_check_and_the_schematic_help_and_nothing_else() -> None:
    assert agent_rules() == (
        "Bash(kicad-skill schematic judge-changes *)",
        "Bash(kicad-skill schematic check *)",
        "Bash(kicad-skill schematic --help)",
        *RUNNER_RULES,
    )


STAGED = StagedReview(
    root=TOP, drawing=DRAWING_FOLDER, pdf=DRAWING_PDF, rules=SCHEMATIC_RULES_PAGE, approved="proposals/changes.json"
)


def test_the_brief_names_the_judge_the_check_the_rules_page_the_drawing_and_the_approved_list() -> None:
    brief = review_brief(STAGED)
    assert "kicad-skill schematic judge-changes --changes proposals/<file>.json --json" in brief
    assert "kicad-skill schematic check <sheet> --json" in brief
    assert f"`{SCHEMATIC_RULES_PAGE}`" in brief
    assert f"`{DRAWING_FOLDER}/` (read-only copies; the root sheet is `{TOP}`) and drawn in `{DRAWING_PDF}`" in brief
    assert "A list you judge is merged with `proposals/changes.json`" in brief
    assert "leaving an approved entry out keeps it" in brief
    assert "`proposals/best/`" in brief
    assert brief.endswith("Write the JSON files you send, and nothing else, in `proposals/`.")


def test_the_entry_kinds_are_told_in_one_place_that_the_brief_holds_whole() -> None:
    brief = review_brief(STAGED)
    assert brief.count(ENTRY_KINDS) == 1
    assert brief.count('"kind":') == ENTRY_KINDS.count('"kind":') == 6, "no kind is named outside ENTRY_KINDS"
    assert '{"changes": [...]}' in brief, "the template's braces are written as braces"


def test_the_brief_tells_the_turn_s_length_rule_as_the_user_chose_it() -> None:
    long_turn = (
        f"its new wires are {TURN_LENGTH_FACTOR:g} times as long as the deleted ones or longer and the lint (errors, "
        "then warnings, then crossings) does not get lower"
    )
    assert long_turn in ENTRY_KINDS


def test_the_brief_tells_when_a_text_move_is_refused_with_the_lint_s_own_distance() -> None:
    assert '"field": "value"' in ENTRY_KINDS
    assert f"stands more than {FIELD_DISTANCE:g} mm from its own body or nearer another part's body" in ENTRY_KINDS


def test_the_brief_tells_that_a_flag_slides_along_its_line_and_keeps_the_lint_s_clearance() -> None:
    assert '"kind": "flag"' in ENTRY_KINDS
    assert "the point where its own wire leaves its line slides by `dx` and `dy` along that line" in ENTRY_KINDS
    assert f"stands closer than {POWER_CLEARANCE:g} mm to a part's body" in ENTRY_KINDS


def test_the_brief_keys_text_and_flag_entries_and_says_a_text_move_leaves_its_symbol_where_it_is() -> None:
    brief = review_brief(STAGED)
    assert "the same thing (a move or a turn of one unit, a label, a block, a part's text, a flag)" in brief
    assert "a text move shifts only the text, its `from` staying the symbol's origin" in brief
    assert "a part, label or flag it moves sits at its `from` plus that entry's shift" in brief


def test_the_brief_tells_every_refusal_of_a_text_move() -> None:
    assert "over other text, a body (its own part's too), a power symbol, a label or a wire" in ENTRY_KINDS
    assert "or lies over a pin's line" in ENTRY_KINDS


def test_the_brief_tells_that_a_block_turn_is_refused_as_a_symbol_turn_is() -> None:
    assert "routed again for a turn, which is refused as a symbol turn is, and when more than " in ENTRY_KINDS


def test_without_a_cap_of_its_own_the_review_takes_the_configured_one_and_its_own_cap_wins() -> None:
    configured = LlmSettings(max_usd=3.0)
    args = ReviewSchematicInput(generator=("python", "gen.py"), netlist="b.net", llm_model="sonnet")
    request = schematic_review_request(args, llm=configured)
    assert (request.generator, request.netlist_file) == (("python", "gen.py"), "b.net")
    assert (request.settings.model, request.settings.max_usd) == ("sonnet", 3.0)
    own = ReviewSchematicInput(generator=("python",), llm_max_usd=0.5)
    assert schematic_review_request(own, llm=configured).settings.max_usd == 0.5


@pytest.mark.parametrize("generator", [(), ("",), ("x",) * 65], ids=["none", "empty", "too-many"])
def test_a_generator_command_the_judge_cannot_run_is_refused_as_input(generator: tuple[str, ...]) -> None:
    with pytest.raises(ValueError, match="generator"):
        ReviewSchematicInput(generator=generator)


# -- the generator's program ----------------------------------------------------------------------------------------


def test_a_generator_named_by_a_path_is_read_against_the_review_s_folder(tmp_path: Path) -> None:
    script = tmp_path / "tools" / "gen.py"
    script.parent.mkdir()
    script.write_text("", encoding="utf-8")
    relative = str(Path("tools") / "gen.py")
    assert generator_argv((relative, "smd"), tmp_path) == (str(script), "smd")
    assert generator_argv((str(script),), tmp_path / "elsewhere") == (str(script),)


@pytest.mark.os_posix  # an executable script found on PATH by name, and a symbolic link
def test_a_bare_program_is_looked_up_on_path_now_and_a_link_is_kept_as_named(tmp_path: Path) -> None:
    folder = tmp_path / "bin"
    folder.mkdir()
    real = folder / "real-gen"
    real.write_text("#!/bin/sh\n", encoding="utf-8")
    real.chmod(0o755)
    (folder / "gen").symlink_to(real)
    env = {"PATH": str(folder)}
    assert generator_argv(("gen", "smd"), tmp_path / "work", env=env) == (str(folder / "gen"), "smd")
    assert generator_argv((str(Path("bin") / "gen"),), tmp_path, env=env) == (str(folder / "gen"),)


#: kicad-skill's own scripts folder as this test runs: the venv the suite runs in.
OWN_SCRIPTS = Path(sys.prefix, "Scripts" if sys.platform == "win32" else "bin")
#: The suite runs from a venv (bmk's), so kicad-skill has an environment of its own to skip.
IN_VENV = sys.prefix != sys.base_prefix


def stand_in_program(folder: Path, name: str = "python") -> Path:
    """An empty program ``name`` in ``folder`` that ``shutil.which`` finds on every platform."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (f"{name}.exe" if sys.platform == "win32" else name)
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(0o755)
    return path


@pytest.mark.skipif(not IN_VENV, reason="the suite runs outside a venv: kicad-skill has no environment to skip")
def test_a_bare_name_is_looked_up_past_kicad_skill_s_own_environment(tmp_path: Path) -> None:
    later = stand_in_program(tmp_path / "later")
    assert shutil.which("python", path=str(OWN_SCRIPTS)) is not None, "the own folder holds a python to skip"
    env = {"PATH": os.pathsep.join((str(OWN_SCRIPTS), str(later.parent)))}
    program, *rest = generator_argv(("python", "gen.py"), tmp_path, env=env)
    assert (Path(program), rest) == (later, ["gen.py"])


@pytest.mark.skipif(not IN_VENV, reason="the suite runs outside a venv: kicad-skill has no environment to skip")
def test_a_name_found_only_in_kicad_skill_s_own_environment_is_refused_saying_it_was_skipped(tmp_path: Path) -> None:
    env = {"PATH": os.pathsep.join((str(OWN_SCRIPTS), str(tmp_path / "nothing")))}
    error = attempt(lambda: generator_argv(("python",), tmp_path, env=env))
    assert isinstance(error, GeneratorMissingError), error
    assert error.program == "python"
    assert f"only in kicad-skill's own environment {OWN_SCRIPTS}" in str(error)
    assert "name it with its path" in str(error)


def test_a_missing_generator_is_refused_naming_it(tmp_path: Path) -> None:
    env = {"PATH": str(tmp_path / "nothing")}
    by_path = attempt(lambda: generator_argv((str(Path("tools") / "gone.py"),), tmp_path, env=env))
    assert isinstance(by_path, GeneratorMissingError), by_path
    assert (by_path.program, str(tmp_path / "tools" / "gone.py") in str(by_path)) == (
        str(Path("tools") / "gone.py"),
        True,
    )
    by_name = attempt(lambda: generator_argv(("no-such-generator",), tmp_path, env=env))
    assert isinstance(by_name, GeneratorMissingError), by_name
    assert by_name.program == "no-such-generator"
    assert "not on PATH" in str(by_name)


# -- the project's own generator, which the MCP tool runs ----------------------------------------------------------


def _generator_file(found: Design, content: str | bytes) -> Path:
    path = found.root.parent / GENERATOR_FILE
    path.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)
    return path


def test_a_root_without_its_generator_file_is_refused_naming_the_file_and_its_format(tmp_path: Path) -> None:
    found = design(tmp_path)
    error = attempt(lambda: project_review(found.root, ReviewSchematicToolInput(), llm=LlmSettings()))
    assert isinstance(error, GeneratorFileMissingError), error
    assert error.path == found.root.parent / GENERATOR_FILE
    assert str(error.path) in str(error)
    assert '{"argv": ["python", "attiny/schematic.py", "smd"], "workdir": "../.."}' in str(error)


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        ("python gen.py", "is not JSON"),
        ('{"argv": "python gen.py"}', "argv"),
        ('{"argv": []}', "argv"),
        ('{"argv": ["python", ""]}', "argv.1"),
        ('{"argv": ["python", 3]}', "argv.1"),
        ('{"argv": ["python"], "shell": true}', "shell"),
        ('{"argv": ["python"], "workdir": ""}', "workdir"),
        ('{"argv": ["python", "gen.py\\u0000"]}', "control character"),
        ('{"argv": ["python", "gen.py\\nrm"]}', "control character"),
        ('{"argv": ["python\\u001b[2J"]}', "control character"),
        ('{"argv": ["python"], "workdir": "a\\u0085b"}', "control character"),
        (json.dumps({"argv": ["python"] * 65}), "argv"),
    ],
    ids=[
        "not-json",
        "a-string",
        "empty",
        "an-empty-word",
        "a-number",
        "unknown-field",
        "empty-workdir",
        "nul",
        "line-break",
        "escape",
        "c1-in-workdir",
        "too-many-words",
    ],
)
def test_a_generator_file_that_is_not_one_command_of_printable_words_is_refused_naming_it(
    tmp_path: Path, content: str, reason: str
) -> None:
    found = design(tmp_path)
    path = _generator_file(found, content)
    error = attempt(lambda: read_generator_file(found.root))
    assert isinstance(error, InputError), error
    assert (str(path) in str(error), reason in str(error)) == (True, True), str(error)


def test_a_generator_file_over_its_cap_is_refused_unread(tmp_path: Path) -> None:
    found = design(tmp_path)
    command = json.dumps({"argv": ["python", "gen.py"]})
    at_cap = command + " " * (MAX_GENERATOR_FILE_BYTES - len(command))
    _generator_file(found, at_cap)
    assert read_generator_file(found.root).argv == ("python", "gen.py")
    path = _generator_file(found, at_cap + " ")
    error = attempt(lambda: read_generator_file(found.root))
    assert isinstance(error, InputError), error
    assert f"{path} is larger than {MAX_GENERATOR_FILE_BYTES} bytes" in str(error)


def test_the_generator_file_s_workdir_is_read_against_its_own_folder_and_must_be_a_folder(tmp_path: Path) -> None:
    """The root and the netlist are read against the caller's folder (here ``tmp_path``), the file's ``workdir``
    against the file's own folder (``tmp_path/real``)."""
    found = design(tmp_path)
    _generator_file(found, '{"argv": ["python", "gen.py"]}')
    args = ReviewSchematicToolInput(netlist=str(Path("real") / NETLIST), llm_model="sonnet")
    project = project_review(str(Path("real") / TOP), args, llm=LlmSettings(max_usd=3.0), cwd=tmp_path)
    assert (project.root, project.workdir) == (found.root.resolve(), found.root.parent.resolve())
    assert (project.request.generator, project.request.netlist_file) == (("python", "gen.py"), str(found.netlist))
    assert (project.request.settings.model, project.request.settings.max_usd) == ("sonnet", 3.0)
    _generator_file(found, '{"argv": ["python", "gen.py"], "workdir": ".."}')
    assert project_review(found.root, ReviewSchematicToolInput(), llm=LlmSettings()).workdir == tmp_path.resolve()
    _generator_file(found, '{"argv": ["python", "gen.py"], "workdir": "gone"}')
    gone = attempt(lambda: project_review(found.root, ReviewSchematicToolInput(), llm=LlmSettings()))
    assert isinstance(gone, InputError), gone
    assert f"its workdir {found.root.parent / 'gone'} is not a folder" in str(gone)


def test_the_project_review_runs_the_command_its_generator_file_names_in_its_workdir(tmp_path: Path) -> None:
    found = design(tmp_path)
    command = [sys.executable, str(STAND_IN), str(found.root)]
    _generator_file(found, json.dumps({"argv": command, "workdir": ".."}))
    project = project_review(found.root, ReviewSchematicToolInput(), llm=LlmSettings())
    agent = AgentSettings(agent=stand_in(found.folder, [kept(move(2))]), timeout=600.0)
    request = replace(project.request, settings=agent)
    outcome = review_schematic(project.root, request, tools=tools(), workdir=project.workdir, now=lambda: NOW)
    data = review_data(outcome)
    assert (outcome.answer, data.before, data.after) == (Answer.YES, CROWDED, CLEAN), "the stand-in drew both"
    setup = read_schematic_proposal(found.root.parent / FOLDER).report.setup
    assert (setup.argv, setup.workdir) == (tuple(command), str(tmp_path.resolve()))


# -- a review end to end --------------------------------------------------------------------------------------------


def test_a_kept_list_judged_better_again_is_proposed_beside_the_root_and_the_sheets_are_not_written(
    tmp_path: Path,
) -> None:
    found = design(tmp_path)
    given = hashes(found.root.parent)
    drawer = Drawer()
    checks = Checks()
    outcome = run_review(found, [kept(move(2))], review_tools=tools(checks, drawer))
    data = review_data(outcome)
    folder = found.root.parent / FOLDER
    assert (outcome.answer, data.proposal) == (Answer.YES, str(folder))
    assert (data.judged, data.kept, data.entries, data.before, data.after) == (1, 1, 1, CROWDED, CLEAN)
    assert (data.root, data.model, data.errored, data.first_error) == (str(found.root), "opus", 0, None)
    assert (data.run.cost_usd, data.run.turns) == (0.5, 2)
    assert hashes(found.root.parent) == given, "the sheets, the netlist and the approved list are never written"
    assert sorted(p.name for p in folder.iterdir()) == sorted(
        [PROPOSAL_CHANGES, PROPOSAL_REPORT, JUDGED_FOLDER, PDF_BEFORE, PDF_AFTER]
    )
    assert (folder / PROPOSAL_CHANGES).read_bytes() == encode_entries((MoveEntry.model_validate(move(2)),))
    assert "(at 78.74 50.8" in (folder / JUDGED_FOLDER / TOP).read_text(encoding="utf-8")
    proposal = read_schematic_proposal(folder)
    report = proposal.report
    assert (report.before, report.after, report.created, report.model, proposal.trimmed) == (
        CROWDED,
        CLEAN,
        NOW,
        "opus",
        False,
    )
    assert report.setup.argv == (sys.executable, str(STAND_IN), str(found.root))
    assert (report.setup.workdir, report.setup.root) == (str(tmp_path.resolve()), str(found.root))
    assert (report.setup.changes, report.netlist, report.approved) == (
        str(found.root.parent / SHEET_CHANGES),
        NETLIST,
        SHEET_CHANGES,
    )
    assert changed_schematic_inputs(proposal) == []
    assert [file.name for file in report.judged] == [TOP, "top.kicad_pro", RECEIPT]
    drawn = [(root.name, out.name) for root, out in drawer.drawn]
    assert drawn == [(TOP, DRAWING_PDF), (TOP, PDF_BEFORE), (TOP, PDF_AFTER)]
    roots = [root for root, _ in drawer.drawn]
    assert roots[1] == roots[0] != roots[2], "before.pdf is the drawing as approved, the one the agent saw"
    assert roots[2] == folder / JUDGED_FOLDER / TOP, "after.pdf is drawn from the stored judged sheets"
    assert len(checks.roots) == 4, "two runs judged here: the approved list's and the re-judge's"


def test_the_list_kept_last_is_the_one_judged_again(tmp_path: Path) -> None:
    worse_last = run_review(design(tmp_path / "a"), [kept(move(2)), kept(move(12))])
    data = review_data(worse_last)
    assert (worse_last.answer, data.kept, data.after, data.proposal) == (Answer.NO, 2, CROWDED, None)
    assert sorted(p.name for p in (tmp_path / "a" / "real").iterdir()) == sorted([NETLIST, SHEET_CHANGES, TOP])
    better_last = run_review(design(tmp_path / "b"), [kept(move(12)), kept(move(2))])
    assert (better_last.answer, review_data(better_last).after) == (Answer.YES, CLEAN)


def test_a_kept_list_moving_one_thing_twice_is_passed_over_for_the_last_one_that_does_not(tmp_path: Path) -> None:
    twice = kept(move(2), move(2))
    for name, first, after in [("a", move(12), CROWDED), ("b", move(2), CLEAN)]:
        data = review_data(run_review(design(tmp_path / name), [kept(first), twice]))
        assert (data.kept, data.entries, data.after) == (2, 1, after), name
    label = {"kind": "label", "sheet": TOP, "net": "MID", "from": [63.5, 50.8], "dx": 0, "dy": 2.54}
    keys = {entry_key(MoveEntry.model_validate(move(2))), entry_key(LabelEntry.model_validate(label))}
    assert keys == {SymbolKey("move", TOP, "R2", 1), LabelKey(TOP, "MID", (63.5, 50.8))}
    noisy = LabelEntry.model_validate({**label, "from": [63.5000000001, 50.8]})
    assert entry_key(noisy) == entry_key(LabelEntry.model_validate(label)), "a label's place is keyed on the grid"


def turn_r2(angle: int = 90) -> dict[str, Any]:
    """R2 turned by ``angle`` about its origin, as a change list holds it."""
    return {"kind": "turn", "sheet": TOP, "ref": "R2", "unit": 1, "from": move(0)["from"], "angle": angle}


def test_a_kept_list_turning_one_unit_twice_is_passed_over_and_a_move_and_a_turn_are_two_keys(tmp_path: Path) -> None:
    twice = kept(move(2), turn_r2(90), turn_r2(180))
    for name, first, after in [("a", move(12), CROWDED), ("b", move(2), CLEAN)]:
        data = review_data(run_review(design(tmp_path / name), [kept(first), twice]))
        assert (data.kept, data.entries, data.after) == (2, 1, after), name
    moved, turned = (
        entry_key(entry) for entry in SheetChangesFile.model_validate({"changes": [move(2), turn_r2()]}).changes
    )
    assert (moved, turned) == (SymbolKey("move", TOP, "R2", 1), SymbolKey("turn", TOP, "R2", 1))


def r2_block(*parts: str) -> dict[str, Any]:
    """The block of ``parts`` on the top sheet shifted one grid step down, as a change list holds it."""
    return {"kind": "block", "sheet": TOP, "parts": list(parts), "from": move(0)["from"], "dy": 1.27}


def test_a_kept_list_moving_one_block_twice_is_passed_over_whatever_the_order_of_its_parts(tmp_path: Path) -> None:
    twice = kept(move(2), r2_block("R1", "R2"), r2_block("R2", "R1"))
    for name, first, after in [("a", move(12), CROWDED), ("b", move(2), CLEAN)]:
        data = review_data(run_review(design(tmp_path / name), [kept(first), twice]))
        assert (data.kept, data.entries, data.after) == (2, 1, after), name


def test_a_kept_list_no_better_on_its_re_judge_than_the_drawing_as_approved_is_not_proposed(tmp_path: Path) -> None:
    found = design(tmp_path)
    outcome = run_review(found, [kept(move(12))])
    data = review_data(outcome)
    assert (outcome.answer, data.kept, data.entries, data.before, data.after) == (Answer.NO, 1, 1, CROWDED, CROWDED)
    assert not (found.root.parent / FOLDER).exists()


def test_a_kept_list_whose_sheets_join_other_pins_is_never_proposed_however_few_refused_entries_it_leaves(
    tmp_path: Path,
) -> None:
    """The approved list's two stale entries make its key refused=2; a list dropping them whose re-judged sheets join
    other pins than the board's scores refused=1, a lower key, and is still not proposed."""
    stale = ({**move(2), "ref": "R8"}, {**move(2), "ref": "R9"})
    found = design(tmp_path, approved=stale)
    checks = Checks(answers=[True, False])
    outcome = run_review(found, [kept(move(2))], review_tools=tools(checks))
    data = review_data(outcome)
    assert data.after is not None, data
    assert (data.before.refused, data.after.refused) == (2, 1), "the key alone would have proposed it"
    assert (outcome.answer, data.proposal) == (Answer.NO, None)
    assert not (found.root.parent / FOLDER).exists()


def test_with_no_kept_list_the_answer_is_no_and_only_the_drawing_as_approved_is_judged(tmp_path: Path) -> None:
    found = design(tmp_path)
    checks = Checks()
    outcome = run_review(found, [kept(move(2), is_kept=False)], review_tools=tools(checks))
    data = review_data(outcome)
    assert (outcome.answer, data.judged, data.kept, data.entries, data.after) == (Answer.NO, 1, 0, 0, None)
    assert data.before == CROWDED
    assert len(checks.roots) == 2, "only the approved list was judged here"
    assert not (found.root.parent / FOLDER).exists()


def test_a_list_kept_in_another_workspace_counts_for_nothing(tmp_path: Path) -> None:
    lines = [kept(move(2), workspace=str(tmp_path / "elsewhere")), kept(move(12), is_kept=False)]
    data = review_data(run_review(design(tmp_path), lines))
    assert (data.judged, data.kept, data.after) == (1, 0, None), "only the call in its own folder is counted"


def test_a_review_whose_every_judged_call_ended_in_an_error_is_an_error_naming_the_count_and_the_first(
    tmp_path: Path,
) -> None:
    found = design(tmp_path)
    error = attempt(lambda: run_review(found, [errored("the first failed"), errored("the second failed")]))
    assert isinstance(error, AgentRunError), error
    assert "all 2 of the agent's schematic judge-changes calls" in str(error)
    assert "GeneratorFailedError: the first failed" in str(error)
    assert not (found.root.parent / FOLDER).exists()


def test_a_review_with_one_good_call_answers_as_ever_and_reports_the_errored_ones(tmp_path: Path) -> None:
    outcome = attempt(lambda: run_review(design(tmp_path), [errored("it failed"), kept(move(2))]))
    assert not isinstance(outcome, Exception), outcome
    data = review_data(outcome)
    assert (outcome.answer, data.judged, data.kept, data.errored) == (Answer.YES, 2, 1, 1)
    assert data.first_error == "GeneratorFailedError: it failed"


def _failing(tmp_path: Path) -> tuple[str, ...]:
    """An agent that says why it cannot work on stderr, prints no result and exits 1."""
    script = tmp_path / "failing.py"
    script.write_text(
        "import sys\nsys.stderr.write('Invalid API key - run /login\\n')\nsys.exit(1)\n", encoding="utf-8"
    )
    return (sys.executable, str(script))


def test_an_agent_that_ended_in_an_error_without_judging_a_list_is_an_error_not_a_no(tmp_path: Path) -> None:
    found = design(tmp_path)
    error = attempt(lambda: run_review(found, agent=_failing(tmp_path)))
    assert isinstance(error, AgentRunError), error
    assert re.search(r"exit code 1.*Invalid API key - run /login", str(error)), error
    assert not (found.root.parent / FOLDER).exists()


def test_a_run_cut_off_at_its_timeout_proposes_what_its_journal_held_by_then(tmp_path: Path) -> None:
    found = design(tmp_path)
    outcome = run_review(found, [kept(move(2)), "time.sleep(600)"], timeout=5.0)
    data = review_data(outcome)
    assert (outcome.answer, data.run.timed_out, data.after) == (Answer.YES, True, CLEAN)
    assert read_schematic_proposal(found.root.parent / FOLDER).report.run.timed_out is True


def _seen(tmp_path: Path) -> list[str]:
    """The agent's lines copying what it finds in its folder to ``tmp_path/seen``, with its argv and its folder."""
    seen = tmp_path / "seen"
    return [
        f"seen = pathlib.Path({str(seen)!r})",
        "shutil.copytree('.', seen, ignore=shutil.ignore_patterns('agent.py'))",
        "(seen / 'argv.json').write_text(json.dumps(sys.argv[1:]))",
        "(seen / 'cwd.txt').write_text(str(pathlib.Path.cwd()))",
        f"(seen / 'writable.json').write_text(json.dumps([os.access(p, os.W_OK) for p in pathlib.Path("
        f"{DRAWING_FOLDER!r}).iterdir()]))",
    ]


def test_the_agent_finds_the_setup_the_key_to_beat_the_approved_list_the_drawing_and_the_rules_page(
    tmp_path: Path,
) -> None:
    found = design(tmp_path)
    run_review(found, _seen(tmp_path))
    seen = tmp_path / "seen"
    staged = [SETUP, BEST, PROPOSALS, DRAWING_FOLDER, DRAWING_PDF, SCHEMATIC_RULES_PAGE]
    assert sorted(p.name for p in seen.iterdir()) == sorted([*staged, "argv.json", "cwd.txt", "writable.json"])
    assert sorted(p.name for p in (seen / PROPOSALS).iterdir()) == [APPROVED_NAME]
    setup = GeneratorSetup.model_validate_json((seen / SETUP).read_text(encoding="utf-8"))
    assert setup == GeneratorSetup(
        argv=(sys.executable, str(STAND_IN), str(found.root)),
        workdir=str(tmp_path.resolve()),
        root=str(found.root),
        netlist=str(found.netlist),
        changes=str(found.root.parent / SHEET_CHANGES),
    )
    assert JudgeBest.model_validate_json((seen / BEST).read_text(encoding="utf-8")) == JudgeBest(key=CROWDED)
    approved = (seen / PROPOSALS / APPROVED_NAME).read_bytes()
    assert approved == encode_entries((MoveEntry.model_validate(move(12)),))
    assert sorted(p.name for p in (seen / DRAWING_FOLDER).iterdir()) == sorted([TOP, "top.kicad_pro", RECEIPT])
    assert "(at 91.44 50.8" in (seen / DRAWING_FOLDER / TOP).read_text(encoding="utf-8"), "the approved move applied"
    assert (seen / DRAWING_PDF).read_bytes() == b"%PDF stand-in"
    assert (seen / SCHEMATIC_RULES_PAGE).read_text(encoding="utf-8") == schematic_rules()
    argv = json.loads((seen / "argv.json").read_text(encoding="utf-8"))
    assert argv[argv.index("-p") + 1] == review_brief(STAGED)
    assert tuple(argv[argv.index("--allowedTools") + 1 :]) == agent_rules()
    assert not Path((seen / "cwd.txt").read_text(encoding="utf-8")).exists(), "the agent's folder is removed"


@pytest.mark.skipif(getattr(os, "geteuid", lambda: 1)() == 0, reason="root may write a read-only file")
def test_the_staged_drawing_is_read_only_while_the_agent_runs(tmp_path: Path) -> None:
    run_review(design(tmp_path), _seen(tmp_path))
    assert json.loads((tmp_path / "seen" / "writable.json").read_text(encoding="utf-8")) == [False] * 3


# -- refused before anything runs ----------------------------------------------------------------------------------


def _refused(found: Design, **given: Any) -> Exception:
    """The review's refusal, after checking it claimed nothing, started no agent and judged nothing."""
    before = sorted(p.name for p in found.root.parent.iterdir()) if found.root.parent.is_dir() else []
    checks = Checks()
    error = attempt(
        lambda: run_review(found, [kept(move(2))], review_tools=given.pop("review_tools", tools(checks)), **given)
    )
    assert isinstance(error, Exception), error
    after = sorted(p.name for p in found.root.parent.iterdir()) if found.root.parent.is_dir() else []
    assert after == before, "no proposal folder is claimed"
    assert not (found.folder / "started").exists(), "the agent never started"
    assert checks.roots == [], "nothing was judged"
    return error


def test_a_missing_root_or_one_a_report_cannot_name_is_refused_before_anything_else(tmp_path: Path) -> None:
    found = design(tmp_path)
    found.root.unlink()
    missing = _refused(found)
    assert isinstance(missing, InputError), missing
    assert "root sheet" in str(missing)
    hidden = found.root.with_name(".top.kicad_sch")
    hidden.write_text("(kicad_sch)\n", encoding="utf-8")
    named = _refused(Design(found.folder, hidden, found.netlist))
    assert isinstance(named, InputError), named
    assert "a proposal report cannot name the root sheet" in str(named)


def test_a_missing_netlist_is_refused_naming_the_option_that_gives_one(tmp_path: Path) -> None:
    found = design(tmp_path)
    found.netlist.unlink()
    beside = _refused(found)
    assert isinstance(beside, InputError), beside
    assert (str(found.netlist) in str(beside), "--netlist" in str(beside)) == (True, True)
    named = _refused(found, netlist="gone.net")
    assert isinstance(named, InputError), named
    assert "netlist" in str(named)


def test_a_missing_generator_program_is_refused_before_claude_is_looked_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = design(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path / "nothing"))
    request = SchematicReviewRequest(generator=(str(tmp_path / "gone.py"),), settings=AgentSettings(agent=None))
    checks = Checks()
    error = attempt(lambda: review_schematic(found.root, request, tools=tools(checks), workdir=tmp_path))
    assert isinstance(error, GeneratorMissingError), error
    assert (error.program, checks.roots) == (str(tmp_path / "gone.py"), [])
    assert not (found.root.parent / FOLDER).exists()


def test_without_claude_on_path_the_review_is_refused_before_the_generator_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = design(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path / "nothing"))
    settings = AgentSettings(agent=None)
    request = SchematicReviewRequest(generator=(sys.executable, str(STAND_IN), str(found.root)), settings=settings)
    checks = Checks()
    error = attempt(lambda: review_schematic(found.root, request, tools=tools(checks), workdir=tmp_path))
    assert isinstance(error, ToolMissingError), error
    assert (error.tool, checks.roots) == ("claude", [])
    assert not (found.root.parent / FOLDER).exists()


def test_without_kicad_cli_the_review_is_refused_before_the_generator_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = design(tmp_path)
    monkeypatch.setenv("KICAD_CLI", str(tmp_path / "no-kicad-cli"))
    checks = Checks()
    error = _refused(found, review_tools=SchematicTools(checks=checks, render=Drawer(), ready=find_kicad_cli))
    assert isinstance(error, KicadCliError), error
    assert "KICAD_CLI" in str(error)


def test_a_malformed_approved_list_is_refused_before_anything_runs(tmp_path: Path) -> None:
    found = design(tmp_path)
    (found.root.parent / SHEET_CHANGES).write_text('{"changes": [{"kind": "turn"}]}', encoding="utf-8")
    error = _refused(found)
    assert isinstance(error, InputError), error


def test_a_second_review_in_the_same_second_is_refused_before_anything_runs(tmp_path: Path) -> None:
    found = design(tmp_path)
    (found.root.parent / FOLDER).mkdir()
    error = _refused(found)
    assert isinstance(error, InputError), error
    assert "exists already" in str(error)


def test_an_approved_drawing_joining_other_pins_than_the_netlist_is_refused_before_the_agent_starts(
    tmp_path: Path,
) -> None:
    found = design(tmp_path)
    checks = Checks(answers=[False])
    error = attempt(lambda: run_review(found, [kept(move(2))], review_tools=tools(checks)))
    assert isinstance(error, NetlistDiffersError), error
    assert (error.netlist, error.root) == (found.netlist, found.root)
    assert (str(found.netlist) in str(error), str(found.root) in str(error), "--netlist" in str(error)) == (
        True,
        True,
        True,
    )
    assert not (tmp_path / "started").exists(), "the agent never started"
    assert len(checks.roots) == 2, "only the approved list was judged"
    assert sorted(p.name for p in found.root.parent.iterdir()) == sorted([NETLIST, SHEET_CHANGES, TOP])


def test_a_generator_that_writes_the_real_sheets_is_refused_before_the_agent_starts(tmp_path: Path) -> None:
    found = design(tmp_path)
    generator = (sys.executable, str(STAND_IN), str(found.root), "ignores-out")
    error = attempt(lambda: run_review(found, [kept(move(2))], generator=generator))
    assert isinstance(error, RealFolderWrittenError), error
    assert TOP in error.files
    assert not (tmp_path / "started").exists(), "the agent never started"
    assert not (found.root.parent / FOLDER).exists()


# -- the CLI ---------------------------------------------------------------------------------------------------------


def _cli(args: list[str]) -> tuple[int, dict[str, Any]]:
    result = CliRunner().invoke(cli, ["schematic", "review", "--json-bare", *args], obj=build_testing)
    return result.exit_code, json.loads(result.stdout)


def test_the_cli_takes_the_generator_after_the_root_with_its_own_options_after_a_double_dash(tmp_path: Path) -> None:
    code, reply = _cli([str(tmp_path / "gone.kicad_sch"), "--", sys.executable, "gen.py", "--variant", "smd"])
    assert (code, reply["type"], "root sheet" in reply["message"]) == (2, "InputError", True)
    found = design(tmp_path)
    code, reply = _cli([str(found.root), "--", str(tmp_path / "gone.py"), "--variant", "smd"])
    assert (code, reply["type"]) == (2, "GeneratorMissingError")


#: Generator words each entry point must refuse alike: a control character (NUL, a line break, an escape, C1), an
#: empty word and one past the longest a word may be.
_BAD_WORDS = ["gen.py\x00", "gen.py\nrm", "\x1b[2J", "a\x85b", "a\tb", "", "x" * (GENERATOR_WORD_CHARS + 1)]


@pytest.mark.parametrize("word", _BAD_WORDS, ids=["nul", "line-break", "escape", "c1", "tab", "empty", "too-long"])
def test_a_generator_word_the_generator_file_refuses_is_refused_by_the_cli_and_the_judge_s_setup(word: str) -> None:
    """A word that cannot go into schematic-generator.json cannot go into a review either: a proposal the CLI
    reviewed with it could never be applied over MCP."""
    with pytest.raises(ValidationError):
        GeneratorFile(argv=("python", word))
    with pytest.raises(ValidationError):
        ReviewSchematicInput(generator=("python", word))
    with pytest.raises(ValidationError):
        GeneratorSetup(argv=("python", word), workdir=".", root="top.kicad_sch", netlist="top.net")


def test_a_generator_word_of_the_longest_length_passes_every_entry_point() -> None:
    word = "x" * GENERATOR_WORD_CHARS
    assert GeneratorFile(argv=("python", word)).argv[1] == word
    assert ReviewSchematicInput(generator=("python", word)).generator[1] == word
    assert GeneratorSetup(argv=("python", word), workdir=".", root="top.kicad_sch", netlist="top.net").argv[1] == word


def test_the_cli_refuses_a_generator_word_holding_a_control_character_before_anything_runs(tmp_path: Path) -> None:
    found = design(tmp_path)
    code, reply = _cli([str(found.root), "--", sys.executable, "gen.py", "a\tb"])
    assert (code, reply["type"], "control character" in reply["message"]) == (2, "ValidationError", True)


def test_the_cli_refuses_a_review_without_a_generator() -> None:
    result = CliRunner().invoke(cli, ["schematic", "review", "top.kicad_sch"], obj=build_testing)
    assert result.exit_code == 2
    assert "GENERATOR" in result.output


def test_the_review_help_states_when_the_agent_stops_and_where_the_proposal_goes() -> None:
    result = CliRunner().invoke(cli, ["schematic", "review", "--help"], obj=build_testing, terminal_width=200)
    assert result.exit_code == 0, result.output
    text = " ".join(re.sub(BOX, " ", result.output).split())
    assert f"stops at its timeout ({AGENT_TIMEOUT:.0f} s) or at its cost cap and proposes what it reached" in text
    assert "<name>.review-<YYYYmmdd-HHMMSS> is written beside ROOT" in text
    assert "default: [llm] max_usd in the configuration" in text


# -- memory --------------------------------------------------------------------------------------------------------


def _journal_peak(tmp_path: Path, calls: int) -> int:
    """The traced peak of reading back ``calls`` kept judge calls of 256 entries each, every one a later best."""
    entries = [{**move(steps % 40 + 1), "ref": f"R{steps}"} for steps in range(256)]
    data = SchematicJudgeData.model_validate(
        {
            "workspace": str(tmp_path),
            "changes": entries,
            "before": CROWDED,
            "after": CLEAN,
            "kept": True,
            "applied": 256,
            "stale": [],
            "refused": [],
            "netlist_same": True,
            "best": None,
            "seconds": 0.1,
        }
    )
    line = json.dumps({"command": COMMAND, "answer": "yes", "data": data.model_dump(mode="json")})
    journal = tmp_path / f"journal-{calls}.jsonl"
    journal.write_text((line + "\n") * calls, encoding="utf-8")
    tracemalloc.start()
    try:
        found = read_review_calls(journal, tmp_path)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert (found.judged, found.kept_count, len(found.kept), len(found.kept[0].changes)) == (calls, calls, 1, 256)
    return peak


def test_reading_the_kept_lists_back_holds_one_list_however_many_judge_calls_ran(tmp_path: Path) -> None:
    """The journal is read as a stream and only the best list with one entry per key is held: 4 and 32 calls of
    256 entries peak alike, where holding every envelope grew by about 0.53 MB a call."""
    small, large = _journal_peak(tmp_path, 4), _journal_peak(tmp_path, 32)
    assert large - small < 256 << 10, (small, large)


def test_a_later_kept_list_moving_one_thing_twice_does_not_displace_the_one_held(tmp_path: Path) -> None:
    good = SchematicJudgeData.model_validate(
        {
            "workspace": str(tmp_path),
            "changes": [move(2)],
            "before": CROWDED,
            "after": CLEAN,
            "kept": True,
            "applied": 1,
            "stale": [],
            "refused": [],
            "netlist_same": True,
            "best": None,
            "seconds": 0.1,
        }
    )
    twice = good.model_copy(update={"changes": (*good.changes, *good.changes)})
    journal = tmp_path / "journal.jsonl"
    envelopes = [{"command": COMMAND, "answer": "yes", "data": d.model_dump(mode="json")} for d in (good, twice)]
    lines = [json.dumps(envelope) for envelope in envelopes]
    journal.write_text("\n".join(lines) + "\n", encoding="utf-8")
    found = read_review_calls(journal, tmp_path)
    assert (found.judged, found.kept_count, [held.changes for held in found.kept]) == (2, 2, [good.changes])


def test_of_two_kept_lists_journaled_worse_last_the_one_with_the_lower_key_is_held(tmp_path: Path) -> None:
    """Overlapping judge calls keep their lists under the lock but journal after it: the journal can hold the better
    list first and a worse one, kept against the key before the better one, last."""
    fields: dict[str, Any] = {
        "workspace": str(tmp_path),
        "before": CROWDED,
        "kept": True,
        "applied": 1,
        "stale": [],
        "refused": [],
        "netlist_same": True,
        "best": None,
        "seconds": 0.1,
    }
    better = SchematicJudgeData.model_validate({**fields, "changes": [move(2)], "after": CLEAN})
    worse_key = CLEAN.model_copy(update={"lint_warnings": 1})
    worse = SchematicJudgeData.model_validate({**fields, "changes": [move(4)], "after": worse_key})
    journal = tmp_path / "journal.jsonl"
    envelopes = [{"command": COMMAND, "answer": "yes", "data": d.model_dump(mode="json")} for d in (better, worse)]
    journal.write_text("".join(json.dumps(envelope) + "\n" for envelope in envelopes), encoding="utf-8")
    found = read_review_calls(journal, tmp_path)
    assert (found.kept_count, [held.changes for held in found.kept]) == (2, [better.changes])


def test_a_kept_list_moving_two_units_of_one_part_holds_one_entry_per_key_and_is_held(tmp_path: Path) -> None:
    """A part's key holds its unit: a list moving units 1 and 2 of R2 moves two things, so it is the one held."""
    fields: dict[str, Any] = {
        "workspace": str(tmp_path),
        "before": CROWDED,
        "after": CLEAN,
        "kept": True,
        "stale": [],
        "refused": [],
        "netlist_same": True,
        "best": None,
        "seconds": 0.1,
    }
    first = SchematicJudgeData.model_validate({**fields, "changes": [move(2)], "applied": 1})
    units = SchematicJudgeData.model_validate({**fields, "changes": [move(2), {**move(4), "unit": 2}], "applied": 2})
    journal = tmp_path / "journal.jsonl"
    envelopes = [{"command": COMMAND, "answer": "yes", "data": d.model_dump(mode="json")} for d in (first, units)]
    journal.write_text("".join(json.dumps(envelope) + "\n" for envelope in envelopes), encoding="utf-8")
    found = read_review_calls(journal, tmp_path)
    assert (found.kept_count, [held.changes for held in found.kept]) == (2, [units.changes])


def test_staging_the_drawing_copies_its_files_as_streams(tmp_path: Path) -> None:
    """The staged sheets are copied and hashed a piece at a time: a 32 MB sheet costs what a 1 MB one does (measured
    2.23 MB both times, the rules page and the models included)."""
    found = design(tmp_path)
    setup = GeneratorSetup(
        argv=(sys.executable, str(STAND_IN), str(found.root)),
        workdir=str(tmp_path),
        root=str(found.root),
        netlist=str(found.netlist),
    )
    work = tmp_path / "work"
    work.mkdir()
    before = judge_listed(setup, encode_entries(()), work=work, name="approved", checks=Checks())
    peaks: list[int] = []
    for size in (1 << 20, 32 << 20):
        with before.run.root.open("ab") as sheet:
            sheet.write(b" " * (size - before.run.root.stat().st_size))
        with agent_workspace() as workspace:
            tracemalloc.start()
            try:
                stage_review(workspace, setup, before, approved=encode_entries(()), render=Drawer())
                _, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
            for path in (workspace.folder / DRAWING_FOLDER).iterdir():
                path.chmod(0o600)
        peaks.append(peak)
    assert max(peaks) < 4 << 20, peaks


def test_the_brief_tells_that_every_entry_after_a_move_names_where_that_move_left_its_thing() -> None:
    """A text or flag entry after a move, turn or block entry that carried its part or flag is resolved against the
    drawing that entry left, as a turn is: written with the generator's point, it is stale."""
    brief = review_brief(STAGED)
    assert "`from` is where the generator itself puts the symbol's origin or the label, before any entry" not in brief
    assert "`from` is where the symbol's origin, the label, the block's centre or the flag stands when its entry " in (
        brief
    )
    turn = "so a turn or a text move listed after a move of its unit names in `from` where that move put the origin"
    assert turn in ENTRY_KINDS
    assert "a flag an earlier entry carried names in `from` where it stands after that entry" in ENTRY_KINDS
