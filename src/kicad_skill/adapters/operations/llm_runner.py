"""The one runner of kicad-skill's LLM steps: Claude Code, run headless and fenced, in a folder of staged copies.

A step stages the copies its agent works on into :func:`agent_workspace`'s folder, then calls
:func:`review_with_llm` with its brief, its permission rules and the commands whose verdicts it judges. The agent
runs there with the folder holding this install's ``kicad-skill`` command (beside the interpreter, else its scripts
folder) first on its ``PATH``. Every kicad-skill command it runs appends its JSON envelope to the journal
(``KICAD_SKILL_JOURNAL``), which sits in a folder of its own outside the agent's, where the agent's Write cannot reach
it: a step reads the commands' verdicts from there, never from what the agent says.
"""

from __future__ import annotations

import shlex
import shutil
import sys
import sysconfig
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from kicad_skill.adapters.claude_code.headless import (
    CLAUDE_REMEDY,
    AgentRequest,
    ResultSubtype,
    result_subtype,
    run_agent,
)
from kicad_skill.adapters.claude_code.rules import RULES_PAGE, placement_rules
from kicad_skill.adapters.kicad_cli.runner import ToolMissingError, find_tool
from kicad_skill.adapters.operations.llm_config import DEFAULT_LLM_MAX_USD, DEFAULT_LLM_MODEL
from kicad_skill.adapters.operations.results import JOURNAL_VARIABLE, Answer

if TYPE_CHECKING:
    from collections.abc import Collection, Generator, Iterator, Sequence

    from kicad_skill.adapters.claude_code.headless import AgentRun

__all__ = [
    "AGENT_TIMEOUT",
    "LOG_CHARS",
    "MAX_CALLS",
    "MAX_RUN_CHARS",
    "NAME_CHARS",
    "NETLIST_NAME",
    "PROPOSALS",
    "RESULT_CHARS",
    "ROLES_NAME",
    "RUNNER_RULES",
    "TARGET_CHARS",
    "AgentCallData",
    "AgentRunData",
    "AgentRunError",
    "AgentSettings",
    "JournalEnvelope",
    "JournalError",
    "LlmRun",
    "StagedFiles",
    "Workspace",
    "agent_ready",
    "agent_workspace",
    "board_argument",
    "ended_normally",
    "fence",
    "iter_journal",
    "never_worked",
    "read_journal",
    "review_with_llm",
    "run_data",
    "stage_side_files",
]

#: Seconds before a run of any LLM step is stopped: the arms test's longest LLM repair took 701 s.
AGENT_TIMEOUT = 3600.0

#: The last characters of the agent's final answer kept for the report.
RESULT_CHARS = 2000

#: The most calls, and the most denials, a run's data keeps (the first ones; the rest are counted). A one-hour run
#: makes a few hundred calls; the bound keeps a report under its read cap however long the run.
MAX_CALLS = 500

#: The first characters of a call's shell command or file name kept, and of a denial.
TARGET_CHARS = 1000

#: The first characters of a call's tool name kept, and of the result's subtype.
NAME_CHARS = 64

#: The last characters of the run's stderr tail kept.
LOG_CHARS = 4000

#: The most characters the texts of one run's data hold, every list and text at its bound: what a report holding
#: the run is sized from.
MAX_RUN_CHARS = (
    MAX_CALLS * (NAME_CHARS + TARGET_CHARS) + MAX_CALLS * TARGET_CHARS + NAME_CHARS + RESULT_CHARS + LOG_CHARS
)


#: The folder, inside the agent's, where the agent may write; the only place it may.
PROPOSALS = "proposals"

#: The rules every agent gets on top of its step's: the top-level help, and writing under ``proposals/``.
RUNNER_RULES = ("Bash(kicad-skill --help)", f"Edit(./{PROPOSALS}/**)")


class AgentRunError(RuntimeError):
    """The agent ended without doing any of the work its step judges."""


class JournalError(BaseModel, frozen=True):
    """A command's error, as its envelope carries it.

    Attributes:
        type: the error's type name.
        message: what went wrong.
    """

    type: str = ""
    message: str = ""


class JournalEnvelope(BaseModel, frozen=True):
    """One command's result, as the command appended it to the journal.

    Attributes:
        command: the command (``board apply-moves``).
        answer: its answer; ``None`` when it could not run.
        data: its data; each step reads the fields of the commands it judges.
        error: why it could not run; ``None`` when it ran.
    """

    model_config = ConfigDict(extra="ignore")

    command: str
    answer: Answer | None = None
    data: object = None
    error: JournalError | None = None


def board_argument(name: str) -> str:
    """The board's file name as a brief writes it into a command: the user chose it, so it may hold a blank or a quote.

    Example:
        >>> board_argument("pump.kicad_pcb"), board_argument("my pump.kicad_pcb"), board_argument("-p.kicad_pcb")
        ('pump.kicad_pcb', "'my pump.kicad_pcb'", './-p.kicad_pcb')
    """
    return shlex.quote(f"./{name}" if name.startswith("-") else name)


def fence(rules: Sequence[str]) -> tuple[str, ...]:
    """``rules`` and the runner's own rules after them, each once, so no step can leave the fence out.

    Example:
        >>> fence(("Bash(kicad-skill board area *)",))
        ('Bash(kicad-skill board area *)', 'Bash(kicad-skill --help)', 'Edit(./proposals/**)')
    """
    return tuple(dict.fromkeys((*rules, *RUNNER_RULES)))


@dataclass(frozen=True)
class AgentSettings:
    """How the agent runs.

    Attributes:
        model: the model the agent runs on.
        max_usd: the most the run may spend, US dollars; ``None`` sets no cap.
        timeout: seconds before the run is stopped.
        agent: the agent program and its leading arguments; ``None`` runs ``claude`` found on ``PATH``.
    """

    model: str = DEFAULT_LLM_MODEL
    max_usd: float | None = DEFAULT_LLM_MAX_USD
    timeout: float = AGENT_TIMEOUT
    agent: tuple[str, ...] | None = None


@dataclass(frozen=True)
class Workspace:
    """Where one run works.

    Attributes:
        folder: the agent's working folder; the step stages its copies here.
        journal: the journal the commands append to, in a folder of its own outside ``folder``.
    """

    folder: Path
    journal: Path


#: The roles file's name in the agent's folder.
ROLES_NAME = "roles.toml"

#: The netlist's name in the agent's folder.
NETLIST_NAME = "board.net"


@dataclass(frozen=True)
class StagedFiles:
    """The names the agent's brief gives the files staged beside its copy of the board.

    Attributes:
        roles: the roles file's name; ``None`` when none was staged.
        netlist: the netlist's name; ``None`` when none was staged.
        rules: the placement rules page's name.
    """

    roles: str | None
    netlist: str | None
    rules: str


def stage_side_files(workspace: Workspace, *, roles: bytes | None, netlist: bytes | None) -> StagedFiles:
    """The roles file and the netlist (each as read, when given) and the placement rules page written into the
    agent's folder, under the names its brief gives them."""
    if roles is not None:
        (workspace.folder / ROLES_NAME).write_bytes(roles)
    if netlist is not None:
        (workspace.folder / NETLIST_NAME).write_bytes(netlist)
    (workspace.folder / RULES_PAGE).write_text(placement_rules(), encoding="utf-8")
    return StagedFiles(
        roles=None if roles is None else ROLES_NAME,
        netlist=None if netlist is None else NETLIST_NAME,
        rules=RULES_PAGE,
    )


class AgentCallData(BaseModel, frozen=True, extra="forbid"):
    """One call the agent made, as its stream reported it.

    Attributes:
        tool: the tool (``Bash``, ``Write``).
        target: the shell command or the file it named.
        failed: whether the call failed; ``None`` when the stream ended before its result.
    """

    tool: str = Field(max_length=NAME_CHARS)
    target: str = Field(max_length=TARGET_CHARS)
    failed: bool | None


class AgentRunData(BaseModel, frozen=True, extra="forbid"):
    """How the agent's run went, as its stream and its exit reported it.

    Every text and list is bounded, so a report holding it stays under its read cap however long the run.

    Attributes:
        finished: the stream reached its result event (it was not cut off).
        timed_out: the run was stopped at its timeout.
        returncode: the agent's exit code.
        cost_usd: what the run cost, as Claude Code reports it.
        turns: the turns it took.
        subtype: the result event's subtype as Claude Code wrote it; ``None`` when there was none.
        is_error: the result event said the run ended in an error.
        stopped_at_cap: the run was stopped at its cost cap (the subtype is ``error_max_budget_usd``,
            :attr:`~kicad_skill.adapters.claude_code.headless.ResultSubtype.MAX_BUDGET`).
        max_usd: the cost cap the run had, US dollars; ``None`` when it had none.
        calls: the calls the agent made, in order, the first :data:`MAX_CALLS`, each target cut to
            :data:`TARGET_CHARS`.
        calls_cut: the calls past those.
        denials: each call its fence denied, bounded as ``calls``.
        denials_cut: the denials past those.
        result: the end of the agent's final answer.
        log: the end of the last lines the agent wrote to stderr.
    """

    finished: bool
    timed_out: bool
    returncode: int | None
    cost_usd: float | None
    turns: int | None
    subtype: str | None = Field(max_length=NAME_CHARS)
    is_error: bool
    stopped_at_cap: bool
    max_usd: float | None
    calls: list[AgentCallData] = Field(max_length=MAX_CALLS)
    calls_cut: int = Field(ge=0)
    denials: list[Annotated[str, Field(max_length=TARGET_CHARS)]] = Field(max_length=MAX_CALLS)
    denials_cut: int = Field(ge=0)
    result: str = Field(max_length=RESULT_CHARS)
    log: str = Field(max_length=LOG_CHARS)

    @model_validator(mode="after")
    def _stopped_at_cap_is_the_subtype(self) -> AgentRunData:
        """``stopped_at_cap`` is read from the subtype, so a copy that differs from it (a report edited by hand) is
        refused."""
        if self.stopped_at_cap != (self.ended is ResultSubtype.MAX_BUDGET):
            raise ValueError(f"stopped_at_cap must say whether the subtype is {ResultSubtype.MAX_BUDGET.value}")
        return self

    @property
    def ended(self) -> ResultSubtype | None:
        """How the run ended, as its subtype says it; ``None`` when it gave none."""
        return result_subtype(self.subtype)


def ended_normally(data: AgentRunData) -> bool:
    """Whether the run ended as a finished one: its result reached, no error in it, exit code 0, no stop.

    A logged-out or rate-limited ``claude`` still prints a result (its failure, on stdout) and exits non-zero, so
    the result alone does not say the run worked.
    """
    success = data.ended in (None, ResultSubtype.SUCCESS)
    return data.finished and success and not (data.timed_out or data.is_error) and data.returncode == 0


def never_worked(data: AgentRunData, *, journaled: int, work: str) -> AgentRunError | None:
    """The error for a run that did not end normally and journaled none of ``work``; ``None`` for any other run.

    Such a run says nothing about the design: an answer of ``no`` would read as "the agent found nothing", so the
    step raises this instead, with what the run left to say why (its exit code, its answer, its stderr's tail).

    Args:
        data: how the run went.
        journaled: how many of the calls the step judges the journal holds.
        work: those calls, named for the message (``board judge-moves call``).
    """
    if journaled or ended_normally(data):
        return None
    if data.timed_out:
        why = "stopped at its timeout"
    elif data.stopped_at_cap:
        why = f"stopped at its cost cap of {data.max_usd:g} USD"
    elif not data.finished:
        why = "its stream ended without a result"
    else:
        why = f"its result was an error ({data.subtype or 'no subtype'})"
    parts = [f"the agent ended without any {work} ({why}); exit code {data.returncode}"]
    parts += [f"its answer: {data.result}"] if data.result else []
    parts += [f"its stderr: {data.log}"] if data.log else []
    return AgentRunError("; ".join(parts))


@dataclass(frozen=True)
class LlmRun:
    """One run of the agent, as a step judges it.

    Attributes:
        data: how the run went.
        envelopes: the envelopes of the commands the step asked for, in the order they ran.
    """

    data: AgentRunData
    envelopes: list[JournalEnvelope]


@contextmanager
def _scratch_folder(prefix: str) -> Generator[Path, None, None]:
    """A new folder in the system temp folder, removed when the block ends as far as it can be.

    What cannot be removed stays behind, unreported: on Windows a process the agent started can still hold the
    folder after a timeout stopped the agent (``taskkill /T /F`` ends its children asynchronously), and raising here
    would discard a run that has already cost money. ``TemporaryDirectory(ignore_cleanup_errors=True)`` does not
    hold that promise: on Python 3.10 (measured 3.10.22) its cleanup of a folder it may not remove recurses until
    ``RecursionError``, the flag notwithstanding.
    """
    folder = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


@contextmanager
def agent_workspace() -> Generator[Workspace, None, None]:
    """A fresh agent folder and journal; both are removed when the block ends, and one that cannot be stays behind."""
    with _scratch_folder("kicad_skill_llm_") as folder, _scratch_folder("kicad_skill_journal_") as journal_dir:
        (folder / PROPOSALS).mkdir()
        yield Workspace(folder, journal_dir / "journal.jsonl")


def _kicad_skill_dir() -> Path:
    """The folder holding this install's ``kicad-skill`` command, which the agent's PATH starts with.

    A venv puts it beside the interpreter; an install into a system interpreter puts it in the interpreter's
    scripts folder (on Windows ``Scripts`` below ``python.exe``, as CI's install does). Both are tried, in that
    order.

    Raises:
        ToolMissingError: neither folder holds a ``kicad-skill`` command.
    """
    for folder in (Path(sys.executable).parent, Path(sysconfig.get_path("scripts"))):
        if shutil.which("kicad-skill", path=str(folder)) is not None:
            return folder
    raise ToolMissingError("kicad-skill", f"install kicad-skill into the environment of {sys.executable}")


def agent_ready(settings: AgentSettings) -> None:
    """Refuse up front a run that could not start, so work done before it is not lost to a missing command.

    Raises:
        ToolMissingError: ``claude`` is not on ``PATH`` (when ``settings.agent`` names no other program), or no
            ``kicad-skill`` command sits beside this interpreter or in its scripts folder.
    """
    if settings.agent is None:
        find_tool("claude", remedy=CLAUDE_REMEDY)
    _kicad_skill_dir()


def _envelope(line: bytes, commands: Collection[str]) -> JournalEnvelope | None:
    """The line's envelope when it holds one of ``commands``; ``None`` for any other line.

    A line that is no envelope (not JSON, no ``command``, an answer other than yes or no) is skipped like one of a
    command not asked for: the journal is written by every command the agent ran, and one bad line must not cost
    the run.
    """
    try:
        envelope = JournalEnvelope.model_validate_json(line.decode("utf-8", errors="replace"))
    except ValidationError:
        return None
    return envelope if envelope.command in commands else None


def iter_journal(path: Path, *, commands: Collection[str]) -> Iterator[JournalEnvelope]:
    """The envelopes of ``commands`` in the journal, in order, read as they are asked for; none without the file.

    The journal is read a line at a time and each envelope is handed on as it is read, so a caller that holds what
    it needs of each (a count, the best kept list) takes no memory for the rest however long the run was. Only
    ``\\n`` ends a line: the writer leaves U+2028, U+2029 and U+0085 unescaped inside strings, and a text-mode split
    would cut such an envelope in two; a ``\\r`` left before the ``\\n`` is JSON whitespace. A command stopped at
    the timeout can leave its line cut mid-character: the broken bytes are replaced, so that line is skipped and
    every whole one is read, rather than the run being lost to a decode error. The file must still be there when
    the envelopes are asked for: read them inside the :func:`agent_workspace` block.
    """
    if not commands:
        return
    try:
        stream = path.open("rb")
    except FileNotFoundError:
        return
    with stream:
        for line in stream:
            if (envelope := _envelope(line, commands)) is not None:
                yield envelope


def read_journal(path: Path, *, commands: Collection[str]) -> list[JournalEnvelope]:
    """The envelopes of ``commands`` in the journal, in order, all held (:func:`iter_journal` reads them).

    The commands a step does not judge (the agent's reading commands, often most of a run) cost no memory however
    long the run was; the envelopes of ``commands`` are all held.
    """
    return list(iter_journal(path, commands=commands))


def review_with_llm(
    workspace: Workspace,
    *,
    prompt: str,
    allowed: tuple[str, ...],
    settings: AgentSettings,
    commands: Collection[str],
) -> LlmRun:
    """Run the agent in ``workspace.folder`` with ``prompt``, fenced by the permission rules ``allowed``.

    Args:
        workspace: where the agent works and the journal it is given.
        prompt: the step's brief.
        allowed: the step's permission rules; the runner's own are added after them.
        settings: model, cost cap, timeout and agent program.
        commands: the commands whose envelopes the run holds for the step (``board apply-moves``); the rest are
            not kept. A step that judges many calls passes none and reads them with :func:`iter_journal` inside
            the :func:`agent_workspace` block, so it holds only what it keeps of each.

    Returns:
        How the run went, and the envelopes of ``commands`` the run's commands appended to the journal, in order.

    Raises:
        ToolMissingError: ``claude``, or ``kicad-skill`` beside this interpreter or in its scripts folder, is
            missing.
        ToolError: the agent could not start.
    """
    request = AgentRequest(
        prompt=prompt,
        workdir=workspace.folder,
        allowed=fence(allowed),
        model=settings.model,
        max_usd=settings.max_usd,
        timeout=settings.timeout,
        path_dirs=(_kicad_skill_dir(),),
        environment=((JOURNAL_VARIABLE, str(workspace.journal)),),
    )
    run = run_agent(request, command=settings.agent)
    return LlmRun(
        data=run_data(run, max_usd=settings.max_usd), envelopes=read_journal(workspace.journal, commands=commands)
    )


def run_data(run: AgentRun, *, max_usd: float | None) -> AgentRunData:
    """What a step keeps of ``run``, which had the cap ``max_usd``: everything bounded, the cut calls counted."""
    calls = [
        AgentCallData(tool=call.tool[:NAME_CHARS], target=call.target[:TARGET_CHARS], failed=call.failed)
        for call in run.calls
    ]
    return AgentRunData(
        finished=run.finished,
        timed_out=run.timed_out,
        returncode=run.returncode,
        cost_usd=run.cost_usd,
        turns=run.turns,
        subtype=None if run.subtype is None else run.subtype[:NAME_CHARS],
        is_error=run.is_error,
        stopped_at_cap=result_subtype(run.subtype) is ResultSubtype.MAX_BUDGET,
        max_usd=max_usd,
        calls=calls[:MAX_CALLS],
        calls_cut=max(0, len(calls) - MAX_CALLS),
        denials=[denial[:TARGET_CHARS] for denial in run.denials[:MAX_CALLS]],
        denials_cut=max(0, len(run.denials) - MAX_CALLS),
        result=run.result[-RESULT_CHARS:],
        log=run.log[-LOG_CHARS:],
    )
