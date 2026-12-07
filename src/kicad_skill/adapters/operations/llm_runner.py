"""The one runner of kicad-skill's LLM steps: Claude Code, run headless and fenced, in a folder of staged copies.

A step stages the copies its agent works on into :func:`agent_workspace`'s folder, then calls
:func:`review_with_llm` with its brief and its permission rules. The agent runs there with the ``kicad-skill``
command beside this interpreter first on its ``PATH``. Every kicad-skill command it runs appends its JSON envelope
to the journal (``KICAD_SKILL_JOURNAL``), which sits in a folder of its own outside the agent's, where the agent's
Write cannot reach it: a step reads the commands' verdicts from there, never from what the agent says.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

from pydantic import BaseModel

from kicad_skill.adapters.claude_code.headless import CLAUDE_REMEDY, AgentRequest, run_agent
from kicad_skill.adapters.kicad_cli.runner import ToolMissingError, find_tool
from kicad_skill.adapters.operations.results import JOURNAL_VARIABLE
from kicad_skill.adapters.operations.routing_inputs import DEFAULT_LLM_MAX_USD, DEFAULT_LLM_MODEL

if TYPE_CHECKING:
    from collections.abc import Generator

__all__ = [
    "DEFAULT_TIMEOUT",
    "RESULT_CHARS",
    "AgentRunData",
    "AgentSettings",
    "Workspace",
    "agent_ready",
    "agent_workspace",
    "journal_envelopes",
    "review_with_llm",
]

#: Seconds before a run is stopped: the arms test's longest LLM repair took 701 s.
DEFAULT_TIMEOUT = 3600.0

#: The last characters of the agent's final answer kept for the report.
RESULT_CHARS = 2000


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
def agent_workspace() -> Generator[Workspace, None, None]:
    """A fresh agent folder and journal; both are removed when the block ends."""
    with (
        tempfile.TemporaryDirectory(prefix="kicad_skill_llm_") as folder,
        tempfile.TemporaryDirectory(prefix="kicad_skill_journal_") as journal_dir,
    ):
        yield Workspace(Path(folder), Path(journal_dir) / "journal.jsonl")


def _kicad_skill_dir() -> Path:
    """The folder of the ``kicad-skill`` command beside this interpreter, which the agent's PATH starts with.

    Raises:
        ToolMissingError: the running interpreter's folder holds no ``kicad-skill`` command.
    """
    folder = Path(sys.executable).parent
    if shutil.which("kicad-skill", path=str(folder)) is None:
        raise ToolMissingError("kicad-skill", f"install kicad-skill so its command sits beside {sys.executable}")
    return folder


def agent_ready(settings: AgentSettings) -> None:
    """Refuse up front a run that could not start, so work done before it is not lost to a missing command.

    Raises:
        ToolMissingError: ``claude`` is not on ``PATH`` (when ``settings.agent`` names no other program), or no
            ``kicad-skill`` command sits beside this interpreter.
    """
    if settings.agent is None:
        find_tool("claude", remedy=CLAUDE_REMEDY)
    _kicad_skill_dir()


def journal_envelopes(text: str) -> list[dict[str, object]]:
    """Each JSON object in the journal, in order (one envelope a line); a line that holds none is skipped.

    Example:
        >>> journal_envelopes('{"command": "board area"}')
        [{'command': 'board area'}]
    """
    envelopes: list[dict[str, object]] = []
    for line in text.splitlines():
        try:
            envelope = json.loads(line)
        except ValueError:
            continue
        if isinstance(envelope, dict):
            envelopes.append(cast("dict[str, object]", envelope))
    return envelopes


def review_with_llm(
    workspace: Workspace, *, prompt: str, allowed: tuple[str, ...], settings: AgentSettings
) -> tuple[AgentRunData, list[dict[str, object]]]:
    """Run the agent in ``workspace.folder`` with ``prompt``, fenced by the permission rules ``allowed``.

    Returns:
        How the run went, and every envelope the commands it ran appended to the journal, in order.

    Raises:
        ToolMissingError: ``claude``, or ``kicad-skill`` beside this interpreter, is missing.
        ToolError: the agent could not start.
    """
    request = AgentRequest(
        prompt=prompt,
        workdir=workspace.folder,
        allowed=allowed,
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
    journal = workspace.journal.read_text(encoding="utf-8") if workspace.journal.is_file() else ""
    return data, journal_envelopes(journal)
