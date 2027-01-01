"""Route each schematic block of a board alone, judge it, and write the blocks that pass in one write.

1. Refused before anything runs: a board the write guard would not let go, what
   :mod:`~kicad_skill.adapters.operations.block_request` names, and two ground nets without a zone (``route all``
   could not pour them either).
2. Each block, by name, is routed on its cut-out of the board as it stands then and judged there and copied back
   (:mod:`~kicad_skill.adapters.operations.block_route`). A block with a fault stays on the board until step 4.
3. A throwaway copy of the full board that holds the copper of every routed block, one with a fault too, is finished
   as ``route all`` would with its default options: the nets that leave the blocks are routed, those of the blocks
   routed before the run too, and those with a pour, which any new track can cut; then the grounds are poured and
   repaired. Without a faulty block's copper the trial would also have to find a way through that block's unrouted
   parts, and what it fails to connect there would be held against the block's neighbours.

   * A leaving net that stays unconnected is a fault of every block routed in this run that has a pad on it: with
     several blocks around a net, which of them walled it in cannot be told from the result.
   * One that leaves a block routed before the run holds the whole write back when it connects without the new copper.
     A net that stays open there too is the board's own and is only told.
   * A ground pad still cut off its pour, or still joined by too few relief spokes, is a fault of the block that owns
     its part, unless the board had that fault before any block was routed and keeps it without the new copper too:
     such a pad is only told. So is a ground net that stays open while its zones hold no copper on any layer: there is
     no pour to judge its pads against.
   * A connection of any other poured net that the board had and the trial leaves open is a fault too, unless the trial
     without the new copper loses it as well: then it is only told. It is the fault of each block whose copper opened
     it, of the only block with new copper when just the trial opened it, and else it holds the write back.
     Connections are compared by the pads they join, never by how many are open. One the trial joins again is no
     fault; ``route all`` has to join it (:attr:`RouteBlocksData.nets_left_for_route_all`).
   * To tell what is so without the new copper the same trial is run on the board as it was. That costs as much as
     the first one, so it is run only when a net of a block routed before stays open, a ground fault the board had
     is left or a connection it had is gone, and once however often it is asked about. When it does not finish,
     nothing is excused.
   * On a part that is in no block of the run, or whose block has no copper to take off, such a fault holds the whole
     write back, and so does a DRC error the repair itself adds.
   * When a pass of the trial does not finish, nothing is known: that is a fault of every routed block with a leaving
     net, a ground pad or a connection it opened, and the nets leaving the blocks routed before hold the write back.
4. The blocks with a fault are taken off again, and what is left is refilled and checked once more. It may hold the
   ground faults the trial repaired (:attr:`RouteBlocksData.left_for_route_all`: ``route all`` repairs them again), may
   lack the connections the trial joined again, and has no other error the board did not have before. When step 3 held
   the write back and blocks came off, the board without them is tried once: what holds the write back is then what
   that trial finds, a ground fault on a part of a block that is kept too, and when it does not finish the first
   findings stand. No trial tells whether the kept blocks' own leaving nets still connect without the blocks taken
   off; the outcome says so. The board is written through the guard in one write, unless the file is no longer what was
   read at the start.

An old ground via, unlocked and in no block group, gives way to a block: it is no obstacle in step 2, and the board
that is written lacks those in the way of a block it holds (:attr:`RouteBlocksData.deleted_ground`). A block taken off
in step 4 leaves the vias in its way where they were.

``keep_partial`` writes a block that has a fault too, as it does for a route that left nets unconnected; the faults
stay in the report and the answer stays ``no``. A block without finished copper is never written: there is nothing to
write. What holds the whole write back in step 3 is written past as well, and stays in the report
(:attr:`RouteBlocksData.held_back`), since no block's faults tell of it. Only a block group KiCad saved broken is never
written: no later run could tell that block's copper.

A request that names blocks to ``remove`` takes those away instead
(:mod:`~kicad_skill.adapters.operations.remove_blocks`), one with ``clear_loose`` deletes the copper outside the block
groups (:mod:`~kicad_skill.adapters.operations.clear_loose`); both route nothing.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from enum import Enum
from functools import cached_property
from typing import TYPE_CHECKING

from pydantic import BaseModel

from kicad_skill.adapters.input_files import existing_file
from kicad_skill.adapters.kicad_files.board_as_read import BoardAsRead
from kicad_skill.adapters.kicad_files.guarded_write import check_write
from kicad_skill.adapters.operations.block_request import read_block_request, refuse_beside
from kicad_skill.adapters.operations.block_route import (
    NO_COPPER,
    RENETTED,
    BlockData,
    BlockFault,
    BlockPlan,
    BlockTools,
    FaultKind,
    FullBoard,
    block_margin,
    board_with_blocks,
    check_board,
    deleted_ground,
    error_counts,
    ground_faults_for_route_all,
    new_renetted,
    route_block,
    trial_route,
)
from kicad_skill.adapters.operations.board_write import write_board
from kicad_skill.adapters.operations.clear_loose import ClearedNet, clear_loose
from kicad_skill.adapters.operations.ground_repair import board_coolings, ground_pours
from kicad_skill.adapters.operations.remove_blocks import remove_blocks
from kicad_skill.adapters.operations.results import (
    Answer,
    Outcome,
    RefusedData,
    Skipped,
    WriteData,
    seconds_since,
    write_data,
)
from kicad_skill.adapters.operations.routing import KEEP_PARTIAL_HINT, drc_summary
from kicad_skill.adapters.operations.routing_results import DrcSummary
from kicad_skill.domain.pcb.block_judge import (
    GroundFaultKind,
    gained_errors,
    leaving_nets,
    open_nets,
    opened_links,
)
from kicad_skill.domain.pcb.board_groups import judged_groups, shown_name
from kicad_skill.domain.pcb.cooling import without_cooling
from kicad_skill.domain.pcb.geometry import read_board

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
    from pathlib import Path

    from kicad_skill.adapters.operations.block_request import BlockRequest
    from kicad_skill.adapters.operations.block_route import Trial
    from kicad_skill.adapters.operations.routing_inputs import RouteBlocksInput
    from kicad_skill.domain.pcb.block_judge import GroundFault
    from kicad_skill.domain.pcb.board_groups import BlockReading
    from kicad_skill.domain.pcb.net_islands import BoardPad


__all__ = ["COMMAND", "GroundLeft", "HeldBack", "HoldKind", "RouteBlocksData", "route_blocks"]

COMMAND = "board route-blocks"

#: What the trial says against a block whose ground pads keep a fault, by the fault.
_GROUND_SAYS = {
    GroundFaultKind.CUT_OFF: "cut off their pour after the trial ground repair",
    GroundFaultKind.STARVED: "with too few relief spokes after the trial ground repair",
}


#: What is said of a finding when the trial of the board as it was did not finish.
_NOT_KNOWN = "whether the new copper is the reason is not known, the trial without it did not finish"


class GroundLeft(BaseModel, frozen=True):
    """A ground pad of the written board whose fault ``route all`` repairs: the pad (``U2.4``) and what is wrong."""

    pad: str
    fault: GroundFaultKind


class HoldKind(str, Enum):
    """What the trial found that no block of the run can be held to."""

    GROUND_PAD = "ground_pad"
    REPAIR_ERROR = "repair_error"
    LEAVING_NET = "leaving_net"
    OPENED_NET = "opened_net"


class HeldBack(BaseModel, frozen=True):
    """One finding that keeps the whole board from being written without ``keep_partial``, as a kind and a sentence."""

    kind: HoldKind
    message: str


class RouteBlocksData(BaseModel, frozen=True):
    """What the run did.

    Attributes:
        board: the board.
        margin: how far each block's courtyards were grown, mm.
        blocks: every block the run took, by name.
        leaving: the nets the trial route had to connect, those of the blocks routed before the run too.
        drc: KiCad's DRC of the board with the blocks that are kept; of the board as it was when none is.
        write: the write, when one happened.
        not_written: which blocks were left off, or why the board was not written at all; ``""`` when every block
            with a net to route was written.
        refused: the write guard's refusal after the run, when the board was opened or edited meanwhile; else ``None``.
        held_back: what the trial found that no block of the run can be held to, on the board without the blocks
            taken off when there are any; also when the board was written.
        left_for_route_all: the ground faults of the written board that the trial repaired on its copy and ``route
            all`` still has to repair; ``drc`` counts the starved ones.
        nets_left_for_route_all: the nets open on the written board that ``route all`` joins: those of heat parts'
            tabs, which its cooling copper joins, and those whose pour the new copper cut and the trial joined again.
        deleted_ground: the old ground vias the written board lacks because they were in the way of a written block,
            by net; empty when nothing was written.
        seconds: wall time.
    """

    board: str
    margin: float
    blocks: list[BlockData]
    leaving: list[str]
    drc: DrcSummary
    write: WriteData | None = None
    not_written: str = ""
    refused: WriteData | None = None
    held_back: list[HeldBack] = []
    left_for_route_all: list[GroundLeft] = []
    nets_left_for_route_all: list[str] = []
    deleted_ground: list[ClearedNet] = []
    seconds: float = 0.0


@dataclass(frozen=True)
class _Routed:
    """The full board, the blocks whose copper it holds, and what is known of them.

    Attributes:
        board: the board.
        blocks: every block's report by name.
        kept: the blocks whose copper the board holds.
        leaving: the nets the trial route had to connect.
        grounds: the ground faults of the board that it did not have before any block was routed.
        repaired: the ground pads whose fault the trial repaired.
        held_back: what the trial found that no block can be held to.
        tab_nets: the nets of each block that a heat part's cooling copper joins.
        copper: the copper of each block, as the router wrote it.
        trial: the last trial of the board; ``None`` before the first.
        taken_off: the blocks whose copper the first trial still had and the board no longer holds.
        tried_again: whether the board without them was tried for what held the write back.
        told: what the trial says of the board as it was before the run.
        opens: the poured nets each block's copper took a connection from.
        opened: the poured nets the board lacks a connection of that it had before the run.
        rejoined: those the board tried last lacked one of, and lacked none of once that trial was done.
        excused: the poured nets that lack one after that trial, and without the new copper too.
    """

    board: FullBoard
    blocks: Mapping[str, BlockData]
    kept: tuple[str, ...]
    leaving: tuple[str, ...] = ()
    grounds: frozenset[GroundFault] = frozenset()
    repaired: frozenset[BoardPad] = frozenset()
    held_back: tuple[HeldBack, ...] = ()
    tab_nets: Mapping[str, tuple[str, ...]] = field(default_factory=dict[str, tuple[str, ...]])
    copper: Mapping[str, tuple[str, ...]] = field(default_factory=dict[str, tuple[str, ...]])
    trial: Trial | None = None
    taken_off: tuple[str, ...] = ()
    tried_again: bool = False
    told: tuple[Skipped, ...] = ()
    opens: Mapping[str, tuple[str, ...]] = field(default_factory=dict[str, tuple[str, ...]])
    opened: tuple[str, ...] = ()
    rejoined: frozenset[str] = frozenset()
    excused: frozenset[str] = frozenset()


@dataclass(frozen=True)
class _Before:
    """The board as it was before the run, which every trial with new copper is held against.

    Attributes:
        plan: the run's plan.
        full: the board.
        grounds: its ground faults, those the missing pour would show among them.
        earlier: the nets leaving each block routed before the run.
        leaving: the nets leaving those blocks and the ones with new copper.
        nets: the nets every trial of the run routes, so that only the copper differs between two of them.
    """

    plan: BlockPlan
    full: FullBoard
    grounds: frozenset[GroundFault]
    earlier: Mapping[str, Sequence[str]]
    leaving: tuple[str, ...]
    nets: tuple[str, ...]

    @cached_property
    def trial(self) -> Trial:
        """The trial without any new copper: run when it is first asked for, and once."""
        return trial_route(self.plan, self.full.text, self.nets)


@dataclass(frozen=True)
class _Judged:
    """A trial with new copper, held against the board before the run.

    Attributes:
        trial: the trial.
        left: the ground faults it left that are not excused.
        unsure: those of them the board had before, when the trial without the new copper did not finish.
        doubt: why it did not.
        walled: the nets of blocks routed before that hold the write back.
        told: what the board has without the new copper too.
        lost: the poured nets that lack a connection the board had and has without the new copper, each with the pads
            left apart.
        lost_doubt: why that is not known, when the trial without the new copper did not finish.
        excused: the poured nets that lack a connection without the new copper too, and no other.
        whole: the poured nets that lack none; empty when the trial did not finish.
    """

    trial: Trial
    left: frozenset[GroundFault]
    unsure: frozenset[GroundFault]
    doubt: str
    walled: tuple[HeldBack, ...]
    told: tuple[Skipped, ...]
    lost: Mapping[str, tuple[str, ...]]
    lost_doubt: str
    excused: frozenset[str]
    whole: frozenset[str]

    def doubts(self, faults: Iterable[GroundFault]) -> str:
        """What a sentence naming ``faults`` has to add when it is not known whether the new copper causes them."""
        return f"; {_NOT_KNOWN}: {self.doubt}" if self.unsure.intersection(faults) else ""

    def says_lost(self, nets: Iterable[str]) -> str:
        """The sentence that the new copper takes the board's connections of ``nets``, with the pads left apart."""
        named = [f"{net} ({', '.join(self.lost[net])})" if self.lost[net] else net for net in nets]
        doubt = f"; {_NOT_KNOWN}: {self.lost_doubt}" if self.lost_doubt else ""
        return f"opens connections the board had, and the trial does not join them again: {', '.join(named)}{doubt}"


def route_blocks(
    board: str | Path,
    args: RouteBlocksInput,
    *,
    tools: Callable[[], BlockTools],
    force: bool = False,
    keep_partial: bool = False,
) -> Outcome:
    """Route the blocks ``args`` names, or every block not routed yet, and write those that pass (module text).

    The answer is ``yes`` when every block taken was written without a fault and nothing is held back, else ``no``. With
    ``args.remove`` it is :func:`~kicad_skill.adapters.operations.remove_blocks.remove_blocks`' answer, with
    ``args.clear_loose`` :func:`~kicad_skill.adapters.operations.clear_loose.clear_loose`'s.

    Args:
        board: the ``.kicad_pcb``.
        args: the blocks, the margin and the files that name each part's block.
        tools: gives the router and KiCad; called only once the board is accepted, since it may build the router.
        force: overwrite a board with uncommitted changes (a ``.bak`` keeps them).
        keep_partial: write a block with a fault too, and a board something else holds back.

    Raises:
        InputError: a file is missing, or the board or the request is refused (module text, step 1).
        KrtSourceError, ToolMissingError, KrtBuildError: the router could not be built.
        KicadCliError, ReportError: a refill or the DRC could not run or be read.
        OSError: a temporary folder cannot be made or written.
    """
    refuse_beside(args, keep_partial=keep_partial)
    if args.clear_loose:
        return clear_loose(board, command=COMMAND, force=force)
    if args.remove:
        return remove_blocks(board, args.remove, command=COMMAND, force=force)
    started = time.monotonic()
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    decision = check_write(pcb, force=force)
    if not decision.allowed:
        return Outcome(command=COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(decision)))
    read = BoardAsRead(pcb)
    request = read_block_request(read.text, args)
    plan = _plan(pcb, request, block_margin(pcb, args.margin), tools)
    data, routed, may_write = _run(plan, request, keep_partial=keep_partial)
    regrouped: tuple[Skipped, ...] = ()
    if may_write:
        data, regrouped = _written(read, data, routed, force=force)
    passed = data.write is not None and not data.held_back and not any(block.faults for block in data.blocks)
    return Outcome(
        command=COMMAND,
        answer=Answer.YES if passed else Answer.NO,
        data=data.model_copy(update={"seconds": seconds_since(started)}),
        skipped=(
            *request.skipped,
            *routed.told,
            *_not_checked(plan, data),
            *_not_tried(plan, data, routed),
            *regrouped,
        ),
    )


# --- the plan --------------------------------------------------------------------------------


def _plan(pcb: Path, request: BlockRequest, margin: float, tools: Callable[[], BlockTools]) -> BlockPlan:
    coolings = board_coolings(pcb, request.board, request.roles.heat_sources)
    # before the router is built: this refuses a board
    pours = ground_pours(read_board(without_cooling(request.text, coolings)), request.nets.ground)
    return BlockPlan(
        pcb=pcb,
        board=request.board,
        parts={name: request.roles.members(name) for name in request.names},
        nets=request.nets,
        margin=margin,
        tools=tools(),
        pours=pours,
        coolings=coolings,
    )


# --- the run ---------------------------------------------------------------------------------


def _run(plan: BlockPlan, request: BlockRequest, *, keep_partial: bool) -> tuple[RouteBlocksData, _Routed, bool]:
    """Every block routed and judged: the report, the board it is about, and whether that board may be written."""
    before = check_board(plan, request.text)
    routed = _each_block(plan, request.names, before)
    if routed.kept:  # without a block's copper there is nothing a trial could judge
        was = _before(plan, request, before, routed.kept)
        routed = _tried(plan, routed, was)
        if not keep_partial:
            routed = _without_faulty(plan, routed, was)
    refusal = _board_refusal(before, routed, request.reading, keep_partial=keep_partial)
    data = RouteBlocksData(
        board=str(plan.pcb),
        margin=plan.margin,
        blocks=list(routed.blocks.values()),
        leaving=list(routed.leaving),
        drc=drc_summary(routed.board.report),
        not_written=refusal or _left_off(routed),
        held_back=list(routed.held_back),
        left_for_route_all=[] if refusal else _for_route_all(routed),
        nets_left_for_route_all=[] if refusal else _nets_for_route_all(routed),
    )
    return data, routed, bool(routed.kept) and not refusal


def _each_block(plan: BlockPlan, names: Sequence[str], before: FullBoard) -> _Routed:
    """Each block routed on the board that holds the blocks routed before it."""
    full, blocks, tab_nets = before, dict[str, BlockData](), dict[str, tuple[str, ...]]()
    opens, copper = dict[str, tuple[str, ...]](), dict[str, tuple[str, ...]]()
    for name in names:
        result = route_block(plan, name, full)
        blocks[name] = result.data
        if result.board is not None:
            opens[name] = tuple(opened_links(full.joints, result.board.joints))
            full = result.board
            tab_nets[name], copper[name] = result.tab_nets, result.copper
    return _Routed(
        board=full,
        blocks=blocks,
        kept=tuple(tab_nets),
        tab_nets=tab_nets,
        copper=copper,
        opens=opens,
        opened=_opened(before, full),
    )


def _opened(before: FullBoard, after: FullBoard) -> tuple[str, ...]:
    """The poured nets ``after`` lacks a connection of that ``before`` had."""
    return tuple(opened_links(before.joints, after.joints))


def _leaving(plan: BlockPlan, name: str) -> tuple[str, ...]:
    return tuple(leaving_nets(plan.board, plan.parts[name], plan.nets.ground))


def _before(plan: BlockPlan, request: BlockRequest, before: FullBoard, kept: Sequence[str]) -> _Before:
    held = (*(_leaving(plan, name) for name in kept), *request.earlier.values())
    leaving = {net for nets in held for net in nets}
    return _Before(
        plan=plan,
        full=before,
        grounds=ground_faults_for_route_all(plan, before),
        earlier=request.earlier,
        leaving=tuple(sorted(leaving)),
        nets=tuple(sorted(leaving.union(plan.poured_nets))),
    )


def _judged(was: _Before, text: str) -> _Judged:
    """The trial of the board ``text``, which has new copper, held against the board before the run."""
    trial = trial_route(was.plan, text, was.nets)
    old = trial.left & was.grounds
    excused = old & was.trial.left if old else old
    walled, told = _earlier_blocks(was, trial)
    doubt = was.trial.failure if old else ""
    apart = opened_links(was.full.joints, trial.joints)
    lost = opened_links(was.full.joints, trial.joints, without=was.trial.joints) if apart else {}
    lost_anyway = frozenset(apart) - set(lost)
    return _Judged(
        trial=trial,
        left=trial.left - excused,
        unsure=old if doubt else frozenset(),
        doubt=doubt,
        walled=walled,
        told=(*_excused(excused), *_unfilled(trial.unfilled), *_lost_anyway(lost_anyway), *told),
        lost=lost,
        lost_doubt=was.trial.failure if lost else "",
        excused=lost_anyway,
        whole=frozenset() if trial.failure else frozenset(was.plan.poured_nets) - set(apart),
    )


def _excused(faults: Iterable[GroundFault]) -> tuple[Skipped, ...]:
    reason = "the trial ground repair leaves it so without the new copper too"
    return tuple(Skipped(what=f"ground pad {name}", reason=reason) for name in _fault_names(faults))


def _lost_anyway(nets: Iterable[str]) -> tuple[Skipped, ...]:
    reason = "the trial opens them without the new copper too"
    return tuple(Skipped(what=f"connections of net {net}", reason=reason) for net in sorted(nets))


def _unfilled(grounds: Iterable[str]) -> tuple[Skipped, ...]:
    reason = "the net is open after the trial ground repair and its zones hold no copper to judge a pad against"
    return tuple(Skipped(what=f"ground pads of {net}", reason=reason) for net in grounds)


def _repaired(trial: Trial, made: Iterable[GroundFault]) -> frozenset[BoardPad]:
    """The pads of the faults ``made`` that ``trial`` left none on; none when it did not finish."""
    still = {fault.pad for fault in trial.left}
    return frozenset() if trial.failure else frozenset(fault.pad for fault in made if fault.pad not in still)


def _tried(plan: BlockPlan, routed: _Routed, was: _Before) -> _Routed:
    """``routed`` with what the trial says against each block and the board."""
    judged = _judged(was, routed.board.text)
    trial = judged.trial
    blocks = dict(routed.blocks)
    for name in routed.kept:
        held, opens = _leaving(plan, name), routed.opens[name]
        if trial.failure:
            found = _not_judged(plan, name, trial, held=held, opens=opens)
        else:
            opens = tuple(judged.lost) if len(routed.kept) == 1 else opens
            found = _trial_faults(plan, name, judged, held=held, opens=opens)
        blocks[name] = blocks[name].model_copy(update={"faults": [*blocks[name].faults, *found]})
    made = ground_faults_for_route_all(plan, routed.board)
    return replace(
        routed,
        blocks=blocks,
        leaving=was.leaving,
        grounds=made - was.grounds,
        repaired=_repaired(trial, made),
        held_back=_held_back(plan, judged, kept=routed.kept, answered=_answered(plan, routed, judged)),
        trial=trial,
        told=judged.told,
        rejoined=judged.whole.intersection(routed.opened),
        excused=judged.excused,
    )


def _answered(plan: BlockPlan, routed: _Routed, judged: _Judged) -> set[str]:
    """The open nets of the first trial that a fault of a block or a finding on a block routed before tells of."""
    held = {net for name in routed.kept for net in _leaving(plan, name)}
    opens = {net for nets in routed.opens.values() for net in nets}
    return held | opens | (set(judged.lost) if len(routed.kept) == 1 else set())


def _not_judged(
    plan: BlockPlan, name: str, trial: Trial, *, held: Sequence[str], opens: Sequence[str]
) -> list[BlockFault]:
    """The fault of a block of which a trial that did not finish leaves something open.

    That is its leaving nets ``held``, its ground pads, and the nets ``opens`` it took a connection from.
    """
    unknown: dict[FaultKind, str] = {}
    if held:
        unknown[FaultKind.LEAVING_NET] = "the nets leaving it"
    if any(pad.net in plan.nets.ground for ref in plan.parts[name] for pad in plan.board.footprint(ref).pads):
        unknown[FaultKind.GROUND_PAD] = "its ground pads"
    if opens:
        unknown[FaultKind.OPENED_NET] = f"the connections it opened ({', '.join(opens)})"
    if not unknown:
        return []
    first = FaultKind.GROUND_PAD if trial.in_repair else FaultKind.LEAVING_NET
    kind = first if first in unknown else next(iter(unknown))
    what = "ground repair" if trial.in_repair else "route"
    message = f"not judged, {' and '.join(unknown.values())}: the trial {what} did not finish: {trial.failure}"
    return [BlockFault(kind=kind, message=message)]


def _trial_faults(
    plan: BlockPlan, name: str, judged: _Judged, *, held: Sequence[str], opens: Sequence[str]
) -> list[BlockFault]:
    """What a finished trial says against the block ``name``.

    ``held`` are the nets leaving it, ``opens`` the nets it took a connection from; one of both is told once.
    """
    walled = [net for net in held if net in judged.trial.open]
    faults: list[BlockFault] = []
    if walled:
        message = f"not connected to the rest of the board in the trial route: {', '.join(walled)}"
        faults.append(BlockFault(kind=FaultKind.LEAVING_NET, message=message))
    for kind, says in _GROUND_SAYS.items():
        own = [f for f in judged.left if f.kind is kind and f.pad.reference in plan.parts[name]]
        if own:
            message = f"{says}: {', '.join(_pad_names(f.pad for f in own))}{judged.doubts(own)}"
            faults.append(BlockFault(kind=FaultKind.GROUND_PAD, message=message))
    if lost := [net for net in opens if net in judged.lost and net not in walled]:
        faults.append(BlockFault(kind=FaultKind.OPENED_NET, message=judged.says_lost(lost)))
    return faults


def _pad_names(pads: Iterable[BoardPad]) -> list[str]:
    return sorted(pad.name for pad in pads)


def _fault_names(faults: Iterable[GroundFault]) -> list[str]:
    return sorted(f"{fault.pad.name} ({fault.kind.value})" for fault in faults)


def _held_back(
    plan: BlockPlan,
    judged: _Judged,
    *,
    kept: Sequence[str] = (),
    off: Sequence[str] = (),
    answered: Collection[str] = (),
) -> tuple[HeldBack, ...]:
    """What the trial found that taking a block off does not answer.

    A ground fault on a part of the blocks ``kept`` is theirs, and so are the open nets ``answered``. ``off`` are the
    blocks taken off before this trial.
    """
    owned = {ref for name in kept for ref in plan.parts[name]}
    faults = [fault for fault in judged.left if fault.pad.reference not in owned]
    repair = (
        f"the trial ground repair of the board without {', '.join(map(shown_name, off))}"
        if off
        else "the trial ground repair"
    )
    held: list[HeldBack] = []
    if faults:
        where = "" if off else " on parts of no routed block"
        message = f"{repair} leaves faults{where}: {', '.join(_fault_names(faults))}{judged.doubts(faults)}"
        held.append(HeldBack(kind=HoldKind.GROUND_PAD, message=message))
    if judged.trial.repair_errors:
        message = f"{repair} causes DRC errors: {error_counts(judged.trial.repair_errors)}"
        held.append(HeldBack(kind=HoldKind.REPAIR_ERROR, message=message))
    if lost := [net for net in judged.lost if net not in answered]:
        held.append(HeldBack(kind=HoldKind.OPENED_NET, message=f"the new copper {judged.says_lost(lost)}"))
    return (*held, *judged.walled)


def _earlier_blocks(was: _Before, trial: Trial) -> tuple[tuple[HeldBack, ...], tuple[Skipped, ...]]:
    """What ``trial`` says of the blocks routed before the run: what holds the write back, and what is only told."""
    owners = {
        net: ", ".join(shown_name(block) for block, held in was.earlier.items() if net in held) for net in was.nets
    }
    at_stake = [net for net in was.nets if owners[net] and (trial.failure or net in trial.open)]
    if not at_stake:
        return (), ()
    named = {net: f"{net} (block {owners[net]})" for net in at_stake}
    if trial.failure:
        message = (
            f"not judged, the nets leaving the blocks routed before: {', '.join(named.values())}: "
            f"the trial did not finish: {trial.failure}"
        )
        return (HeldBack(kind=HoldKind.LEAVING_NET, message=message),), ()
    if was.trial.failure:
        open_now = ", ".join(named.values())
        message = f"not connected in the trial route: {open_now}; {_NOT_KNOWN}: {was.trial.failure}"
        return (HeldBack(kind=HoldKind.LEAVING_NET, message=message),), ()
    walled = [named[net] for net in at_stake if net not in was.trial.open]
    message = f"not connected in the trial route though it is without the new copper: {', '.join(walled)}"
    reason = "it stays open in a trial route of the board without the new blocks too"
    told = tuple(
        Skipped(what=f"net {net} of block {owners[net]}", reason=reason) for net in at_stake if net in was.trial.open
    )
    return ((HeldBack(kind=HoldKind.LEAVING_NET, message=message),) if walled else ()), told


def _without_faulty(plan: BlockPlan, routed: _Routed, was: _Before) -> _Routed:
    """``routed`` with every block that has a fault off the board again, and the board judged without them.

    The board is made anew from the one before the run, so that a ground via only a block taken off had in its way
    is there again.
    """
    faulty = [name for name in routed.kept if routed.blocks[name].faults]
    if not faulty:
        return routed
    left = tuple(name for name in routed.kept if name not in faulty)
    if not left:  # the board is the one the run began with, and nothing is written
        return replace(routed, board=was.full, kept=(), taken_off=tuple(faulty), grounds=frozenset(), opened=())
    board = board_with_blocks(plan, was.full.text, {name: routed.copper[name] for name in left})
    made = ground_faults_for_route_all(plan, board)
    grounds, opened = made - was.grounds, _opened(was.full, board)
    routed = replace(routed, board=board, kept=left, taken_off=tuple(faulty), grounds=grounds, opened=opened)
    return _tried_again(plan, routed, was, made) if routed.held_back else routed


def _tried_again(plan: BlockPlan, routed: _Routed, was: _Before, made: Iterable[GroundFault]) -> _Routed:
    """``routed`` with what holds the write back judged on its own board, the one to be written.

    The findings so far may be about the copper of the blocks taken off. ``made`` are the ground faults of the board.
    """
    off = ", ".join(map(shown_name, routed.taken_off))
    judged = _judged(was, routed.board.text)
    if failure := judged.trial.failure:
        says = f"; not judged again without {off}: that trial did not finish: {failure}"
        stands = (held.model_copy(update={"message": held.message + says}) for held in routed.held_back)
        return replace(routed, held_back=tuple(stands))
    return replace(
        routed,
        repaired=_repaired(judged.trial, made),
        trial=judged.trial,
        held_back=_held_back(plan, judged, off=routed.taken_off),
        tried_again=True,
        told=judged.told,
        rejoined=judged.whole.intersection(routed.opened),
        excused=judged.excused,
    )


# --- the write -------------------------------------------------------------------------------


def _board_refusal(before: FullBoard, routed: _Routed, reading: BlockReading, *, keep_partial: bool) -> str:
    """Why the board as it would be written may not be, whatever its blocks say, and the way on; ``""`` when it may."""
    if broken := judged_groups(routed.board.refilled.decode("utf-8"), reading).findings:
        return f"KiCad saved a broken block group: {broken[0].message}"
    if keep_partial:
        return ""
    if routed.held_back:
        return "; ".join([*(held.message for held in routed.held_back), KEEP_PARTIAL_HINT])
    said: list[str] = []
    if gained := gained_errors(before.others, routed.board.others):
        said.append(f"the board gains DRC errors: {error_counts(gained)}")
    if renetted := new_renetted(before, routed.board):
        said.append(f"{RENETTED}: {renetted}")
    if uncured := _pad_names({fault.pad for fault in routed.grounds if fault.pad not in routed.repaired}):
        said.append(f"the board gains ground faults the trial repair did not cure: {', '.join(uncured)}")
    if gone := [net for net in routed.opened if net not in routed.rejoined | routed.excused]:
        said.append(f"the board loses connections no trial joined again: {', '.join(gone)}")
    return "; ".join(said)


def _for_route_all(routed: _Routed) -> list[GroundLeft]:
    """The ground faults on the board that the trial repaired, by pad."""
    left = [fault for fault in routed.grounds if fault.pad in routed.repaired]
    return [GroundLeft(pad=f.pad.name, fault=f.kind) for f in sorted(left, key=lambda f: (f.pad.name, f.kind.value))]


def _nets_for_route_all(routed: _Routed) -> list[str]:
    """The nets open on the board that the last trial joined."""
    return sorted({*_tab_nets_open(routed), *(net for net in routed.opened if net in routed.rejoined)})


def _tab_nets_open(routed: _Routed) -> list[str]:
    """The nets of the kept blocks open on the board that a heat part's cooling copper joined in the trial."""
    if routed.trial is None or routed.trial.failure:
        return []
    tabs = {net for name in routed.kept for net in routed.tab_nets.get(name, ())} - set(routed.trial.open)
    return list(open_nets(routed.board.report, sorted(tabs)))


def _left_off(routed: _Routed) -> str:
    """Which blocks are not on the board that is written, and how to write them anyway; ``""`` for none."""
    off = [name for name, data in routed.blocks.items() if data.faults and name not in routed.kept]
    if off:
        copper = [name for name in off if not {fault.kind for fault in routed.blocks[name].faults} & NO_COPPER]
        return f"blocks with a fault: {', '.join(map(shown_name, off))}{f'; {KEEP_PARTIAL_HINT}' if copper else ''}"
    return "" if routed.kept else "no block has a net with two pads inside it"


def _written(
    read: BoardAsRead, data: RouteBlocksData, routed: _Routed, *, force: bool
) -> tuple[RouteBlocksData, tuple[Skipped, ...]]:
    """``data`` after the one write of the refilled board, its kept blocks marked as written, and what to tell of it.

    When the write guard refuses, because the board was opened in KiCad or is no longer as it was ``read``, nothing is
    written and the refusal stands beside what the run found. What there is to tell is which of the user's own groups
    lost ground vias.
    """
    done = write_board(read, routed.board.refilled, force=force)
    if not done.written:
        said = "; ".join(filter(None, (done.not_written, data.not_written)))
        refused = data.model_copy(
            update={
                "refused": done.data,
                "not_written": said,
                "left_for_route_all": [],  # nothing is on the board route all would get
                "nets_left_for_route_all": [],
            }
        )
        return refused, ()
    blocks = [block.model_copy(update={"written": block.name in routed.kept}) for block in data.blocks]
    deleted = deleted_ground(read.text, routed.board.text)
    written = data.model_copy(update={"blocks": blocks, "write": done.data, "deleted_ground": deleted})
    return written, done.skipped


def _not_checked(plan: BlockPlan, data: RouteBlocksData) -> tuple[Skipped, ...]:
    """The blocks with nothing to route, and the grounds when no block gave copper that could cut a pad off."""
    skipped = [
        Skipped(what=f"block {shown_name(block.name)}", reason="no net has two pads inside it")
        for block in data.blocks
        if not block.nets and not block.faults
    ]
    copper = [block for block in data.blocks if block.nets and not NO_COPPER & {fault.kind for fault in block.faults}]
    if plan.nets.ground and not copper:
        reason = "no block gave copper to judge them against"
        skipped.append(Skipped(what=f"ground pads of {', '.join(plan.nets.ground)}", reason=reason))
    return tuple(skipped)


def _not_tried(plan: BlockPlan, data: RouteBlocksData, routed: _Routed) -> tuple[Skipped, ...]:
    """That the leaving nets of the blocks written were not judged without the blocks taken off, and which may matter.

    A written block was tried beside the copper of the blocks taken off; without it a net the two share has to find a
    way through that block's bare parts.
    """
    if data.write is None or not routed.taken_off:
        return ()
    off = {pad.net for name in routed.taken_off for ref in plan.parts[name] for pad in plan.board.footprint(ref).pads}
    leaving = {net for name in routed.kept for net in _leaving(plan, name)}
    shared = sorted(leaving & off)
    nets = (
        f"nets of the written blocks with a pad in them: {', '.join(shared)}"
        if shared
        else "no net of the written blocks has a pad in them"
    )
    gone = ", ".join(map(shown_name, routed.taken_off))
    if routed.tried_again:
        reason = f"the board was tried without them only for what held the write back; {nets}"
        return (Skipped(what=f"nets leaving the written blocks, on the board without {gone}", reason=reason),)
    reason = f"the trial route had their copper on the board and is not run again; {nets}"
    return (Skipped(what=f"trial route of the board without {gone}", reason=reason),)
