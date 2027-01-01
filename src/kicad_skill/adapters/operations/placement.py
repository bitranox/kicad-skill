"""The footprint move operation the CLI and the MCP server share: turn or move one part, through the guard.

The edit itself is :func:`kicad_skill.domain.placement.move_footprint`, which rewrites only the numbers that place the
footprint. A move typically comes before re-routing the part's nets
(:func:`kicad_skill.adapters.operations.routing.route_board` with an undo, then a route), since the tracks that ended
on its pads stay where they were.

A part of a routed block is moved as ``board apply-moves`` moves a list of one
(:func:`~kicad_skill.adapters.operations.board_moves.move_and_judge`): the block and the nets that leave it are routed
again, and the board is written when it came out better. Only the part named moves, its decoupling caps stay, and it
ends where the same move puts a part outside the blocks. A block group without copper is no routed block: its parts
move as those in no block do.
"""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING

from pydantic import BaseModel

from kicad_skill.adapters.input_files import InputError, existing_file
from kicad_skill.adapters.kicad_files.board_as_read import BoardAsRead
from kicad_skill.adapters.kicad_files.guarded_write import check_write
from kicad_skill.adapters.kicad_files.text_files import project_text
from kicad_skill.adapters.krt.settings import KrtSettings
from kicad_skill.adapters.operations.block_guard import require_intact_groups, require_whole_blocks
from kicad_skill.adapters.operations.board_moves import MovesData, MovesRequest, move_and_judge
from kicad_skill.adapters.operations.board_texts import texts_note
from kicad_skill.adapters.operations.board_write import write_board
from kicad_skill.adapters.operations.results import Answer, Outcome, RefusedData, Skipped, WriteData, write_data
from kicad_skill.adapters.operations.route_order import order_request
from kicad_skill.adapters.operations.routed_moves import left_rings
from kicad_skill.adapters.operations.routing_inputs import RouteAgainInput
from kicad_skill.adapters.operations.routing_results import MoveData, PlacementData
from kicad_skill.domain.pcb.block_moves import touched_blocks, vias_under
from kicad_skill.domain.pcb.board_groups import shown_name
from kicad_skill.domain.pcb.keep_clear import hole_gaps, track_gaps
from kicad_skill.domain.pcb.kept_blocks import MovedBlocks
from kicad_skill.domain.pcb.moves import as_part_move
from kicad_skill.domain.placement import Placement, PlacementError, move_footprint
from kicad_skill.domain.routing.rules import RouteRules

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from kicad_skill.domain.placement import FootprintMove
    from kicad_skill.domain.write_guard import Decision

__all__ = ["BlockPartMoveData", "move_board_footprint"]

_COMMAND = "board move"


class BlockPartMoveData(BaseModel, frozen=True):
    """A part of a routed block moved, its block routed again and the result judged.

    Attributes:
        board: the ``.kicad_pcb``.
        reference: the part's reference designator.
        before: its placement before.
        after: the placement asked for, where the part stands when ``kept`` is true.
        pivot: the point it was turned about, in mm.
        about: ``centre`` (its courtyard's, or its outline's, centre) or ``origin`` (KiCad's own choice).
        moves: what ``board apply-moves`` reports of a list with this one move: the scores, the blocks routed again.
        kept: whether the board was written.
        not_written: why it was not, and how to have the place all the same where that is possible; ``""`` when it was.
        write: the board write, or the one the guard refused after the run; ``None`` when none was tried.
    """

    board: str
    reference: str
    before: PlacementData
    after: PlacementData
    pivot: list[float]
    about: str
    moves: MovesData
    kept: bool
    not_written: str
    write: WriteData | None


def _placement(placed: Placement) -> PlacementData:
    return PlacementData(x=placed.x, y=placed.y, angle=placed.angle)


def _refused(decision: Decision) -> Outcome:
    return Outcome(command=_COMMAND, answer=Answer.NO, data=RefusedData(write=write_data(decision)))


def _without_effect(reference: str, again: RouteAgainInput) -> tuple[Skipped, ...]:
    """An entry when the caller said how to route and judge a part that is in no routed block, which neither is."""
    if not (given := again.given()):
        return ()
    reason = f"without effect: {reference} is in no routed block, so nothing was routed again or judged"
    return (Skipped(what=", ".join(given), reason=reason),)


def _left_there(after: str, reference: str, project: str | None) -> tuple[Skipped, ...]:
    """What the moved part has left where it was, and what it has come to lie on, as ``board apply-moves`` names it."""
    rings = left_rings(after, [reference])
    near = vias_under(after, [reference], via_gap=track_gaps(project).copper, hole_gaps=hole_gaps(project))
    under = Counter(via.view.net for via in near)
    shown = shown_name(reference)
    reason = f"in or too near a pad or hole of {shown} now; board ground-vias lays the loose ones anew"
    vias = (
        Skipped(what=f"{count} via{'s' if count > 1 else ''} of net {shown_name(net)}", reason=reason)
        for net, count in under.items()
    )
    return (*rings, *vias)


def move_board_footprint(
    board: str | Path,
    *,
    move: FootprintMove,
    force: bool = False,
    again: RouteAgainInput | None = None,
    settings: Callable[[], KrtSettings] = KrtSettings,
) -> Outcome:
    """Carry out ``move`` (turn a footprint, then put its origin somewhere) on ``board`` and save it through the guard.

    For a part in no routed block the answer is ``yes`` once the board is written; the guard's refusal answers ``no``
    and leaves the board untouched. ``skipped`` then names the ring of a screw hole that stays at the old place and the
    ground vias the part lies on now. A part of a block group without copper moves, and stays in the group.

    A part of a routed block has the block routed again and then the nets that leave it, and the answer is that of
    ``board apply-moves`` for this one move: ``no`` for a result that is not better, too, with the board as it was.

    Args:
        board: the ``.kicad_pcb``.
        move: the part and where it goes.
        force: overwrite a board with uncommitted changes (a ``.bak`` keeps them).
        again: which result is written, and the files that name the part roles, for a part of a routed block. For any
            other part ``skipped`` names what of it was given.
        settings: gives the router build; asked only for a part of a routed block.

    Raises:
        InputError: ``board`` is not an existing ``.kicad_pcb``, or a block group of it is broken. For a part of a
            routed block also: it cannot be moved or stands there already, a file ``again`` names cannot be read, or
            two ground nets have no zone.
        PlacementError: a footprint in no routed block is missing, ambiguous, locked or holds an item the edit cannot
            place.
        BoardFileError, BoardGeometryError: the board cannot be read as a whole, so what the move leaves behind is not
            known; nothing is written.
        KrtSourceError, ToolMissingError, KrtBuildError, ToolError, KicadCliError, ReportError: a part of a routed block
            whose board could not be routed or checked.
    """
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    decision = check_write(pcb, force=force)
    if not decision.allowed:
        return _refused(decision)
    read, again = BoardAsRead(pcb), again or RouteAgainInput()
    text = read.text
    unchecked = require_intact_groups(text, None)
    touched = touched_blocks(text, [[move.reference]])
    if touched.carried or touched.again:
        return _moved_and_judged(read, move, again, settings=settings, force=force)
    moved = move_footprint(text, move.reference, to=move.to, rotate=move.rotate, about=move.about)
    unrouted = MovedBlocks(unrouted=frozenset(block.block for block in touched.unrouted))
    require_whole_blocks(text, moved.text, moved=unrouted)
    # all that is told of the new board is worked out before it is written, so an error in it leaves the file alone
    left = _left_there(moved.text, move.reference, project_text(pcb))
    note = texts_note(text)
    done = write_board(read, moved.text.encode("utf-8"), force=force)
    if not done.written:
        return done.refusal(_COMMAND)
    data = MoveData(
        board=str(pcb),
        reference=move.reference,
        before=_placement(moved.before),
        after=_placement(moved.after),
        pivot=list(moved.pivot),
        about=move.about.value,
        write=done.data,
        texts_note=note,
    )
    skipped = (*unchecked, *left, *_without_effect(move.reference, again), *done.skipped)
    return Outcome(command=_COMMAND, answer=Answer.YES, data=data, skipped=skipped)


def _moved_and_judged(
    read: BoardAsRead,
    move: FootprintMove,
    again: RouteAgainInput,
    *,
    settings: Callable[[], KrtSettings],
    force: bool,
) -> Outcome:
    """A part of a routed block moved as the one entry of a list ``board apply-moves`` is given.

    Raises:
        InputError: the part cannot be moved, or stands there already; else as ``move_and_judge``.
    """
    order = order_request(RouteRules(), roles_file=again.roles, netlist_file=again.netlist)
    try:
        entry, asked = as_part_move(read.text, move)
    except PlacementError as error:
        raise InputError(str(error)) from error
    request = MovesRequest(moves=(entry,), order=order, keep=again.keep)
    done = move_and_judge(read, request, settings=settings(), force=force)
    moves = done.told
    data = BlockPartMoveData(
        board=str(read.path),
        reference=move.reference,
        before=_placement(asked.before),
        after=_placement(asked.after),
        pivot=list(asked.pivot),
        about=move.about.value,
        moves=moves,
        kept=done.data.kept,
        not_written=moves.not_written,
        write=done.data.write,
    )
    return Outcome(command=_COMMAND, answer=done.answer, data=data, skipped=done.skipped)
