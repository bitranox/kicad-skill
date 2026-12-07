"""The one runner of kicad-skill's LLM steps: Claude Code, run headless and fenced, in a folder of staged copies.

A step stages the copies its agent works on into :func:`agent_workspace`'s folder, then calls
:func:`review_with_llm` with its brief and its permission rules. The agent runs there with the folder holding this
install's ``kicad-skill`` command (beside the interpreter, else its scripts folder) first on its ``PATH``. Every
kicad-skill command it runs appends its JSON envelope to the journal (``KICAD_SKILL_JOURNAL``), which sits in a
folder of its own outside the agent's, where the agent's Write cannot reach it: a step reads the commands' verdicts
from there, never from what the agent says.
"""

from __future__ import annotations

import shutil
import sys
import sysconfig
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, ValidationError

from kicad_skill.adapters.claude_code.headless import CLAUDE_REMEDY, AgentRequest, run_agent
from kicad_skill.adapters.kicad_cli.runner import ToolMissingError, find_tool
from kicad_skill.adapters.operations.results import JOURNAL_VARIABLE
from kicad_skill.adapters.operations.routing_inputs import DEFAULT_LLM_MAX_USD, DEFAULT_LLM_MODEL

if TYPE_CHECKING:
    from collections.abc import Generator, Sequence

__all__ = [
    "DEFAULT_TIMEOUT",
    "PROPOSALS",
    "RESULT_CHARS",
    "RUNNER_RULES",
    "AgentRunData",
    "AgentSettings",
    "JournalEnvelope",
    "JournalError",
    "Workspace",
    "agent_ready",
    "agent_workspace",
    "fence",
    "journal_envelopes",
    "read_journal",
    "review_with_llm",
]

#: Seconds before a run is stopped: the arms test's longest LLM repair took 701 s.
DEFAULT_TIMEOUT = 3600.0

#: The last characters of the agent's final answer kept for the report.
RESULT_CHARS = 2000

#: The folder, inside the agent's, where the agent may write; the only place it may.
PROPOSALS = "proposals"

#: The rules every agent gets on top of its step's: the top-level help, and writing under ``proposals/``.
RUNNER_RULES = ("Bash(kicad-skill --help)", f"Edit(./{PROPOSALS}/**)")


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
        answer: its answer (``yes``, ``no``); ``None`` when it could not run.
        data: its data; each step reads the fields of the commands it judges.
        error: why it could not run; ``None`` when it ran.
    """

    model_config = ConfigDict(extra="ignore")

    command: str
    answer: str | None = None
    data: object = None
    error: JournalError | None = None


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
    timeout: float = DEFAULT_TIMEOUT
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


class AgentRunData(BaseModel, frozen=True):
    """How the agent's run went, as its stream and its exit reported it.

    Attributes:
        finished: the run reached its end (it was not cut off).
        timed_out: the run was stopped at its timeout.
        returncode: the agent's exit code.
        cost_usd: what the run cost, as Claude Code reports it.
        turns: the turns it took.
        calls: every call the agent made, in order, as ``tool: command or file``.
        denials: each call its fence denied.
        result: the end of the agent's final answer.
        log: the last lines the agent wrote to stderr.
    """

    finished: bool
    timed_out: bool
    returncode: int | None
    cost_usd: float | None
    turns: int | None
    calls: list[str]
    denials: list[str]
    result: str
    log: str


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


def _envelope(line: str) -> JournalEnvelope | None:
    try:
        return JournalEnvelope.model_validate_json(line)
    except ValidationError:
        return None


def journal_envelopes(text: str) -> list[JournalEnvelope]:
    """Each command envelope in the journal, in order (one a line); a line that holds none is skipped.

    Only ``\\n`` ends a line: the writer leaves U+2028, U+2029 and U+0085 unescaped inside strings, and
    ``str.splitlines`` would cut such an envelope in two. A ``\\r`` left before the ``\\n`` is JSON whitespace.

    Example:
        >>> [e.command for e in journal_envelopes('{"command": "board area"}')]
        ['board area']
    """
    return [envelope for envelope in map(_envelope, text.split("\n")) if envelope is not None]


def read_journal(path: Path) -> list[JournalEnvelope]:
    """The journal's envelopes; none when no command wrote one.

    A command stopped at the timeout can leave its line cut mid-character: the broken bytes are replaced, so that
    line is skipped and every whole one before it is kept, rather than the run being lost to a decode error.
    """
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return []
    return journal_envelopes(text)


def review_with_llm(
    workspace: Workspace, *, prompt: str, allowed: tuple[str, ...], settings: AgentSettings
) -> tuple[AgentRunData, list[JournalEnvelope]]:
    """Run the agent in ``workspace.folder`` with ``prompt``, fenced by the permission rules ``allowed``.

    Returns:
        How the run went, and every envelope the commands it ran appended to the journal, in order.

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
    data = AgentRunData(
        finished=run.finished,
        timed_out=run.timed_out,
        returncode=run.returncode,
        cost_usd=run.cost_usd,
        turns=run.turns,
        calls=[f"{call.tool}: {call.target}" for call in run.calls],
        denials=list(run.denials),
        result=run.result[-RESULT_CHARS:],
        log=run.log,
    )
    return data, read_journal(workspace.journal)
