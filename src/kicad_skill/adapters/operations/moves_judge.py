"""Whether moves on a routed board made it better: the one verdict of every command that moves parts of one.

The board after the moves is compared with the board as it was (:class:`~kicad_skill.adapters.operations.board_score.
MoveScore`). That alone says little: the moved parts are routed again, so nearly every move would close some of their
open nets, or shorten tracks the new routing alone shortens as well, and count as better. So the board without the moves
is routed again too, the same parts and blocks in the same order on a copy, and the moves have to beat that board as
well: what is left of the gain is theirs. This holds on every board, a finished one too.

Every command that moves parts of a routed board goes through :func:`try_moves`, which routes the board, looks for what
refuses the result whatever it scores, and compares last: the comparison may route the unmoved board, which takes as
long as the first routing.

Commands that move no part (``board draw-routes``, ``board steer-routes``) compare with the board as it was alone.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

from kicad_skill.adapters.kicad_cli.runner import KicadCliError, ToolError
from kicad_skill.adapters.operations.board_score import MoveScore, not_better
from kicad_skill.adapters.operations.results import Skipped
from kicad_skill.adapters.operations.routed_moves import left_behind, route_anew
from kicad_skill.adapters.operations.routing_inputs import Keep
from kicad_skill.domain.check.report import ReportError
from kicad_skill.domain.pcb.block_moves import unmoved_board

if TYPE_CHECKING:
    from kicad_skill.adapters.operations.blocks_again import RoutedAgain
    from kicad_skill.adapters.operations.routed_moves import MovesRun, RoutedMoves
    from kicad_skill.domain.pcb.block_moves import MovedBoard

__all__ = ["MovesVerdict", "TriedMoves", "judge_moves", "try_moves"]


#: What a router run that failed on the board after the moves left undone; the run and its last line go in.
_FAILED = "the nets of the moved parts could not be routed again: {}"


class MovesVerdict(NamedTuple):
    """What the comparison says of moves whose result has no other fault.

    Attributes:
        why: why the result is not better; ``""`` when it is.
        unmoved: the score of the board without the moves, routed again the same way; ``None`` when it was not needed
            or could not be had.
        as_it_was: whether ``why`` compares with the board as it was alone, so the two scores say it themselves.
    """

    why: str
    unmoved: MoveScore | None = None
    as_it_was: bool = False


class TriedMoves(NamedTuple):
    """A board after its moves, routed again, and what keeps it from being written.

    Attributes:
        again: the board with its torn blocks routed again, before the nets that leave them were.
        routed: that board routed; ``None`` when a block could not be routed again, and nothing was scored.
        skipped: what was left as it was, for the outcome of the command, and a failed router run ``fault`` does not
            tell.
        lost: why the result is never written, ``keep=always`` or not: a block that could not be routed again or lost
            something; ``""`` for neither.
        fault: why it is written with ``keep=always`` only, whatever it scores: the router run after the moves
            failed, so the score is that of a board only partly routed, or a block routed again has a fault; ``""`` for
            neither.
        verdict: what the comparison says; ``None`` when it was not asked, since something else decides.
    """

    again: RoutedAgain
    routed: RoutedMoves | None
    skipped: tuple[Skipped, ...]
    lost: str = ""
    fault: str = ""
    verdict: MovesVerdict | None = None

    @property
    def not_written(self) -> str:
        """Why the result is not to be written; ``""`` for nothing, and for a moved part that does not fit."""
        return self.lost or self.fault or (self.verdict.why if self.verdict is not None else "")

    @property
    def unmoved(self) -> MoveScore | None:
        """The score of the board without the moves, where the comparison asked for it."""
        return None if self.verdict is None else self.verdict.unmoved


def try_moves(run: MovesRun, moved: MovedBoard, before: MoveScore, *, keep: Keep = Keep.BETTER) -> TriedMoves:
    """Route the board ``moved`` again and say what keeps it from being written, the comparison asked last.

    With ``keep=always`` only a loss does, so nothing is compared. A moved part that does not fit is not compared
    either: the caller names it, and decides before this whether such a board is routed at all.

    Args:
        run: the board as it was, and what it is routed again with.
        moved: the board after the moves, before it was routed.
        before: the score of the board as it was.
        keep: which result the caller writes.

    Raises:
        InputError: a block has to be routed again and two ground nets have no zone.
        KrtSourceError, ToolMissingError, KrtBuildError: the router could not be built.
        ToolError: the router could not start or ran past its timeout.
        KicadCliError, ReportError: a refill or the DRC could not run or be read.
    """
    again, routed, lost = route_anew(run, moved)
    if routed is None:
        return TriedMoves(again, None, left_behind(moved), lost=again.failed)
    tried = TriedMoves(again, routed, routed.skipped, lost=lost)
    if lost or keep is Keep.ALWAYS:
        return tried._replace(skipped=(*tried.skipped, *_failed_run(routed)))
    if fault := _FAILED.format(routed.failed) if routed.failed else again.faulty:
        return tried._replace(fault=fault)
    if moved.misfits:
        return tried
    return tried._replace(verdict=judge_moves(run, moved, before, routed.score))


def _failed_run(routed: RoutedMoves) -> tuple[Skipped, ...]:
    """The failed router run as an entry of ``skipped``, for a result whose ``not_written`` does not tell it."""
    return (Skipped(what="routing of the moved parts", reason=_FAILED.format(routed.failed)),) if routed.failed else ()


def judge_moves(run: MovesRun, moved: MovedBoard, before: MoveScore, after: MoveScore) -> MovesVerdict:
    """Whether the board after the moves ``moved`` is better.

    It has to beat the board as it was, and the board without the moves, routed again the same way; a result as good as
    either is not better. The second board is routed only when it decides, so a caller asks here last, when nothing else
    refuses the moves. When it cannot be routed the moves are not judged: they are refused with the reason, never
    compared with the board as it was alone.

    Args:
        run: the board as it was, and what it is routed again with.
        moved: the board after the moves, before it was routed; of a list applied in several calls, all of them as one.
        before: the score of the board as it was.
        after: the score of the board after the moves, routed again.

    Raises:
        InputError: a block has to be routed again and two ground nets have no zone.
        KrtSourceError, KrtBuildError: the router could not be built.
    """
    if why := not_better(before, after):
        return MovesVerdict(why, as_it_was=True)
    unmoved, failed = _unmoved_score(run, moved)
    if unmoved is None:
        return MovesVerdict(
            f"not judged: without the moves the board could not be routed again to compare with: {failed}"
        )
    if after.key() < unmoved.key():
        return MovesVerdict("", unmoved)
    return MovesVerdict(
        f"not better than the board without the moves, routed again the same way: {after.told()}; "
        f"without them {unmoved.told()}; as it was {before.told()}",
        unmoved,
    )


def _unmoved_score(run: MovesRun, moved: MovedBoard) -> tuple[MoveScore | None, str]:
    """The score of the board without the moves, routed again as the moved one was, or ``None`` and why there is none.

    A program that fails on this board alone is a reason too: the moved board was routed and checked, and its report is
    kept. A block of it routed again with a fault is no reason: the fault is in its score, as it would be on the board.
    """
    try:
        again, routed, lost = route_anew(run, unmoved_board(run.text, moved, run.roles.grounds))
    except (ToolError, KicadCliError, ReportError) as error:
        return None, str(error)
    if routed is None:
        return None, again.failed
    failed = routed.failed or lost
    return (None, failed) if failed else (routed.score, "")
