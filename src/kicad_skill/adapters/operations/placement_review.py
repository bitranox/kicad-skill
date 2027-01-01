"""``board review-placement``: Claude Code, run headless, reviews a board's placement and leaves a proposal beside it.

The agent works on a copy of the board, staged with its project files, the roles file, the netlist and the placement
rules page in a folder of its own (:func:`~kicad_skill.adapters.operations.llm_runner.agent_workspace`); it never
learns where the board is. It reads the copy with ``board problems``, ``board area`` and ``board nearest-fit`` and
judges each list of part moves it proposes with ``board judge-moves``, which writes the copy only when the moves made
it better. Its brief passes the roles file and the netlist to ``board problems``, ``board area`` and ``board
judge-moves``, as the judge here reads them; ``board nearest-fit`` takes neither.
Its fence (:func:`agent_rules`): Bash only for those four commands and ``--help``, writes only under ``proposals/``.

What the agent says decides nothing. The change list is read from the journal the commands write, outside the
agent's reach (:func:`journal_calls`): every ``board judge-moves`` call on the copy that its judge kept, in order,
each with the moves it judged. A call on another file, a refused or failed one, and any change to the copy made
some other way do not count. That list is then judged again here, call by call, on a fresh copy of the board as
given, by the same judge (:func:`~kicad_skill.adapters.operations.board_judge.judge_board_moves`): the calls that
come out better again, up to the first that does not, are the proposal. Each such call made the board better than
the call before left it, so a list of one call or more is better than the board as given; with none, no proposal is
written and the answer is ``no``. Otherwise the proposal folder (:mod:`~kicad_skill.adapters.operations.proposal`)
is written beside the board and the answer is ``yes``. The board itself is never written: ``board apply-review``
writes it once the user has looked.

On an unrouted board the moved parts' reference labels are placed again before the judged board is stored, as
``board apply-moves`` places them on a routed one (a routed board's are placed by each judged call already). The
ground pour outlines a ``place-auto`` run drew stay as they were on an unrouted board, and ``route all`` pours a
ground as its outline is drawn, so the report names each ground whose ``place`` outline the proposal carries
unchanged; a routed board's judge traces them again.

A run stopped at its timeout or its cost cap is judged on what its journal holds by then, and the run data says
which stopped it (``timed_out``, ``stopped_at_cap``). A run that did not end normally (an error result, a non-zero
exit, its timeout or its cap) with no ``board judge-moves`` call in its journal is an error
(:class:`~kicad_skill.adapters.operations.llm_runner.AgentRunError`, naming its exit code, answer and stderr), never
a ``no``: a ``claude`` that is not logged in reviewed nothing. So is a run whose every ``board judge-moves`` call
ended in an error (user decision on failure-modes finding F3), naming how many and the first error: nothing was
judged. A run with a call that ran answers as ever; either way the data counts the calls that ended in an error
and gives the first one's error (``errored``, ``first_error``). Everything that can refuse the review is checked
before the agent starts: the board and its file name (one a report can hold), the roles file, the netlist,
``claude``, ``kicad-skill``, ``kicad-cli``, for a routed board the router build (provisioned, so the judge finds
it), and the proposal folder, created first so no second review of the board can take its name.
"""

from __future__ import annotations

import hashlib
import io
import shutil
import time
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from kicad_skill.adapters.input_files import existing_file
from kicad_skill.adapters.kicad_cli.runner import find_kicad_cli
from kicad_skill.adapters.kicad_files.text_files import read_text
from kicad_skill.adapters.krt.provision import provision
from kicad_skill.adapters.operations.block_guard import require_intact_groups
from kicad_skill.adapters.operations.board_judge import JudgeData, judge_board_moves
from kicad_skill.adapters.operations.board_moves import moves_request
from kicad_skill.adapters.operations.board_score import BoardKey, KeyTrail
from kicad_skill.adapters.operations.board_write import without_group_entries
from kicad_skill.adapters.operations.judge_journal import FirstKept, JudgeCalls, read_judge_calls, require_judged
from kicad_skill.adapters.operations.llm_runner import (
    PROPOSALS,
    TARGET_CHARS,
    AgentRunData,
    AgentSettings,
    JournalEnvelope,
    agent_ready,
    agent_workspace,
    board_argument,
    fence,
    iter_journal,
    review_with_llm,
    stage_side_files,
)
from kicad_skill.adapters.operations.place_auto import LabelData, LabelledBoard, label_run
from kicad_skill.adapters.operations.proposal import (
    MAX_CHANGE_CALLS,
    ChangeCall,
    ProposalReport,
    ReviewedBoard,
    changes_digest,
    check_board_name,
    project_files,
    write_proposal,
)
from kicad_skill.adapters.operations.proposal_files import InputFile, file_sha256, input_name, proposal_folder
from kicad_skill.adapters.operations.results import Answer, Outcome, Skipped, seconds_since
from kicad_skill.adapters.operations.routing import stage_board
from kicad_skill.adapters.operations.routing_inputs import MovesInput, RoleFilesInput
from kicad_skill.adapters.silk_rules import board_silk_limits
from kicad_skill.domain.pcb.geometry import BoardGeometry, read_board
from kicad_skill.domain.pcb.moves import labels_to_place
from kicad_skill.domain.pcb.placement_key import is_routed
from kicad_skill.domain.pcb.roles import given_roles_from_toml
from kicad_skill.domain.pcb.zones import remove_named
from kicad_skill.domain.routing.order import OrderRequest
from kicad_skill.domain.schematic.netlist import parse_netlist

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence
    from pathlib import Path

    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.adapters.operations.llm_config import LlmSettings
    from kicad_skill.adapters.operations.routing_inputs import ReviewPlacementInput
    from kicad_skill.domain.pcb.silk import SilkLimits

__all__ = [
    "JUDGE_COMMAND",
    "READING_VERBS",
    "JudgedCalls",
    "ReviewData",
    "ReviewInputs",
    "ReviewRequest",
    "SideFile",
    "agent_rules",
    "journal_calls",
    "judge_again",
    "labelled_board",
    "read_inputs",
    "review_brief",
    "review_placement",
    "review_request",
]

_COMMAND = "board review-placement"

#: No roles file and no netlist: the roles come from the board alone.
_NO_FILES = RoleFilesInput()

#: The agent's judging command, as its envelope names it.
JUDGE_COMMAND = "board judge-moves"

#: The board commands the agent may run besides its judge; each only reads the copy.
READING_VERBS = ("problems", "area", "nearest-fit")

_BRIEF = """You review the placement of a KiCad board with the `kicad-skill` command line. You work in the current \
folder, which holds everything you need; shell commands other than `kicad-skill board ...` and `--help` are blocked. \
The board is `{board}`, a copy made for you{roles_clause}. First read the placement rules in `{rules}`, in this \
folder. Then run `kicad-skill board problems {board_argument}{roles} --json`. Look at a place with `kicad-skill board \
area {board_argument} --x X --y Y{roles} --render PNG --json` and read the PNG; find free spots with `kicad-skill \
board nearest-fit`. To try a change, write a JSON list of part moves (`[{{"reference": "R1", "rotate": 90, "shift": \
[0, -4]}}]`) to a new file in `{proposals}/` and judge it with `kicad-skill board judge-moves {board_argument} --moves \
{proposals}/<file>.json{roles} --json`. To move a group as one piece, an entry names a block by the name `board \
area` gives each part's `block` (`{{"block": "mcu", "rotate": 90}}`) or lists its parts (`{{"parts": ["U1", "R3"], \
"shift": [0, -4]}}`): it turns about the centre of the box around all their courtyards, then shifts, each part's \
decoupling caps along; make room for it with moves of the parts in its way in the same list. \
A routed block moves with its tracks when an entry names it (`block`) or lists all its parts. A move of one part of a \
routed block routes that whole block again, which takes longer. The copy is written \
only when the moves make the placement better \
(`data.kept`, with `data.before` and `data.after`; on a routed board they must also beat the copy \
without them, routed again the same way: `data.moves.unmoved`), and the kept calls, in order, are what you \
propose. Keep going \
while you find moves that make it better; stop when you find none. The copy changes only through \
`kicad-skill board judge-moves`: change no file in any other way. Report every judged call (the file you sent and \
whether it was kept) and why you made it.
Write the JSON files you send, and nothing else, in `{proposals}/`."""


@dataclass(frozen=True)
class ReviewRequest:
    """How the review runs.

    Attributes:
        roles_file: a ``roles.toml`` naming the blocks, heat parts and connectors the board alone does not show.
        settings: how the agent runs: model, cost cap, timeout and agent program.
        netlist_file: the board's ``.net``, whose sheet paths name each part's block; passed to the board commands
            the agent runs that take one (problems, area, judge-moves; not nearest-fit) and to the judge here.
    """

    roles_file: str | None
    settings: AgentSettings = field(default_factory=AgentSettings)
    netlist_file: str | None = None

    @property
    def files(self) -> RoleFilesInput:
        """The roles file and the netlist the review reads."""
        return RoleFilesInput(roles=self.roles_file, netlist=self.netlist_file)


class ReviewData(BaseModel, frozen=True):
    """What the review did.

    Attributes:
        board: the board reviewed; it is never written.
        routed: whether it held a track or a via, so it was judged routed.
        model: the model the agent ran on.
        judged: the agent's ``board judge-moves`` calls on its copy.
        kept: those its judge kept.
        proposed: the calls of the proposal: the kept ones judged better again here, in order, up to the first that
            was not, at most :data:`~kicad_skill.adapters.operations.proposal.MAX_CHANGE_CALLS`.
        before: the board's key as given; ``None`` when no call was proposed.
        after: the key after the last proposed call; ``None`` when none was.
        cumulative: the key after each proposed call, in order.
        labels: the reference labels placed on an unrouted board's stored copy; ``None`` when none were placed.
        stale_outlines: ground nets whose ``place`` pour outline the proposal carries unchanged.
        proposal: the proposal folder; ``None`` when none was written.
        run: how the agent's run went: its calls, denials, cost, turns, and whether it was cut off.
        seconds: wall time.
        errored: how many of the ``judged`` calls ended in an error (their envelope carries one), so judged nothing.
        first_error: the first of those errors, ``<type>: <message>`` (cut to 1000 characters); ``None`` when none.
    """

    board: str
    routed: bool
    model: str
    judged: int
    kept: int
    proposed: int
    before: BoardKey | None
    after: BoardKey | None
    cumulative: list[BoardKey]
    labels: LabelData | None
    stale_outlines: list[str]
    proposal: str | None
    run: AgentRunData
    seconds: float
    errored: int
    first_error: str | None = Field(max_length=TARGET_CHARS)


def review_request(args: ReviewPlacementInput, *, llm: LlmSettings) -> ReviewRequest:
    """The request from the CLI's or the MCP tool's arguments; ``llm``'s cap applies unless ``args`` names one."""
    cap = llm.max_usd if args.llm_max_usd is None else args.llm_max_usd
    settings = AgentSettings(model=args.llm_model, max_usd=cap)
    return ReviewRequest(roles_file=args.roles, settings=settings, netlist_file=args.netlist)


def review_brief(board: str, *, roles: str | None, netlist: str | None, rules: str) -> str:
    """The agent's brief with its own paths: the board copy, its roles file and netlist, the rules page."""
    named = [f"its roles file `{roles}`"] if roles is not None else []
    named += [f"its netlist `{netlist}`"] if netlist is not None else []
    options = ("" if roles is None else f" --roles {roles}") + ("" if netlist is None else f" --netlist {netlist}")
    return _BRIEF.format(
        board=board,
        board_argument=board_argument(board),
        roles=options,
        roles_clause=f", with {' and '.join(named)}" if named else "",
        rules=rules,
        proposals=PROPOSALS,
    )


def agent_rules() -> tuple[str, ...]:
    """The agent's permission rules: a Bash rule per board command it may run, the board help, the runner's."""
    verbs = (*READING_VERBS, "judge-moves")
    return fence((*(f"Bash(kicad-skill board {verb} *)" for verb in verbs), "Bash(kicad-skill board --help)"))


def journal_calls(envelopes: Iterable[JournalEnvelope], copy: Path) -> JudgeCalls[ChangeCall]:
    """The ``board judge-moves`` calls on ``copy`` (a resolved path) among ``envelopes``, and those its judge kept.

    Read by the reviews' shared reader (:func:`~kicad_skill.adapters.operations.judge_journal.read_judge_calls`). A
    kept call answered yes with :class:`~kicad_skill.adapters.operations.board_judge.JudgeData` saying so. A refused
    call (its data a ``RefusedData``, or the report with ``kept`` false when the write was refused after the run), one
    that could not run and one whose data does not read as ``JudgeData`` are judged but not kept. A call
    whose data names another file, such as a board the agent wrote under ``proposals/``, is not counted at all. The
    first :data:`~kicad_skill.adapters.operations.proposal.MAX_CHANGE_CALLS` kept calls are held,
    each with the moves it judged, and every kept call is counted.
    """
    return read_judge_calls(
        envelopes,
        model=JudgeData,
        ours=lambda data: data.board == str(copy),
        kept=lambda data: ChangeCall(moves=tuple(data.requested)) if data.kept else None,
        policy=FirstKept[ChangeCall](limit=MAX_CHANGE_CALLS),
    )


@dataclass(frozen=True)
class ReviewInputs:
    """The board and the roles file as a review (or ``board apply-review``) read them once, every input hashed as read.

    Attributes:
        pcb: the board file.
        text: the board as read.
        board: ``text`` parsed, once for every reader of the review.
        roles: the roles file as read, its bytes with its name and sha256; ``None`` when none was given.
        order: the roles the judge reads, from the roles file and the netlist.
        inputs: the board, its project files that exist, the roles file and the netlist, each with its sha256.
        silk: the limits the board's labels are placed by, from its project file.
        netlist: the netlist as read, its bytes with its name and sha256; ``None`` when none was given.
    """

    pcb: Path
    text: str
    board: BoardGeometry
    roles: SideFile | None
    order: OrderRequest
    inputs: tuple[InputFile, ...]
    silk: SilkLimits
    netlist: SideFile | None = None

    @property
    def routed(self) -> bool:
        """Whether the board as read holds a track or a via."""
        return is_routed(self.board)

    @property
    def roles_name(self) -> str | None:
        """The roles file's name among ``inputs``; ``None`` when none was given."""
        return None if self.roles is None else self.roles.input.name

    @property
    def netlist_name(self) -> str | None:
        """The netlist's name among ``inputs``; ``None`` when none was given."""
        return None if self.netlist is None else self.netlist.input.name


@dataclass(frozen=True)
class JudgedCalls:
    """Calls judged again in order: those judged better, the key before them and after each, the parts moved, the board.

    Attributes:
        calls: the calls judged better, in order, up to the first that was not.
        trail: the key before the first call and after each call judged better; ``None`` when none was.
        moved: every part those calls moved, each once.
        text: the board after them.
        skipped: what judging the calls, the one not judged better included, did not check or left as it was.
    """

    calls: tuple[ChangeCall, ...] = ()
    trail: KeyTrail | None = None
    moved: tuple[str, ...] = ()
    text: str = ""
    skipped: tuple[Skipped, ...] = ()


@dataclass(frozen=True)
class _Review:
    """One review before its proposal is written: the agent's run, its calls, and their judging here."""

    run: AgentRunData
    calls: JudgeCalls[ChangeCall]
    judged: JudgedCalls
    routed: bool
    labels: LabelData | None
    stored: str


def _local_now() -> datetime:
    return datetime.now().astimezone()


def review_placement(
    board: str | Path,
    request: ReviewRequest,
    *,
    settings: KrtSettings,
    now: Callable[[], datetime] = _local_now,
) -> Outcome:
    """Let the agent review ``board``'s placement and write a proposal beside it when its moves make it better.

    Args:
        board: the board; it is read, never written.
        request: the roles file and how the agent runs.
        settings: the router build, which judges a routed board.
        now: the clock the proposal folder and the report are stamped with.

    Returns:
        ``yes`` with the proposal folder in ``data.proposal`` when a proposal was written, else ``no``.

    Raises:
        InputError: ``board``, the roles file or the netlist is missing or of the wrong kind, ``board``'s file name
            is one a report cannot hold, a block group of it is broken, or the proposal folder exists already or
            cannot be created.
        RolesFileError: the roles file is not TOML or names a role that does not exist.
        ToolMissingError: ``claude``, or ``kicad-skill`` beside this interpreter or in its scripts folder, is
            missing; or, for a routed board, a tool the router build needs.
        KicadCliError: kicad-cli is missing, or failed drawing the board or judging a routed one.
        KrtSourceError, KrtBuildError, ToolError, ReportError: the router could not be built or run.
        AgentRunError: the agent did not end normally (an error result, a non-zero exit, its timeout or cost cap)
            and journaled no ``board judge-moves`` call: a logged-out ``claude`` is an error, never a ``no``; or
            every ``board judge-moves`` call it journaled ended in an error, naming how many and the first error.
    """
    started = time.monotonic()
    given = read_inputs(board, request.files)
    check_board_name(given.pcb)
    unchecked = require_intact_groups(given.text, given.order.block_reading(given.board))
    agent_ready(request.settings)
    find_kicad_cli()
    if given.routed:
        provision(settings)
    created = now()
    folder = proposal_folder(given.pcb, created)
    try:
        review = _review(given, request, settings=settings)
        trail = review.judged.trail
        skipped = tuple(dict.fromkeys((*unchecked, *review.judged.skipped)))
        if not review.judged.calls or trail is None:
            shutil.rmtree(folder)
            data = _data(given, request, review, started=started)
            return Outcome(command=_COMMAND, answer=Answer.NO, data=data, skipped=skipped)
        written = _Written(folder, trail, tuple(_stale_outlines(review)))
        report = _report(given, review, written, model=request.settings.model, created=created)
        reviewed = ReviewedBoard(path=given.pcb, before=given.text, judged=review.stored)
        write_proposal(folder, report=report, changes=review.judged.calls, board=reviewed)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    data = _data(given, request, review, written=written, started=started)
    return Outcome(command=_COMMAND, answer=Answer.YES, data=data, skipped=skipped)


@dataclass(frozen=True)
class _Written:
    """A proposal as written: its folder, the keys of its calls, and the ground outlines its stored board carries
    as place-auto drew them (:func:`_stale_outlines`, read once for the report and the data)."""

    folder: Path
    trail: KeyTrail
    stale_outlines: tuple[str, ...]


def _report(
    given: ReviewInputs, review: _Review, written: _Written, *, model: str, created: datetime
) -> ProposalReport:
    """The proposal's ``report.json``."""
    return ProposalReport(
        board=given.pcb.name,
        inputs=given.inputs,
        routed=review.routed,
        before=written.trail.before,
        after=written.trail.after,
        cumulative=written.trail.cumulative,
        stale_outlines=written.stale_outlines,
        roles=given.roles_name,
        netlist=given.netlist_name,
        judged_sha256=hashlib.sha256(review.stored.encode("utf-8")).hexdigest(),
        changes_sha256=changes_digest(review.judged.calls),
        run=review.run,
        model=model,
        created=created,
    )


def read_inputs(board: str | Path, files: RoleFilesInput = _NO_FILES) -> ReviewInputs:
    """The board, its roles file and its netlist read once and checked, every input file hashed as it was read.

    Args:
        board: the board.
        files: its roles file and its netlist; none by default.

    Raises:
        InputError: the board, the roles file or the netlist is missing or of the wrong kind, or a silkscreen rule in
            the board's project file cannot be read.
        RolesFileError: the roles file does not read as roles.
    """
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    silk = board_silk_limits(pcb)
    content = pcb.read_bytes()
    inputs = [InputFile(name=pcb.name, sha256=hashlib.sha256(content).hexdigest())]
    inputs += [InputFile(name=p.name, sha256=file_sha256(p)) for p in project_files(pcb)]
    roles = _side_file(files.roles, pcb, suffix=".toml", role="roles file")
    netlist = _side_file(files.netlist, pcb, suffix=".net", role="netlist")
    order = OrderRequest(
        given=None if roles is None else given_roles_from_toml(_decoded(roles.content)),
        netlist=None if netlist is None else parse_netlist(_decoded(netlist.content)),
    )
    inputs += [side.input for side in (roles, netlist) if side is not None]
    text = _decoded(content)
    return ReviewInputs(pcb, text, read_board(text), roles, order, tuple(inputs), silk=silk, netlist=netlist)


@dataclass(frozen=True)
class SideFile:
    """A file read beside the board: its bytes, and its name and sha256 among the inputs."""

    content: bytes
    input: InputFile


def _side_file(path: str | None, pcb: Path, *, suffix: str, role: str) -> SideFile | None:
    """The file at ``path`` read once and hashed, named relative to the board's folder; ``None`` for no path.

    Raises:
        InputError: ``path`` is missing or does not end in ``suffix``.
    """
    if path is None:
        return None
    found = existing_file(path, suffixes=(suffix,), role=role)
    content = found.read_bytes()
    return SideFile(content, InputFile(name=input_name(found, pcb.parent), sha256=hashlib.sha256(content).hexdigest()))


def _decoded(content: bytes) -> str:
    """``content`` as every command reads a file: UTF-8, each line end read as ``\\n``."""
    return io.TextIOWrapper(io.BytesIO(content), encoding="utf-8").read()


def _review(given: ReviewInputs, request: ReviewRequest, *, settings: KrtSettings) -> _Review:
    """Run the agent, judge its kept calls again on a fresh copy, and place an unrouted board's moved labels.

    Raises:
        AgentRunError: the agent did not end normally and journaled no ``board judge-moves`` call on its copy, or
            every such call it journaled ended in an error.
    """
    run, calls = _run_agent(given, request)
    require_judged(run, calls, command=JUDGE_COMMAND)
    judged = judge_again(given, calls.kept, settings=settings)
    stored = labelled_board(judged, routed=given.routed, limits=given.silk)
    return _Review(run=run, calls=calls, judged=judged, routed=given.routed, labels=stored.labels, stored=stored.text)


def _run_agent(given: ReviewInputs, request: ReviewRequest) -> tuple[AgentRunData, JudgeCalls[ChangeCall]]:
    """Stage the copy, the roles file and the rules page, run the agent on them, and read its calls back.

    The journal is read as a stream while the workspace still holds it, so no list of every call is kept.
    """
    with agent_workspace() as workspace:
        staged = stage_board(given.pcb, workspace.folder, given.text)
        sides = stage_side_files(
            workspace,
            roles=None if given.roles is None else given.roles.content,
            netlist=None if given.netlist is None else given.netlist.content,
        )
        run = review_with_llm(
            workspace,
            prompt=review_brief(staged.name, roles=sides.roles, netlist=sides.netlist, rules=sides.rules),
            allowed=agent_rules(),
            settings=request.settings,
            commands=(),  # the judge's calls are streamed below, never held as a list
        )
        calls = journal_calls(iter_journal(workspace.journal, commands=(JUDGE_COMMAND,)), staged.resolve())
        return run.data, calls


def judge_again(given: ReviewInputs, calls: Sequence[ChangeCall], *, settings: KrtSettings) -> JudgedCalls:
    """Judge ``calls`` again in order on a fresh copy of the board as given, up to the first not judged better.

    Each call is judged by :func:`~kicad_skill.adapters.operations.board_judge.judge_board_moves` on the copy the
    call before left, with the roles ``given`` read; so every call returned was judged better than the board the
    call before it left, and fewer calls than ``calls`` means one was not judged better.

    Args:
        given: the board and the roles as read.
        calls: the calls, in order.
        settings: the router build, which judges a routed board.

    Raises:
        InputError: a move names a part the board lacks or cannot move.
        KrtSourceError, ToolMissingError, KrtBuildError, ToolError, KicadCliError, ReportError: a routed copy could
            not be routed or checked.
    """
    if not calls:
        return JudgedCalls(text=given.text)
    kept: list[ChangeCall] = []
    keys: list[BoardKey] = []
    before: BoardKey | None = None
    moved: dict[str, None] = {}
    told: dict[Skipped, None] = {}
    with agent_workspace() as workspace:
        staged = stage_board(given.pcb, workspace.folder, given.text)
        for call in calls:
            request = replace(moves_request(MovesInput(moves=call.moves)), order=given.order)
            judged = judge_board_moves(staged, request, settings=settings)
            data = judged.data
            told.update(dict.fromkeys(without_group_entries(judged.skipped)))
            if not isinstance(data, JudgeData) or not data.kept:
                break
            call_keys = _keys(data)
            before = call_keys.before if before is None else before
            keys.append(call_keys.after)
            kept.append(call)
            moved.update(dict.fromkeys(data.moved))
        text = read_text(staged)
    trail = None if before is None else KeyTrail(before, tuple(keys))
    return JudgedCalls(calls=tuple(kept), trail=trail, moved=tuple(moved), text=text, skipped=tuple(told))


def _keys(data: JudgeData) -> KeyTrail:
    """A kept call's key before and after: an unrouted copy's placement keys, a routed copy's routed ones."""
    if data.moves is not None and data.moves.after is not None:
        return KeyTrail(data.moves.before, (data.moves.after,))
    if data.before is None or data.after is None:
        raise ValueError(f"{JUDGE_COMMAND} kept a call without its keys")
    return KeyTrail(data.before, (data.after,))


def labelled_board(judged: JudgedCalls, *, routed: bool, limits: SilkLimits) -> LabelledBoard:
    """The judged board as it is stored, an unrouted one with its moved parts' labels placed again, and the label run.

    A routed board's labels were placed by each judged call (``board apply-moves`` places them), so it is stored as
    judged. With no call proposed nothing moved and the board is as given.

    Args:
        judged: the calls judged again and the board they left.
        routed: whether the board held a track or a via.
        limits: the limits the labels are placed by (the board's).
    """
    if routed or not judged.calls:
        return LabelledBoard(None, judged.text)
    return label_run(judged.text, limits=limits, refs=labels_to_place(judged.text, judged.moved))


def _stale_outlines(review: _Review) -> list[str]:
    """The ground nets whose ``place`` pour outline the stored unrouted board carries as place-auto drew it."""
    if review.routed:
        return []
    every = Counter(zone.net for zone in read_board(review.stored).zones)
    bare = Counter(zone.net for zone in read_board(remove_named(review.stored, ["place"])).zones)
    return sorted((every - bare).keys())


def _data(
    given: ReviewInputs, request: ReviewRequest, review: _Review, *, written: _Written | None = None, started: float
) -> ReviewData:
    """The review's data; without a proposal ``written`` no key, label or outline is reported."""
    trail = None if written is None else written.trail
    return ReviewData(
        board=str(given.pcb),
        routed=review.routed,
        model=request.settings.model,
        judged=review.calls.judged,
        kept=review.calls.kept_count,
        proposed=0 if written is None else len(review.judged.calls),
        before=None if trail is None else trail.before,
        after=None if trail is None else trail.after,
        cumulative=[] if trail is None else list(trail.cumulative),
        labels=None if written is None else review.labels,
        stale_outlines=[] if written is None else list(written.stale_outlines),
        proposal=None if written is None else str(written.folder),
        run=review.run,
        seconds=seconds_since(started),
        errored=review.calls.errored,
        first_error=review.calls.first_error,
    )
