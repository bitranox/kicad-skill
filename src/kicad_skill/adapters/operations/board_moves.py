"""Apply a proposed list of part moves to a routed board and judge it: the board is kept only when it got better.

This is the instrument an LLM (or a person) works through when the fixed repairs leave a problem open: the proposal
says which parts, or which blocks of parts, to turn or shift; this applies it exactly (:func:`apply_moves`, decoupling
caps along, a block's parts named by the board's roles), refuses it
when a moved part no longer fits, routes every moved part again on a copy (:func:`reroute_part`: their routing
deleted, the ground outlines traced anew for the new positions, the pours redrawn and repaired), and compares the
result with the board as it was by the same key place-auto ranks repairs by: unconnected items, DRC errors, ground
nets narrowed, cost. Only a better result is written (``keep=always`` writes it regardless, for a look at it), with
the reference labels of the moved parts, and of the parts whose labels they now cover, placed again.
"""

from __future__ import annotations

import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from pydantic import BaseModel

from kicad_skill.adapters.input_files import (
    InputError,
    capped_json,
    existing_file,
    validated,
)
from kicad_skill.adapters.kicad_files.guarded_write import WriteRefusedError, check_write, guarded_write
from kicad_skill.adapters.kicad_files.text_files import read_text
from kicad_skill.adapters.krt.provision import provision
from kicad_skill.adapters.operations.board_score import MoveScore, board_score
from kicad_skill.adapters.operations.place_auto import LabelData, LabelledBoard, label_run, with_ground_outlines
from kicad_skill.adapters.operations.results import Answer, Outcome, RefusedData, WriteData, seconds_since, write_data
from kicad_skill.adapters.operations.route_order import PartReroute, order_request, reroute_part
from kicad_skill.adapters.operations.routing import stage_board
from kicad_skill.adapters.operations.routing_inputs import (
    BlockMoveInput,
    Keep,
    MoveEntryInput,
    MovesInput,
    PartMoveInput,
)
from kicad_skill.adapters.operations.routing_results import RouteData
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import (
    BlockMove,
    PartMove,
    apply_moves,
    decoupling_of,
    labels_to_place,
    nearest_fit,
)
from kicad_skill.domain.pcb.zones import remove_named
from kicad_skill.domain.placement import PlacementError
from kicad_skill.domain.routing.judge import traced_grounds
from kicad_skill.domain.routing.rules import RouteRules

if TYPE_CHECKING:
    from collections.abc import Sequence

    from kicad_skill.adapters.krt.settings import KrtSettings
    from kicad_skill.domain.pcb.moves import AppliedMoves
    from kicad_skill.domain.pcb.roles import Roles
    from kicad_skill.domain.routing.order import OrderRequest

__all__ = [
    "FitData",
    "MovesData",
    "MovesRequest",
    "RoutedMoves",
    "applied_moves",
    "apply_board_moves",
    "json_file",
    "move_entry",
    "moves_file",
    "moves_request",
    "nearest_board_fit",
    "place_moved_labels",
    "route_moved",
]

_COMMAND = "board apply-moves"


class MovesData(BaseModel, frozen=True):
    """What the moves did.

    Attributes:
        board: the board judged.
        moved: every part moved, caps included, in the order the moves named them.
        misfits: moved parts that no longer fit (nothing was routed then).
        before: the board as it was.
        after: the board after the moves and the new routing; ``None`` when nothing was routed.
        kept: whether the result was written.
        labels: the reference labels placed again on the written board: the moved parts' and those a moved part
            now covers; ``None`` when nothing was written.
        write: the write, when one happened.
        seconds: wall time.
    """

    board: str
    moved: list[str]
    misfits: list[str]
    before: MoveScore
    after: MoveScore | None
    kept: bool
    labels: LabelData | None = None
    write: WriteData | None
    seconds: float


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

    The answer is ``yes`` when the result was written, ``no`` when a moved part does not fit, the result was not
    better (nothing written), or the write was refused.

    Raises:
        InputError: ``board`` is missing, or a move names a part the board lacks or cannot move.
        KrtSourceError, ToolMissingError, KrtBuildError: the router could not be built.
        ToolError: the router could not start or ran past its timeout.
        KicadCliError, ReportError: a refill or the DRC could not run or be read.
    """
    started = time.monotonic()
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    decision = check_write(pcb, force=force)
    if not decision.allowed:
        return Outcome(command=_COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(decision)))
    text = read_text(pcb)
    geo = read_board(text)
    roles = request.order.roles(geo)
    grounds = frozenset(roles.grounds)
    applied = applied_moves(text, request.moves, roles)
    before = board_score(pcb, text.encode("utf-8"), grounds, necked=[], roles=roles)
    data = MovesData(
        board=str(pcb),
        moved=list(applied.moved),
        misfits=list(applied.misfits),
        before=before,
        after=None,
        kept=False,
        write=None,
        seconds=0.0,
    )
    if applied.misfits:
        return Outcome(
            command=_COMMAND, answer=Answer.NO, data=data.model_copy(update={"seconds": seconds_since(started)})
        )
    after, routed = route_moved(pcb, applied, roles, order=request.order, settings=settings)
    keep = request.keep is Keep.ALWAYS or after.key() < before.key()
    data = data.model_copy(update={"after": after})
    if not keep:
        return Outcome(
            command=_COMMAND, answer=Answer.NO, data=data.model_copy(update={"seconds": seconds_since(started)})
        )
    # Labels touch only the Reference text, never copper, so the board judged above is the board written.
    labelled = place_moved_labels(settings, routed.decode("utf-8"), applied.moved)
    try:
        done = guarded_write(pcb, labelled.text.encode("utf-8"), force=force)
    except WriteRefusedError as refused:
        return Outcome(command=_COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(refused.decision)))
    update = {
        "kept": True,
        "labels": labelled.labels,
        "write": write_data(done.decision, done.summary),
        "seconds": seconds_since(started),
    }
    return Outcome(command=_COMMAND, answer=Answer.YES, data=data.model_copy(update=update))


def applied_moves(text: str, moves: Sequence[PartMove | BlockMove], roles: Roles) -> AppliedMoves:
    """``moves`` applied to the board ``text``, each part with its decoupling caps, each block by name with its parts,
    and the fit judged, as ``roles`` (the board's) name them (:func:`~kicad_skill.domain.pcb.moves.apply_moves`).

    Raises:
        InputError: a move names a part the board lacks or cannot move, or a block the roles do not name (the message
            names the blocks they do).
    """
    try:
        return apply_moves(text, moves, caps=decoupling_of(roles), blocks=roles.blocks, overhang=roles.overhang)
    except PlacementError as error:
        raise InputError(str(error)) from error


class RoutedMoves(NamedTuple):
    """A board whose moved parts were routed again: its score as the board file would hold it, and its bytes."""

    score: MoveScore
    content: bytes


def route_moved(
    pcb: Path, applied: AppliedMoves, roles: Roles, *, order: OrderRequest, settings: KrtSettings
) -> RoutedMoves:
    """Route every part ``applied`` moved again on a copy of its board, and judge the result: its score and bytes.

    The moved parts' routing is deleted, the ground outlines are traced anew for the new positions, and the pours are
    redrawn and repaired (:func:`reroute_part`); the board is scored as ``pcb`` would hold it (:func:`board_score`).
    Nothing here checks that the moved parts fit: the caller decides whether a board with a misfit is routed.

    Args:
        pcb: the board file; its project files are staged beside the copy.
        applied: the board after the moves, and every part they moved (at least one).
        roles: the roles of the board before the moves, which name its ground nets.
        order: the routing order, its rules and the caller's roles.
        settings: the router build.

    Raises:
        KrtSourceError, ToolMissingError, KrtBuildError: the router could not be built.
        ToolError: the router could not start or ran past its timeout.
        KicadCliError, ReportError: a refill or the DRC could not run or be read.
    """
    grounds = frozenset(roles.grounds)
    # Traced from the moved board with its old outlines taken off: a ground whose `place` outline is still there
    # counts as zoned and would not be traced again, leaving it with no zone once that outline is removed.
    stripped = remove_named(applied.text, ["place"])
    poured, _ = with_ground_outlines(stripped, traced_grounds(read_board(stripped), roles), grounds)
    first, *rest = applied.moved
    again = PartReroute(first, order, force=True, keep_partial=True, along=tuple(rest))
    with tempfile.TemporaryDirectory(prefix="kicad_skill_moves_") as tmp:
        staged = stage_board(pcb, Path(tmp), poured)
        outcome = reroute_part(staged, again, settings=settings)
        routed = staged.read_bytes()
    report = outcome.data.order if isinstance(outcome.data, RouteData) else None
    necked = list(report.ground_necked) if report is not None else []
    after = board_score(pcb, routed, grounds, necked=necked, roles=roles)
    return RoutedMoves(after, routed)


def place_moved_labels(settings: KrtSettings, text: str, moved: tuple[str, ...]) -> LabelledBoard:
    """The reference labels of the ``moved`` parts, and of the parts whose labels they now cover, placed again."""
    return label_run(provision(settings).installation, text, refs=labels_to_place(text, moved))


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
    """
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    try:
        move = nearest_fit(read_text(pcb), reference, target)
    except PlacementError as error:
        raise InputError(str(error)) from error
    shape = None if move is None else PartMoveInput(reference=move.reference, shift=move.shift, rotate=move.rotate)
    data = FitData(board=str(pcb), reference=reference, target=target, move=shape)
    return Outcome(command="board nearest-fit", answer=Answer.NO if move is None else Answer.YES, data=data)
