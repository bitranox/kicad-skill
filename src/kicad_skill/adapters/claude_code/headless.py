"""Run Claude Code headless (``claude -p``) as a fenced agent in one folder, and read back what it did.

The run is shut off from the user's own Claude Code setup and fenced to what the caller allows; each measure below
was observed on Claude Code 2.1.337 (docs/research/2026-12-07-llm-repair-step-design.md):

* ``--setting-sources project`` loads none of the user's plugins, hooks or settings, and ``--strict-mcp-config``
  none of their MCP servers, so nothing of theirs acts in the run; the login is still used (``--bare`` would be
  stricter but reads only an API key).
* ``--tools Bash,Read,Write`` with ``--allowedTools`` rules and ``--permission-mode dontAsk``: a call no rule allows is
  denied at once rather than waiting for a person, a chained shell command is judged per part, and Read and Write
  stay inside the working folder.

The run gets no stdin (Claude Code otherwise waits for piped input) and starts in a process group of its own, so a
timeout stops the shells it started too, not only ``claude`` itself. A run stopped that way is returned with what
its stream reached: the work its tools did by then is on disk, and the caller judges it.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess  # nosec B404 - the program and every argument are built here, no shell parses them
import sys
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, cast

from kicad_skill.adapters.kicad_cli.runner import ToolError, find_tool

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

__all__ = [
    "AgentCall",
    "AgentRequest",
    "AgentRun",
    "ParsedStream",
    "ResultSubtype",
    "agent_argv",
    "parse_stream",
    "result_subtype",
    "run_agent",
]

#: How to get the ``claude`` command when it is missing.
CLAUDE_REMEDY = "install Claude Code (https://code.claude.com/docs) and log in once with `claude`"

#: The built-in tools the agent gets; what each may touch is the caller's ``allowed`` rules.
AGENT_TOOLS = "Bash,Read,Write"

#: The last lines of the run's stderr kept for a report.
LOG_LINES = 20

# Windows has no process groups by session: a new process group lets taskkill /T reach the tree. The constant
# exists only on Windows; elsewhere Popen requires creationflags to be 0.
_NEW_GROUP: int = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)


class ResultSubtype(str, Enum):
    """How a run ended, as the result event's ``subtype`` says it, closed to what this package decides on.

    The Agent SDK's result message documents ``success`` and the error subtypes ``error_max_turns``,
    ``error_during_execution``, ``error_max_budget_usd`` and ``error_max_structured_output_retries``; that
    ``error_max_budget_usd`` means the ``--max-budget-usd`` cap is read from its name, the docs give no prose. Only
    success and the cost cap change what is done, so every other subtype, one Claude Code adds later included, is
    :attr:`OTHER_ERROR`. The subtype as written is kept beside it for the report.
    """

    SUCCESS = "success"
    MAX_BUDGET = "error_max_budget_usd"
    OTHER_ERROR = "other_error"


def result_subtype(subtype: str | None) -> ResultSubtype | None:
    """``subtype`` as Claude Code wrote it, closed to :class:`ResultSubtype`; ``None`` when there was none.

    Examples:
        >>> result_subtype("error_max_budget_usd") is ResultSubtype.MAX_BUDGET
        True
        >>> result_subtype("error_max_turns") is ResultSubtype.OTHER_ERROR
        True
    """
    if subtype is None:
        return None
    if subtype in (ResultSubtype.SUCCESS.value, ResultSubtype.MAX_BUDGET.value):
        return ResultSubtype(subtype)
    return ResultSubtype.OTHER_ERROR


@dataclass(frozen=True)
class AgentRequest:
    """One headless run.

    Attributes:
        prompt: the task.
        workdir: the folder the agent works in; Read and Write stay inside it.
        allowed: the permission rules (``Bash(kicad-skill board problems *)``, ``Edit(./**)``); every other call
            is denied.
        model: the model (``opus``, or a full model name).
        max_usd: the most the run may spend, in US dollars; ``None`` sets no cap.
        timeout: seconds before the run is stopped.
        path_dirs: folders put first on the agent's ``PATH``, where the commands its rules name are found.
        environment: variables set for the agent and every command it runs, over this process's environment.
    """

    prompt: str
    workdir: Path
    allowed: tuple[str, ...]
    model: str
    max_usd: float | None
    timeout: float
    path_dirs: tuple[Path, ...] = ()
    environment: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class AgentCall:
    """One tool call the agent made: the tool, the shell command or file it named, whether it failed, its output.

    ``output`` is the text the tool gave back (a command's stdout, a refusal); empty until its result arrives.
    """

    tool: str
    target: str
    failed: bool | None
    output: str = ""


@dataclass(frozen=True)
class ParsedStream:
    """What a run's event stream says it did.

    Attributes:
        calls: every tool call, in order, with its outcome (``None`` when the stream ends before it).
        denials: each call the permission rules denied, as ``tool: target``.
        finished: the stream reached its result event.
        result: the agent's final answer, or the result's ``errors`` joined when it ended in an error; empty when
            not finished.
        turns: the turns the run took; ``None`` when not finished.
        cost_usd: what the run cost; ``None`` when not finished.
        subtype: the result event's ``subtype`` as Claude Code wrote it (``success``, ``error_max_budget_usd``);
            ``None`` when not finished or not given.
        is_error: the result event's ``is_error``; ``False`` when not finished or not given.
    """

    calls: tuple[AgentCall, ...]
    denials: tuple[str, ...]
    finished: bool
    result: str
    turns: int | None
    cost_usd: float | None
    subtype: str | None = None
    is_error: bool = False


@dataclass(frozen=True)
class AgentRun(ParsedStream):
    """A run: its exit code, stderr's last lines and whether it was stopped at its timeout, beside its stream."""

    returncode: int = 0
    log: str = ""
    timed_out: bool = False


def agent_argv(command: Sequence[str], request: AgentRequest) -> list[str]:
    """The command line of the run: ``command`` (``claude``, or a stand-in) and the options that fence it."""
    argv = [*command, "-p", request.prompt]
    argv += ["--output-format", "stream-json", "--verbose", "--model", request.model]
    argv += ["--setting-sources", "project", "--strict-mcp-config", "--no-session-persistence"]
    argv += ["--permission-mode", "dontAsk", "--tools", AGENT_TOOLS]
    if request.max_usd is not None:
        argv += ["--max-budget-usd", f"{request.max_usd:g}"]
    # --allowedTools takes every word up to the next option, so it goes last.
    return [*argv, "--allowedTools", *request.allowed]


def _events(text: str) -> list[dict[str, object]]:
    """Each JSON object line of the stream; any other line (a stray print) is passed over."""
    events: list[dict[str, object]] = []
    for line in text.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(cast("dict[str, object]", event))
    return events


def _blocks(event: dict[str, object]) -> list[dict[str, object]]:
    message = event.get("message")
    content = cast("dict[str, object]", message).get("content") if isinstance(message, dict) else None
    if not isinstance(content, list):
        return []
    return [cast("dict[str, object]", block) for block in cast("list[object]", content) if isinstance(block, dict)]


def _target(arguments: object) -> str:
    """The shell command a call ran, or the file it named; empty when it named neither."""
    if not isinstance(arguments, dict):
        return ""
    fields = cast("dict[str, object]", arguments)
    for key in ("command", "file_path"):
        value = fields.get(key)
        if isinstance(value, str):
            return value
    return ""


def _output(content: object) -> str:
    """A tool result's text: given as a string, or as blocks whose text ones are joined (an image has none)."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    blocks = [cast("dict[str, object]", block) for block in cast("list[object]", content) if isinstance(block, dict)]
    return "\n".join(str(block.get("text", "")) for block in blocks if block.get("type") == "text")


def _denials(event: dict[str, object]) -> tuple[str, ...]:
    listed = event.get("permission_denials")
    if not isinstance(listed, list):
        return ()
    entries = [cast("dict[str, object]", item) for item in cast("list[object]", listed) if isinstance(item, dict)]
    return tuple(f"{entry.get('tool_name')}: {_target(entry.get('tool_input'))}" for entry in entries)


def parse_stream(text: str) -> ParsedStream:
    """Read a ``--output-format stream-json`` run back: its calls in order, their outcomes and the run's totals."""
    calls: dict[str, AgentCall] = {}
    final: dict[str, object] | None = None
    for event in _events(text):
        if event.get("type") == "result":
            final = event
        for block in _blocks(event):
            key = str(block.get("id") or block.get("tool_use_id"))
            if block.get("type") == "tool_use":
                calls[key] = AgentCall(tool=str(block.get("name")), target=_target(block.get("input")), failed=None)
            elif block.get("type") == "tool_result" and key in calls:
                failed = block.get("is_error") is True
                calls[key] = AgentCall(calls[key].tool, calls[key].target, failed, _output(block.get("content")))
    if final is None:
        return ParsedStream(tuple(calls.values()), (), finished=False, result="", turns=None, cost_usd=None)
    turns, cost, subtype = final.get("num_turns"), final.get("total_cost_usd"), final.get("subtype")
    return ParsedStream(
        calls=tuple(calls.values()),
        denials=_denials(final),
        finished=True,
        result=_answer(final),
        turns=turns if isinstance(turns, int) else None,
        cost_usd=float(cost) if isinstance(cost, (int, float)) else None,
        subtype=subtype if isinstance(subtype, str) else None,
        is_error=final.get("is_error") is True,
    )


def _answer(final: dict[str, object]) -> str:
    """The result event's answer: its ``result``, else (the error kind has none) its ``errors`` one per line."""
    result = final.get("result")
    if isinstance(result, str) and result:
        return result
    errors = final.get("errors")
    if not isinstance(errors, list):
        return ""
    return "\n".join(str(error) for error in cast("list[object]", errors))


def _environment(request: AgentRequest) -> dict[str, str]:
    path = os.pathsep.join([*(str(folder) for folder in request.path_dirs), os.environ.get("PATH", "")])
    return {**os.environ, **dict(request.environment), "PATH": path}


def _stop_tree(process: subprocess.Popen[str]) -> tuple[str, str]:
    """Stop ``process`` and everything it started (its process group, or on Windows its tree); what it wrote."""
    if sys.platform == "win32":
        subprocess.run(  # noqa: S603  # nosec B603 B607 - taskkill with a pid this module started
            ["taskkill", "/T", "/F", "/PID", str(process.pid)],  # noqa: S607
            capture_output=True,
            check=False,
        )
    else:
        os.killpg(process.pid, signal.SIGKILL)
    return process.communicate()


def run_agent(request: AgentRequest, *, command: Sequence[str] | None = None) -> AgentRun:
    """Run the agent and read its stream back.

    Args:
        request: the task, its folder, its rules and its limits.
        command: the program to run; by default ``claude`` found on ``PATH``.

    Raises:
        ToolMissingError: ``claude`` is not on ``PATH``.
        ToolError: the program cannot start.
    """
    program = tuple(command) if command is not None else (find_tool("claude", remedy=CLAUDE_REMEDY),)
    argv = agent_argv(program, request)
    try:
        # Trust boundary: argv[0] is claude found on PATH (or the caller's stand-in); the rest is built above from
        # the request; no shell parses any of it.
        process = subprocess.Popen(  # noqa: S603  # nosec B603
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=request.workdir,
            env=_environment(request),
            start_new_session=sys.platform != "win32",
            creationflags=_NEW_GROUP,
        )
    except OSError as exc:
        raise ToolError(f"cannot start {program[0]}: {exc}") from None
    timed_out = False
    try:
        stdout, stderr = process.communicate(timeout=request.timeout)
    except subprocess.TimeoutExpired:
        stdout, stderr = _stop_tree(process)
        timed_out = True
    parsed = parse_stream(stdout)
    log = "\n".join(stderr.strip().splitlines()[-LOG_LINES:])
    return AgentRun(
        calls=parsed.calls,
        denials=parsed.denials,
        finished=parsed.finished,
        result=parsed.result,
        turns=parsed.turns,
        cost_usd=parsed.cost_usd,
        subtype=parsed.subtype,
        is_error=parsed.is_error,
        returncode=process.returncode,
        log=log,
        timed_out=timed_out,
    )
