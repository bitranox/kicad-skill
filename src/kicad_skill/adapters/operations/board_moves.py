"""Apply a proposed list of part moves to a routed board and judge it: the board is kept only when it got better.

This is the instrument an LLM (or a person) works through when the fixed repairs leave a problem open: the proposal
says which parts, or which blocks of parts, to turn or shift; this applies it exactly
(:func:`~kicad_skill.domain.pcb.block_moves.move_on_board`: decoupling caps along, a block's parts named by the board's
roles, a routed block taken whole with its copper), refuses it when a moved part or a moved block's copper does not fit,
routes each routed block of which only some parts moved again on its cut-out
(:func:`~kicad_skill.adapters.operations.blocks_again.route_blocks_again`), then every moved part and every part of
such a block on a copy (:func:`~kicad_skill.adapters.operations.route_order.reroute_part`: their routing
deleted, the ground outlines traced anew for the new positions, the pours redrawn and repaired), and compares the
result with the board as it was by the same key place-auto ranks repairs by: unconnected items, DRC errors, ground
nets narrowed, cost. It has to beat the board without the moves too, routed again the same way
(:mod:`~kicad_skill.adapters.operations.moves_judge`). Only a better result is written (``keep=always`` writes it
regardless, for a look at it), with the reference labels of the moved parts, and of the parts whose labels they now
cover, placed again.
"""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass
from functools import reduce
from typing import TYPE_CHECKING, NamedTuple

from pydantic import BaseModel

from kicad_skill.adapters.input_files import (
    InputError,
    capped_json,
    existing_file,
    validated,
)
from kicad_skill.adapters.kicad_files.board_as_read import BoardAsRead
from kicad_skill.adapters.kicad_files.guarded_write import check_write
from kicad_skill.adapters.kicad_files.text_files import project_text, read_text
from kicad_skill.adapters.operations.block_guard import require_intact_groups
from kicad_skill.adapters.operations.block_route import BlockData, deleted_ground
from kicad_skill.adapters.operations.board_score import MoveScore, board_score
from kicad_skill.adapters.operations.board_texts import texts_note
from kicad_skill.adapters.operations.board_write import write_board
from kicad_skill.adapters.operations.clear_loose import ClearedNet
from kicad_skill.adapters.operations.moves_judge import try_moves
from kicad_skill.adapters.operations.place_auto import LabelData, LabelledBoard, label_run
from kicad_skill.adapters.operations.results import (
    Answer,
    Outcome,
    RefusedData,
    Skipped,
    WriteData,
    seconds_since,
    write_data,
)
from kicad_skill.adapters.operations.route_order import order_request
from kicad_skill.adapters.operations.routed_moves import MovesRun
from kicad_skill.adapters.operations.routing_inputs import (
    BlockMoveInput,
    Keep,
    MoveEntryInput,
    MovesInput,
    PartMoveInput,
)
from kicad_skill.adapters.silk_rules import board_silk_limits
from kicad_skill.domain.pcb.block_moves import MovedBoard, MoveRules, parts_moved, settled
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.keep_clear import hole_gaps, track_gaps
from kicad_skill.domain.pcb.laid_cooling import heat_parts
from kicad_skill.domain.pcb.moves import (
    BlockMove,
    PartMove,
    labels_to_place,
    nearest_fit,
)
from kicad_skill.domain.pcb.net_clearances import net_clearances
from kicad_skill.domain.pcb.placement_key import is_routed
from kicad_skill.domain.pcb.roles import decoupling_of
from kicad_skill.domain.placement import PlacementError, require_finite
from kicad_skill.domain.routing.rules import RouteRules

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence
    from pathlib import Path

    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.domain.pcb.roles import Roles
    from kicad_skill.domain.pcb.silk import SilkLimits
    from kicad_skill.domain.routing.order import OrderRequest

__all__ = [
    "FitData",
    "MovesData",
    "MovesRequest",
    "MovesResult",
    "applied_calls",
    "applied_moves",
    "apply_board_moves",
    "ground_given_way",
    "json_file",
    "move_and_judge",
    "move_entry",
    "moved_in_one_call",
    "moves_file",
    "moves_request",
    "nearest_board_fit",
    "place_moved_labels",
    "unfit",
]

_COMMAND = "board apply-moves"


class MovesData(BaseModel, frozen=True):
    """What the moves did.

    Attributes:
        board: the board judged.
        moved: every part moved, caps included, in the order the moves named them.
        misfits: moved parts that no longer fit (nothing was routed then).
        copper_misfits: what the tracks and vias of a moved routed block lie on where they may not, and which moved
            copper lies on a thermal via of a heat part that stays or a locked ground via, or nearer than the clearance
            of the two nets, one clause each (nothing was routed then).
        blocks: the routed blocks of which only some parts moved, by name, each routed again on its cut-out: what it
            came to, and whether it is on the written board.
        before: the board as it was.
        after: the board after the moves and the new routing; ``None`` when nothing was routed, or a block could not be
            routed again.
        unmoved: the board without the moves, its same parts and blocks routed again the same way: what the moves have
            to beat besides ``before``. ``None`` where it was not asked: moves no better than ``before``,
            ``keep=always``, or moves refused for something else; and where it could not be routed again.
        kept: whether the result was written.
        not_written: why it was not: parts or a block's tracks that do not fit, a block that could not be routed
            again or would not stay whole (whatever ``keep`` says), a router run that failed after the moves (with
            ``keep=always`` the outcome's ``skipped`` names it), a block routed again with a fault, a result no
            better than the board as it was or than ``unmoved``, an unmoved board that could not be routed again to
            compare with, or the guard's refusal after the run; ``""`` when it was written.
        deleted_ground: the ground vias deleted where the copper of a block, moved or routed again, or a pad of a moved
            part came to lie, by net; empty when nothing was written.
        labels: the reference labels placed again on the written board: the moved parts' and those a moved part
            now covers; ``None`` when nothing was written.
        write: the write, or the one the guard refused after the run; ``None`` when none was tried.
        texts_note: what to do about the texts ``board place-texts`` printed and about those of the board itself, which
            stay where they are and may be false now; empty when the board holds none or nothing was written.
        seconds: wall time.
    """

    board: str
    moved: list[str]
    misfits: list[str]
    copper_misfits: list[str] = []  # a review's journal of an earlier version has none
    blocks: list[BlockData] = []  # as copper_misfits
    before: MoveScore
    after: MoveScore | None
    unmoved: MoveScore | None = None  # as copper_misfits
    kept: bool
    not_written: str = ""  # as copper_misfits
    deleted_ground: list[ClearedNet] = []  # as copper_misfits
    labels: LabelData | None = None
    write: WriteData | None
    seconds: float
    texts_note: str = ""


@dataclass(frozen=True)
class MovesRequest:
    """The moves to try, the routing order they are routed with, and which result is written."""

    moves: tuple[PartMove | BlockMove, ...]
    order: OrderRequest
    keep: Keep = Keep.BETTER


#: The largest moves or routes file read, in bytes: room for what a request may hold, many times over.
_MAX_MOVES_FILE = 1 << 20


def moves_file(path: str | Path, *, roles: str | None, keep: Keep, netlist: str | None = None) -> MovesInput:
    """The moves a JSON file lists (``[{"reference": "R1", "rotate": 180, "shift": [0, -4]}, ...]``); an entry may
    move a block by its name (``{"block": "mcu", "rotate": 90}``) or a group of parts (``{"parts": ["U1", "R3"]}``).

    Raises:
        InputError: the file is missing, too large, not JSON, or a move is malformed (one ``field: reason`` per
            problem).
    """
    source, listed = json_file(path, role="moves file")
    return validated(MovesInput, {"moves": listed, "roles": roles, "netlist": netlist, "keep": keep}, source=source)


def json_file(path: str | Path, *, role: str) -> tuple[Path, object]:
    """The JSON a ``.json`` file holds, and the file.

    Raises:
        InputError: the file is missing, larger than 1 MiB, or not JSON.
    """
    return capped_json(path, role=role, max_bytes=_MAX_MOVES_FILE)


def moves_request(args: MovesInput) -> MovesRequest:
    """The request from the CLI's or the MCP tool's arguments, the roles file read when one is named.

    Raises:
        InputError: the roles file is not an existing ``.toml`` file, or a move moves nothing.
    """
    try:
        moves = tuple(_domain_move(move) for move in args.moves)
    except PlacementError as error:
        raise InputError(str(error)) from error
    order = order_request(RouteRules(), roles_file=args.roles, netlist_file=args.netlist)
    return MovesRequest(moves=moves, order=order, keep=args.keep)


def _domain_move(move: MoveEntryInput) -> PartMove | BlockMove:
    """The domain's move for one entry of a moves file.

    Raises:
        PlacementError: the move moves nothing.
    """
    if isinstance(move, PartMoveInput):
        return PartMove(move.reference, shift=move.shift, rotate=move.rotate, caps_along=move.caps_along)
    return BlockMove(
        block=move.block, parts=move.parts or (), shift=move.shift, rotate=move.rotate, caps_along=move.caps_along
    )


def move_entry(move: PartMove | BlockMove) -> MoveEntryInput:
    """``move`` as a moves file holds it: what a judged call reports it named, for a review's change list."""
    if isinstance(move, PartMove):
        return PartMoveInput(reference=move.reference, shift=move.shift, rotate=move.rotate, caps_along=move.caps_along)
    parts = move.parts or None
    return BlockMoveInput(
        block=move.block, parts=parts, shift=move.shift, rotate=move.rotate, caps_along=move.caps_along
    )


def apply_board_moves(
    board: str | Path, request: MovesRequest, *, settings: KrtSettings, force: bool = False
) -> Outcome:
    """Apply ``request.moves`` to the routed ``board``, route the moved parts again, and write the result if better.

    A routed block of which the moves take every part goes along with its copper, whole. One of which they take some
    is routed again on its cut-out, before the nets that leave it.

    The answer is ``yes`` when the result was written, ``no`` when a moved part or a moved block's copper does not fit,
    a block could not be routed again or would not stay whole, the result was not better, a router run failed or a block
    has a fault (all three written with ``keep=always``), or the write was refused. What better means
    says :func:`~kicad_skill.adapters.operations.moves_judge.judge_moves`.

    Raises:
        InputError: ``board`` is missing, a block group of it is broken, a move names a part the board lacks or
            cannot move, a block has to be routed again and two ground nets have no zone, or a silkscreen rule in the
            board's project file cannot be read.
        KrtSourceError, ToolMissingError, KrtBuildError: the router could not be built.
        ToolError: the router could not start or ran past its timeout.
        KicadCliError, ReportError: a refill or the DRC could not run or be read.
    """
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    decision = check_write(pcb, force=force)
    if not decision.allowed:
        return Outcome(command=_COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(decision)))
    done = move_and_judge(BoardAsRead(pcb), request, settings=settings, force=force)
    return Outcome(command=_COMMAND, answer=done.answer, data=done.told, skipped=done.skipped)


#: How a refusal ends that ``keep=always`` overrides.
_ALL_THE_SAME = "; keep always (--keep always) writes it all the same"


class MovesResult(NamedTuple):
    """What came of moves on a board, for the command that asked for them.

    Attributes:
        data: the report.
        skipped: what was left as it was.
        always: whether ``keep=always`` would have the board written that ``keep=better`` left as it was.
    """

    data: MovesData
    skipped: tuple[Skipped, ...]
    always: bool = False

    @property
    def told(self) -> MovesData:
        """The report for a command that has ``--keep always``: a refusal which that overrides names it."""
        if not self.always:
            return self.data
        return self.data.model_copy(update={"not_written": self.data.not_written + _ALL_THE_SAME})

    @property
    def answer(self) -> Answer:
        """``yes`` when the board was written."""
        return Answer.YES if self.data.kept else Answer.NO


def move_and_judge(read: BoardAsRead, request: MovesRequest, *, settings: KrtSettings, force: bool) -> MovesResult:
    """:func:`apply_board_moves` on a board already read, which the write guard already lets through.

    Raises:
        InputError, KrtSourceError, ToolMissingError, KrtBuildError, ToolError, KicadCliError, ReportError: as there.
    """
    started = time.monotonic()
    pcb, text = read.path, read.text
    limits = board_silk_limits(pcb)  # a rule that cannot be read is refused before anything runs
    geo = read_board(text)
    unchecked = require_intact_groups(text, request.order.block_reading(geo))
    roles = request.order.roles(geo)
    grounds = frozenset(roles.grounds)
    moved = applied_moves(text, request.moves, roles, project=project_text(pcb))
    before = board_score(pcb, text.encode("utf-8"), grounds, necked=[], roles=roles)
    data = MovesData(
        board=str(pcb),
        moved=list(moved.moved),
        misfits=list(moved.misfits),
        copper_misfits=[misfit.message for misfit in moved.copper_misfits],
        before=before,
        after=None,
        kept=False,
        write=None,
        seconds=0.0,
    )
    if why := unfit(data.misfits, data.copper_misfits):
        return MovesResult(_not_written(data, why, started=started), unchecked)
    run = MovesRun(pcb, text, roles, order=request.order, settings=settings)
    tried = try_moves(run, moved, before, keep=request.keep)
    again, routed, skipped = tried.again, tried.routed, (*unchecked, *tried.skipped)
    after = None if routed is None else routed.score
    data = data.model_copy(update={"blocks": list(again.blocks), "after": after, "unmoved": tried.unmoved})
    if routed is None or tried.not_written:
        told = _not_written(data, tried.not_written, started=started)
        return MovesResult(told, skipped, always=not tried.lost)
    # Labels touch only the Reference text, never copper or a part's place, so what was judged above is what is written.
    labelled = place_moved_labels(routed.text, moved.moved, limits=limits)
    done = write_board(read, labelled.text.encode("utf-8"), force=force)
    update = {
        "kept": done.written,
        "not_written": done.not_written,
        "blocks": [block.model_copy(update={"written": done.written}) for block in again.blocks],
        "deleted_ground": ground_given_way(moved, again.text) if done.written else [],
        "labels": labelled.labels if done.written else None,
        "write": done.data,
        "texts_note": texts_note(text) if done.written else "",
        "seconds": seconds_since(started),
    }
    return MovesResult(data.model_copy(update=update), (*skipped, *done.skipped))


def _not_written(data: MovesData, why: str, *, started: float) -> MovesData:
    """The report of a board no write was tried for."""
    return data.model_copy(update={"not_written": why, "seconds": seconds_since(started)})


def unfit(misfits: Sequence[str], copper: Sequence[str]) -> str:
    """Why a board is not routed on which moved parts, or a moved block's copper, do not fit; ``""`` when all do.

    Args:
        misfits: the moved parts that do not fit.
        copper: what the copper of a moved block lies on where it may not, one clause each; the first is told.
    """
    said = [f"moved parts that do not fit: {', '.join(misfits)}"] if misfits else []
    if copper:
        first, *more = copper
        said.append(f"moved copper that does not fit: {first}")
        said += [f"and {len(more)} more"] if more else []
    return "; ".join(said)


def ground_given_way(moved: MovedBoard, again: str) -> list[ClearedNet]:
    """The ground vias that gave way to what moved, and those the blocks routed on the board ``again`` took."""
    vias = Counter(via.view.net for via in moved.vias)
    vias.update({cleared.net: cleared.vias for cleared in deleted_ground(moved.text, again)})
    return [ClearedNet(net=net, tracks=0, vias=count) for net, count in sorted(vias.items())]


def applied_calls(done: Sequence[MovedBoard], *, project: str | None) -> MovedBoard:
    """What the calls ``done`` (at least one, each :func:`moved_in_one_call` on the board before) come to, as one.

    The ground vias in the way of what moved go here, and the copper of a carried block is judged here: where the last
    call left it.

    Args:
        done: the board after each call, in order.
        project: the text of the board's ``.kicad_pro``, for the gaps vias and moved copper keep; ``None`` without one.
    """
    joined = reduce(MovedBoard.followed_by, done)
    return settled(
        joined,
        via_gap=track_gaps(project).copper,
        clearances=net_clearances(project),
        hole_gaps=hole_gaps(project),
    )


def applied_moves(text: str, moves: Sequence[PartMove | BlockMove], roles: Roles, *, project: str | None) -> MovedBoard:
    """``moves`` applied to the board ``text`` in one call (:func:`moved_in_one_call`), the fit judged.

    Raises:
        InputError: a move names a part the board lacks or cannot move, or a block the roles do not name.
    """
    return applied_calls([moved_in_one_call(text, moves, roles, project=project)], project=project)


def moved_in_one_call(
    text: str, moves: Sequence[PartMove | BlockMove], roles: Roles, *, project: str | None, before: Collection[str] = ()
) -> MovedBoard:
    """``moves`` applied to the board ``text``, each part with its decoupling caps, each block by name with its parts,
    as ``roles`` (the board's) name them; the copper they leave behind is gone. :func:`applied_calls` finishes it.

    A routed block goes with its copper when each move that takes a part of it takes all of them. Otherwise its copper
    and its group are gone, and ``again`` names it for the caller to route.

    A heat part's cooling copper is taken off a routed board only: nothing lays it again on another one. The parts that
    have some on the board are heat parts whether ``roles`` name them or not.

    Args:
        text: the board.
        moves: the moves, in order.
        roles: the roles of the board before the moves.
        project: the text of the board's ``.kicad_pro``, for the gap a ground via keeps; ``None`` without one.
        before: the parts earlier calls moved, which only pass the place they stand at now.

    Raises:
        InputError: a move names a part the board lacks or cannot move, or a block the roles do not name (the message
            names the blocks they do).
    """
    caps = decoupling_of(roles)
    geo = read_board(text)
    rules = MoveRules(
        caps=caps,
        blocks=roles.blocks,
        overhang=roles.overhang,
        grounds=roles.grounds,
        via_gap=track_gaps(project).copper,
        heat=heat_parts(text, geo, roles.heat_sources) if is_routed(geo) else (),
        clearances=net_clearances(project),
        hole_gaps=hole_gaps(project),
    )
    try:
        return parts_moved(text, moves, rules, before=before)
    except PlacementError as error:
        raise InputError(str(error)) from error


def place_moved_labels(text: str, moved: tuple[str, ...], *, limits: SilkLimits) -> LabelledBoard:
    """The reference labels of the ``moved`` parts, and of the parts whose labels they now cover, placed again."""
    return label_run(text, limits=limits, refs=labels_to_place(text, moved))


class FitData(BaseModel, frozen=True):
    """The move that puts a part on the free spot nearest a target.

    Attributes:
        board: the board searched; it is not written.
        reference: the part.
        target: where its courtyard centre was wanted, mm.
        move: the move, in the shape :func:`apply_board_moves` takes, so it can be sent back as it is; ``None``
            when no spot on the board is free for it.
    """

    board: str
    reference: str
    target: tuple[float, float]
    move: PartMoveInput | None


def nearest_board_fit(board: str | Path, reference: str, target: tuple[float, float]) -> Outcome:
    """The move that puts ``reference`` on the free spot nearest ``target``; the board is not written.

    The part alone is fitted, at its own angle or a quarter turn; its caps go along when the move is applied, and
    :func:`apply_board_moves` judges the whole group again. The answer is yes when a free spot was found.

    Raises:
        InputError: ``board`` is missing, or ``reference`` is not on it.
        PlacementError: ``target`` is not finite.
    """
    require_finite(reference, *target)
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    try:
        move = nearest_fit(read_text(pcb), reference, target)
    except PlacementError as error:
        raise InputError(str(error)) from error
    shape = None if move is None else PartMoveInput(reference=move.reference, shift=move.shift, rotate=move.rotate)
    data = FitData(board=str(pcb), reference=reference, target=target, move=shape)
    return Outcome(command="board nearest-fit", answer=Answer.NO if move is None else Answer.YES, data=data)
