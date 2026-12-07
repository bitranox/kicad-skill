"""place-auto's opt-in LLM repair step: Claude Code, run headless, repairs the chosen board with the board commands.

It runs only when ``board problems`` lists an error on the board place-auto chose. The agent works in a folder of
its own holding a copy of the board beside its project, the roles file and the placement rules page; it never
learns where the real board is. It gets the brief of the arms test that found the step worth building
(``docs/research/2026-12-07-repair-arms-prereg.md``), its paths filled in, plus where it works and what is blocked
(the first real run searched the filesystem for the rules page it had beside it, and was denied) and where its JSON
files go. Its fence (:func:`agent_rules`): Bash only for the six board commands and ``--help`` (allowed and not
counted), Write only under ``proposals/``, Read inside the folder (each measured,
``docs/research/2026-12-07-llm-repair-step-design.md``). So the board copy changes
only through ``apply-moves``, ``draw-routes`` and ``steer-routes``, each of which writes only a better board.

What comes back is judged again all the same, by the :class:`~kicad_skill.adapters.operations.board_score.MoveScore`
key against the board as given, and refused when any pad's net changed: the commands never rewire a pad, so a
changed net means the board was written some other way, and a board with different connections can score better
by leaving work out. Only a better board with the same connections is returned.

The six-writing-call budget is a rule of the brief, as in the arms test; the step counts the calls and reports
them, and ``max_usd`` and ``timeout`` bound the run itself.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from kicad_skill.adapters.claude_code.headless import CLAUDE_REMEDY, AgentRequest, run_agent
from kicad_skill.adapters.claude_code.rules import RULES_PAGE, placement_rules
from kicad_skill.adapters.kicad_cli.runner import ToolMissingError, find_tool
from kicad_skill.adapters.operations.board_problems import ProblemsData, list_board_problems
from kicad_skill.adapters.operations.board_score import MoveScore, board_score
from kicad_skill.adapters.operations.inputs import InputError
from kicad_skill.adapters.operations.results import JOURNAL_VARIABLE
from kicad_skill.adapters.operations.routing import stage_board
from kicad_skill.adapters.operations.routing_inputs import DEFAULT_LLM_MAX_USD, DEFAULT_LLM_MODEL
from kicad_skill.domain.pcb.geometry import read_board

if TYPE_CHECKING:
    from collections.abc import Sequence


__all__ = [
    "DEFAULT_TIMEOUT",
    "LLM_SECTION",
    "GivenBoard",
    "LlmRepairData",
    "LlmRepairRequest",
    "LlmSettings",
    "LlmWriteData",
    "agent_rules",
    "journal_writes",
    "llm_ready",
    "llm_settings",
    "repair_brief",
    "repair_with_llm",
]

#: The board commands that change the board; each writes only a better board.
WRITING_VERBS = ("apply-moves", "draw-routes", "steer-routes")

#: Their names in a result envelope.
WRITING_COMMANDS = tuple(f"board {verb}" for verb in WRITING_VERBS)

#: The board commands that only read it.
READING_VERBS = ("problems", "area", "nearest-fit")

#: The most writing calls the brief allows, refused ones included.
WRITE_BUDGET = 6

#: Seconds before the run is stopped: the arms test's longest LLM repair took 701 s.
DEFAULT_TIMEOUT = 3600.0

#: The roles file's name in the agent's folder.
ROLES_NAME = "roles.toml"

#: The folder, inside the agent's, where it may write its JSON files.
PROPOSALS = "proposals"

#: The last characters of the agent's final answer kept for the report.
RESULT_CHARS = 2000

_BRIEF = """You repair a placed and routed KiCad board with the `kicad-skill` command line. You work in the current \
folder, which holds everything you need; shell commands other than `kicad-skill board ...` and `--help` are blocked. \
The board is `{board}` (a copy made for you: write it only through the commands below){roles_clause}. First read the \
placement rules and their step 10 in `{rules}`, in this folder. Then run \
`kicad-skill board problems {board}{roles} --json`. For each problem, look at its surroundings with \
`kicad-skill board area {board} --x X --y Y{roles} --render PNG --json` and read the PNG; find free spots with \
`kicad-skill board nearest-fit`. Decide the repair yourself and send it with `kicad-skill board apply-moves`, \
`kicad-skill board draw-routes` or `kicad-skill board steer-routes` (each with{roles} --json); a result is written \
only when it is better than the board as it was (`data.kept`). You may make at most {budget} of these writing calls, \
refused ones included; reading calls are not counted. Stop when `board problems` lists no error, or after the \
{ordinal} writing call. Change no file in any other way. Report every writing call (the JSON file you sent, the \
answer, `data.before` and `data.after`), then the final `board problems` error and warning counts.
Write the JSON files you send, and nothing else, in `{proposals}/`."""

_ORDINALS = {6: "sixth"}


#: The configuration section holding the step's settings.
LLM_SECTION = "llm_repair"


class LlmSettings(BaseModel, frozen=True):
    """The ``[llm_repair]`` settings.

    Attributes:
        max_usd: the most one repair run may spend, US dollars, unless the run names its own cap.
    """

    model_config = ConfigDict(extra="forbid")

    max_usd: float = Field(default=DEFAULT_LLM_MAX_USD, gt=0, le=1000)


def llm_settings(section: object) -> LlmSettings:
    """The settings in a configuration's ``[llm_repair]`` section; absent keys take their defaults, no section too.

    Raises:
        InputError: the section is not a table, a key is unknown or a value is out of range; one
            ``llm_repair.<key>: reason`` per problem.

    Example:
        >>> llm_settings(None).max_usd, llm_settings({"max_usd": 3}).max_usd
        (10.0, 3.0)
    """
    if section is None:
        return LlmSettings()
    if not isinstance(section, Mapping):
        raise InputError(f"{LLM_SECTION}: expected a table, got {type(section).__name__}")
    try:
        return LlmSettings.model_validate(dict(cast("Mapping[str, object]", section)))
    except ValidationError as error:
        problems = "; ".join(
            f"{LLM_SECTION}.{'.'.join(str(part) for part in item['loc'])}: {item['msg']}" for item in error.errors()
        )
        raise InputError(problems) from None


@dataclass(frozen=True)
class LlmRepairRequest:
    """How the step runs.

    Attributes:
        roles_file: the roles file place-auto was given; ``None`` when none.
        model: the model the agent runs on.
        max_usd: the most the run may spend, US dollars; ``None`` sets no cap.
        timeout: seconds before the run is stopped.
        agent: the agent program and its leading arguments; ``None`` runs ``claude`` found on ``PATH``.
    """

    roles_file: str | None
    model: str = DEFAULT_LLM_MODEL
    max_usd: float | None = DEFAULT_LLM_MAX_USD
    timeout: float = DEFAULT_TIMEOUT
    agent: tuple[str, ...] | None = None


@dataclass(frozen=True)
class GivenBoard:
    """The board handed to the step.

    Attributes:
        text: the board.
        grounds: its ground nets, left out of the copper cost.
        necked: the ground nets its ground pass narrowed.
    """

    text: str
    grounds: frozenset[str]
    necked: list[str]


class LlmWriteData(BaseModel, frozen=True):
    """One writing command the agent ran, as the command itself recorded it in the journal.

    Attributes:
        command: the command (``board apply-moves``); the agent's whole command line is in ``calls``.
        answer: the command's answer (``yes`` written, ``no`` not); ``None`` when it could not run.
        kept: whether the command wrote the board.
        before: the board as it was; ``None`` when not reported.
        after: the board the command judged; ``None`` when nothing was routed or not reported.
        error: why it could not run (its error type and message); empty when it ran.
    """

    command: str
    answer: str | None
    kept: bool
    before: MoveScore | None
    after: MoveScore | None
    error: str = ""


class LlmRepairData(BaseModel, frozen=True):
    """What the step did.

    Attributes:
        ran: whether the agent was started.
        errors_before: the errors ``board problems`` listed on the board given.
        model: the model asked for.
        finished: the agent's run reached its end (it was not cut off).
        timed_out: the run was stopped at its timeout; what its commands kept by then is judged all the same.
        returncode: the agent's exit code; ``None`` when it was not started.
        cost_usd: what the run cost, as Claude Code reports it.
        turns: the turns it took.
        writes: every writing call, in order.
        calls: every call the agent made, in order, as ``tool: command or file``.
        denials: each call its fence denied.
        before: the board given; ``None`` when the agent was not started.
        after: the board the agent left; ``None`` when it left it as it was or was not started.
        kept: whether the agent's board is the one place-auto goes on with.
        refused: why a better board was not taken (a pad whose net changed); empty otherwise.
        result: the end of the agent's final answer.
        log: the last lines the agent wrote to stderr.
        seconds: wall time of the step.
    """

    ran: bool
    errors_before: int
    model: str
    finished: bool = False
    timed_out: bool = False
    returncode: int | None = None
    cost_usd: float | None = None
    turns: int | None = None
    writes: list[LlmWriteData] = []
    calls: list[str] = []
    denials: list[str] = []
    before: MoveScore | None = None
    after: MoveScore | None = None
    kept: bool = False
    refused: str = ""
    result: str = ""
    log: str = ""
    seconds: float = 0.0


def repair_brief(board: str, *, roles: str | None, rules: str) -> str:
    """The arms test's brief with the agent's own paths: the board copy, its roles file, the rules page."""
    return _BRIEF.format(
        board=board,
        roles="" if roles is None else f" --roles {roles}",
        roles_clause="" if roles is None else f", its roles file `{roles}`",
        rules=rules,
        budget=WRITE_BUDGET,
        ordinal=_ORDINALS[WRITE_BUDGET],
        proposals=PROPOSALS,
    )


def agent_rules() -> tuple[str, ...]:
    """The agent's permission rules: each board command as its own Bash rule, and Write under ``proposals/``."""
    verbs = (*READING_VERBS, *WRITING_VERBS)
    helps = ("Bash(kicad-skill --help)", "Bash(kicad-skill board --help)")
    return (*(f"Bash(kicad-skill board {verb} *)" for verb in verbs), *helps, f"Edit(./{PROPOSALS}/**)")


def _score(value: object) -> MoveScore | None:
    try:
        return MoveScore.model_validate(value) if value is not None else None
    except ValidationError:
        return None


def _write(envelope: dict[str, object]) -> LlmWriteData:
    raw = envelope.get("data")
    data = cast("dict[str, object]", raw) if isinstance(raw, dict) else {}
    raw_error = envelope.get("error")
    error = cast("dict[str, object]", raw_error) if isinstance(raw_error, dict) else {}
    answer = envelope.get("answer")
    return LlmWriteData(
        command=str(envelope.get("command")),
        answer=answer if isinstance(answer, str) else None,
        kept=data.get("kept") is True,
        before=_score(data.get("before")),
        after=_score(data.get("after")),
        error=f"{error.get('type')}: {error.get('message')}" if error else "",
    )


def journal_writes(text: str) -> list[LlmWriteData]:
    """Each writing command's verdict, in order, from the journal the commands appended to (one envelope a line)."""
    writes: list[LlmWriteData] = []
    for line in text.splitlines():
        try:
            envelope = json.loads(line)
        except ValueError:
            continue
        if isinstance(envelope, dict) and cast("dict[str, object]", envelope).get("command") in WRITING_COMMANDS:
            writes.append(_write(cast("dict[str, object]", envelope)))
    return writes


def _pad_nets(text: str) -> dict[str, str]:
    return {f"{fp.reference}.{pad.number}": pad.net for fp in read_board(text).footprints for pad in fp.pads}


def _rewired(before: str, after: str) -> list[str]:
    """The pads whose net differs between the two boards (a pad on one board only counts too)."""
    old, new = _pad_nets(before), _pad_nets(after)
    return sorted(pad for pad in old.keys() | new.keys() if old.get(pad) != new.get(pad))


def _kicad_skill_dir() -> Path:
    """The folder of the ``kicad-skill`` command beside this interpreter, which the agent's PATH starts with.

    Raises:
        ToolMissingError: the running interpreter's folder holds no ``kicad-skill`` command.
    """
    folder = Path(sys.executable).parent
    if shutil.which("kicad-skill", path=str(folder)) is None:
        raise ToolMissingError("kicad-skill", f"install kicad-skill so its command sits beside {sys.executable}")
    return folder


def llm_ready(request: LlmRepairRequest) -> None:
    """Refuse up front a step that could not run, so a long placement is not lost to a missing command.

    Raises:
        ToolMissingError: ``claude`` is not on ``PATH`` (when ``request.agent`` names no other program), or no
            ``kicad-skill`` command sits beside this interpreter.
    """
    if request.agent is None:
        find_tool("claude", remedy=CLAUDE_REMEDY)
    _kicad_skill_dir()


def _stage(folder: Path, pcb: Path, text: str, roles_file: str | None) -> Path:
    staged = stage_board(pcb, folder, text)
    if roles_file is not None:
        shutil.copyfile(roles_file, folder / ROLES_NAME)
    (folder / RULES_PAGE).write_text(placement_rules(), encoding="utf-8")
    (folder / PROPOSALS).mkdir()
    return staged


def _errors(staged: Path, roles_file: str | None) -> int:
    data = list_board_problems(staged, roles_file=roles_file).data
    return data.errors if isinstance(data, ProblemsData) else 0


def _necked(writes: Sequence[LlmWriteData], given: list[str]) -> list[str]:
    """The narrowed grounds of the last board a writing call kept, else those of the board given."""
    kept = [w.after for w in writes if w.kept and w.after is not None]
    return list(kept[-1].ground_necked) if kept else given


def repair_with_llm(pcb: Path, given: GivenBoard, *, request: LlmRepairRequest) -> tuple[LlmRepairData, str | None]:
    """Let the agent repair ``given`` (``pcb`` as place-auto would write it), and return its board when better.

    Args:
        pcb: the board file; its project files are copied beside the agent's copy.
        given: the board to repair, its grounds and its narrowed grounds.
        request: model, cost cap, timeout, the roles file and the agent program.

    Returns:
        What the step did, and the agent's board when it is better with the same pad nets, else ``None``.

    Raises:
        ToolMissingError: ``claude``, or ``kicad-skill`` beside this interpreter, is missing.
        ToolError: the agent could not start.
        KicadCliError, ReportError: a DRC could not run or be read.
    """
    started = time.monotonic()
    # The journal sits outside the agent's folder, where its Write cannot reach; only the commands append to it.
    with (
        tempfile.TemporaryDirectory(prefix="kicad_skill_llm_") as tmp,
        tempfile.TemporaryDirectory(prefix="kicad_skill_journal_") as journal_dir,
    ):
        folder = Path(tmp)
        journal = Path(journal_dir) / "journal.jsonl"
        staged = _stage(folder, pcb, given.text, request.roles_file)
        errors = _errors(staged, request.roles_file)
        if not errors:
            return LlmRepairData(ran=False, errors_before=0, model=request.model), None
        before = board_score(staged, given.text.encode("utf-8"), given.grounds, necked=given.necked)
        roles = None if request.roles_file is None else ROLES_NAME
        agent = AgentRequest(
            prompt=repair_brief(staged.name, roles=roles, rules=RULES_PAGE),
            workdir=folder,
            allowed=agent_rules(),
            model=request.model,
            max_usd=request.max_usd,
            timeout=request.timeout,
            path_dirs=(_kicad_skill_dir(),),
            environment=((JOURNAL_VARIABLE, str(journal)),),
        )
        run = run_agent(agent, command=request.agent)
        final = staged.read_text(encoding="utf-8")
        writes = journal_writes(journal.read_text(encoding="utf-8")) if journal.is_file() else []
    data = LlmRepairData(
        ran=True,
        errors_before=errors,
        model=request.model,
        finished=run.finished,
        timed_out=run.timed_out,
        returncode=run.returncode,
        cost_usd=run.cost_usd,
        turns=run.turns,
        writes=writes,
        calls=[f"{call.tool}: {call.target}" for call in run.calls],
        denials=list(run.denials),
        before=before,
        result=run.result[-RESULT_CHARS:],
        log=run.log,
    )
    if final == given.text:
        return data.model_copy(update={"seconds": round(time.monotonic() - started, 1)}), None
    after = board_score(pcb, final.encode("utf-8"), given.grounds, necked=_necked(writes, given.necked))
    rewired = _rewired(given.text, final)
    better = after.key() < before.key()
    update: dict[str, object] = {
        "after": after,
        "kept": better and not rewired,
        "refused": f"pad nets changed: {', '.join(rewired)}" if better and rewired else "",
        "seconds": round(time.monotonic() - started, 1),
    }
    return data.model_copy(update=update), final if better and not rewired else None
