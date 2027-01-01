"""The one write of a board every board command ends with, as its report tells it: written, or refused and why.

:func:`write_board` never raises for the guard's refusal. A command that ran the router, KiCad or the placer has a
report by then, so it puts the refused write and its reason beside that report (:attr:`BoardWrite.data`,
:attr:`BoardWrite.not_written`) and answers ``no``; one that did nothing worth a report answers with the refusal alone
(:meth:`BoardWrite.refusal`). Either way :attr:`BoardWrite.skipped` names each group of the user's own that lost
members to the write, which a command adds to its outcome.

Example:
    >>> loss = GroupLoss("mine", "g1", GroupLeft.EMPTY, tracks=2, vias=1, groups=0, others=0)
    >>> print(_group_entry(loss).what, "-", _group_entry(loss).reason)
    group mine - it no longer holds 2 tracks and 1 via it held before, and new copper is not put into it; it is \
empty, and KiCad drops an empty group when it saves the board
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from kicad_skill.adapters.kicad_files.guarded_write import WriteRefusedError
from kicad_skill.adapters.operations.results import Answer, Outcome, RefusedData, Skipped, WriteData, write_data
from kicad_skill.domain.pcb.user_groups import GroupLeft, GroupLoss

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence

    from kicad_skill.adapters.kicad_files.board_as_read import BoardAsRead
    from kicad_skill.domain.pcb.replaced_copper import ReplacedItem

__all__ = ["BoardWrite", "counted", "without_group_entries", "write_board"]

_GROUP: Final = "group "
_LEFT: Final[Mapping[GroupLeft, str]] = MappingProxyType(
    {
        GroupLeft.WITH_MEMBERS: "",
        GroupLeft.EMPTY: "; it is empty, and KiCad drops an empty group when it saves the board",
        GroupLeft.GONE: "; nothing was left in it, and the group is gone",
    }
)


@dataclass(frozen=True)
class BoardWrite:
    """What came of writing a board.

    Attributes:
        data: the write, or the refused one with its verdict and reason.
        lost: what the user's groups lost by it; nothing when it was refused.
    """

    data: WriteData
    lost: tuple[GroupLoss, ...] = ()

    @property
    def written(self) -> bool:
        """Whether the board was written."""
        return self.data.written

    @property
    def not_written(self) -> str:
        """Why the guard refused; ``""`` when the board was written."""
        return "" if self.written else self.data.reason

    @property
    def skipped(self) -> tuple[Skipped, ...]:
        """One entry for each group of the user's that lost members, naming how many."""
        return tuple(_group_entry(loss) for loss in self.lost)

    def refusal(self, command: str, skipped: tuple[Skipped, ...] = ()) -> Outcome:
        """The ``no`` of ``command`` when the refused write is all there is to report."""
        return Outcome(command=command, answer=Answer.NO, data=RefusedData(write=self.data), skipped=skipped)


def write_board(
    read: BoardAsRead,
    data: bytes,
    *,
    force: bool,
    replaced: Sequence[ReplacedItem] = (),
    redrawn: Callable[[str], bool] | None = None,
) -> BoardWrite:
    """Write ``data`` over the board ``read`` through the write guard, for the report of a command.

    The write is :meth:`~kicad_skill.adapters.kicad_files.board_as_read.BoardAsRead.write`, whose arguments the others
    are. ``redrawn`` tells the names of the groups this command keeps its own items in and draws anew
    (:mod:`~kicad_skill.domain.pcb.owned_groups`): what one of them no longer holds is no loss of the user's.

    Raises:
        BoardFileError: the board read or ``data`` holds a group of the user's and is not a whole board.
    """
    try:
        done = read.write(data, force=force, replaced=replaced)
    except WriteRefusedError as refused:
        return BoardWrite(write_data(refused.decision))
    lost = tuple(loss for loss in done.lost if redrawn is None or not redrawn(loss.name))
    return BoardWrite(write_data(done.decision, done.summary), lost)


def counted(count: int, thing: str) -> str:
    """``count`` of a ``thing``.

    Example:
        >>> counted(1, "via"), counted(2, "track")
        ('1 via', '2 tracks')
    """
    return f"{count} {thing}{'' if count == 1 else 's'}"


def _group_entry(loss: GroupLoss) -> Skipped:
    kinds = ((loss.tracks, "track"), (loss.vias, "via"), (loss.groups, "group"), (loss.others, "other item"))
    told = [counted(count, thing) for count, thing in kinds if count]
    held = " and ".join(filter(None, (", ".join(told[:-1]), told[-1])))
    reason = f"it no longer holds {held} it held before, and new copper is not put into it{_LEFT[loss.left]}"
    return Skipped(what=f"{_GROUP}{loss.name or loss.uuid}", reason=reason)


def without_group_entries(skipped: Iterable[Skipped]) -> tuple[Skipped, ...]:
    """``skipped`` of a run on a staged copy, for the command that writes the board itself and names its groups then."""
    return tuple(entry for entry in skipped if not entry.what.startswith(_GROUP))
