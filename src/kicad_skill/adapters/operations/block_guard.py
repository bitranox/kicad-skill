"""The guard every board command calls before it starts: a board whose block groups are broken is refused.

A routed block is a KiCad group with its parts and its copper (:mod:`~kicad_skill.domain.pcb.board_groups`). A command
that moves parts or writes copper on a board where such a group is broken could take the wrong copper for the block's,
or lose some of it, so :func:`require_intact_groups` refuses the board first. What it refuses, and the way out:

* a group inside a block group: the tracks in the inner one are in no list of the block's. Ungrouping it in KiCad is
  the only way, so :func:`refuse_nested` refuses it for ``--remove`` and ``--clear-loose`` too;
* a group named only ``block:``. It names no block, so ``--remove`` cannot take it away; ungrouping it in KiCad leaves
  its copper loose, which ``--clear-loose`` deletes;
* any other finding: ``--remove`` takes the block's group away with its copper.

Whether a group holds exactly the parts of its block can only be told where each part's block is known: from a netlist,
or from a reading that names a block for every part the groups hold. Elsewhere a :class:`Skipped` entry says that it was
not checked. After a command has made its board, :func:`blocks_not_whole` says what the blocks lost
(:mod:`~kicad_skill.domain.pcb.kept_blocks`), which keeps the board from being written. A command that started no router
and no KiCad has no report to keep, so it refuses with the same words (:func:`require_whole_blocks`; for the way out of
a broken block, :func:`require_no_new_losses`).

Example:
    >>> set(_REFUSED_AS) == set(GroupFindingKind), set(_REFUSED_AS.values()) == set(_ORDER)
    (True, True)
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.operations.results import Skipped
from kicad_skill.domain.pcb.board_groups import GroupFindingKind, judged_groups, may_hold_block_groups, shown_name
from kicad_skill.domain.pcb.kept_blocks import kept_blocks

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping, Sequence

    from kicad_skill.domain.pcb.board_groups import BlockReading, GroupFinding
    from kicad_skill.domain.pcb.kept_blocks import BlockLoss, MovedBlocks
    from kicad_skill.domain.pcb.replaced_copper import ReplacedItem

__all__ = [
    "blocks_not_whole",
    "refuse_nested",
    "require_intact_groups",
    "require_no_new_losses",
    "require_whole_blocks",
]


@dataclass(frozen=True)
class _Refusal:
    """How findings that share one way out are refused.

    Attributes:
        names: what the refusal says of one finding.
        between: what stands between two of them.
        says: the refusal, ``{found}`` standing for all of them.
    """

    names: Callable[[GroupFinding], str]
    between: str
    says: str

    def message(self, findings: Sequence[GroupFinding]) -> str:
        """The refusal of ``findings``."""
        return self.says.format(found=self.between.join(self.names(finding) for finding in findings))


def _holding(finding: GroupFinding) -> str:
    inner = "; ".join(
        f"{f'group {shown_name(group.name)}' if group.name else 'an unnamed group'} ({group.uuid})"
        for group in finding.others
    )
    return f"group block:{shown_name(finding.block)} ({finding.group_uuid}) holds {inner}"


_GROUP_INSIDE: Final = _Refusal(
    names=_holding,
    between="; ",
    says="{found}; which tracks belong to the block cannot be told then: ungroup the inner group in KiCad, save the "
    "board and run the command again",
)
_WITHOUT_NAME: Final = _Refusal(
    names=lambda finding: finding.group_uuid,
    between=", ",
    says="a group named only block: ({found}) names no block; ungroup it in KiCad and save the board; tracks and vias "
    "it held are then deleted by route-blocks --clear-loose",
)
_BROKEN: Final = _Refusal(
    names=lambda finding: finding.message,
    between="; ",
    says="broken block groups: {found}; route-blocks --remove BLOCK takes a block's group and copper away",
)
#: In this order, one refusal at a time: the first two bar the way out the last one names.
_ORDER: Final = (_GROUP_INSIDE, _WITHOUT_NAME, _BROKEN)

_REFUSED_AS: Final[Mapping[GroupFindingKind, _Refusal]] = MappingProxyType(
    {
        GroupFindingKind.GROUP_IN_GROUP: _GROUP_INSIDE,
        GroupFindingKind.GROUP_WITHOUT_NAME: _WITHOUT_NAME,
        GroupFindingKind.MEMBER_NAMES_NOTHING: _BROKEN,
        GroupFindingKind.MEMBER_IN_ANOTHER_GROUP: _BROKEN,
        GroupFindingKind.TWO_GROUPS_FOR_BLOCK: _BROKEN,
        GroupFindingKind.FOOTPRINT_OUTSIDE_BLOCK: _BROKEN,
        GroupFindingKind.BLOCK_FOOTPRINT_MISSING: _BROKEN,
        GroupFindingKind.GROUP_NAMES_NO_BLOCK: _BROKEN,
    }
)

_NOT_CHECKED = Skipped(
    what="block groups",
    reason="whether each block group holds exactly the parts of its block was not checked: nothing given names the "
    "block of every part; board route-blocks with the netlist checks it",
)


def _refuse(findings: Sequence[GroupFinding]) -> None:
    for refusal in _ORDER:
        if found := [finding for finding in findings if _REFUSED_AS[finding.kind] is refusal]:
            raise InputError(refusal.message(found))


def require_intact_groups(text: str, reading: BlockReading | None) -> tuple[Skipped, ...]:
    """Refuse the board ``text`` when a block group of it is broken, before a command changes anything.

    Args:
        text: the board. Without a block group it returns at once, unparsed.
        reading: each part's block and whether a netlist gave it; ``None`` when the command was told none.

    Returns:
        What to add to the outcome's ``skipped``: one entry when the board has block groups and ``reading`` cannot
        tell which parts belong in them, else nothing.

    Raises:
        InputError: a block group is broken; the message names every such group and the way out.
        BoardFileError: the text holds a block group and is not a whole board.
        BoardGeometryError: so, and a number in it is not one.
    """
    if not may_hold_block_groups(text):
        return ()
    judged = judged_groups(text, reading)
    _refuse(judged.findings)
    return () if judged.membership_checked or not judged.blocks else (_NOT_CHECKED,)


def refuse_nested(text: str) -> None:
    """Refuse the board ``text`` when a block group holds another group, and for nothing else.

    For the commands that are the way out of every other finding: they take a broken block away.

    Raises:
        InputError: one does; the message names both groups and the way out.
        BoardFileError: the text holds a block group and is not a whole board.
        BoardGeometryError: so, and a number in it is not one.
    """
    if may_hold_block_groups(text):
        findings = judged_groups(text, None).findings
        _refuse([finding for finding in findings if finding.kind is GroupFindingKind.GROUP_IN_GROUP])


def _not_whole(losses: Sequence[BlockLoss]) -> str:
    return f"a routed block would not stay whole: {'; '.join(loss.message for loss in losses)}" if losses else ""


def blocks_not_whole(
    before: str, after: str, replaced: Sequence[ReplacedItem] = (), *, moved: MovedBlocks | None = None
) -> str:
    """Why the board ``after`` must not be written: what the routed blocks of ``before`` lost on it, ``""`` for nothing.

    Never raises: the command has run by then, so this is the ``not_written`` of its report.

    Args:
        before: the board as the command read it.
        after: the board about to be written, refilled and saved by KiCad.
        replaced: which new tracks stand for which old ones; none for a command that replaces no copper.
        moved: the blocks the command carried or routed again; every other one has to lie where it lay.
    """
    return _not_whole(kept_blocks(before, after, replaced, moved=moved))


def require_whole_blocks(before: str, after: str, *, moved: MovedBlocks | None = None) -> None:
    """Refuse to write the board ``after`` when a routed block of ``before`` lost something on it.

    Args:
        before: the board as the command read it.
        after: the board about to be written.
        moved: the blocks the command carried or routed again, as :func:`blocks_not_whole` takes them.

    Raises:
        InputError: one did; the message says what (:func:`blocks_not_whole`).
    """
    if lost := blocks_not_whole(before, after, moved=moved):
        raise InputError(f"{lost}; nothing was written")


def require_no_new_losses(before: str, after: str, *, but: Collection[str] = ()) -> None:
    """:func:`require_whole_blocks` for a board whose blocks may be broken already: only what is lost anew counts.

    Args:
        before: the board as the command read it.
        after: the board about to be written.
        but: the blocks the command takes away on purpose.

    Raises:
        InputError: a block lost something it had on ``before``.
    """
    had = kept_blocks(before, before, ())
    if lost := _not_whole(
        [loss for loss in kept_blocks(before, after, ()) if loss not in had and loss.block not in but]
    ):
        raise InputError(f"{lost}; nothing was written")
