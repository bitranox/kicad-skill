r"""The groups of the user's own on a board a command is about to write: what each lost, and no member left dead.

A KiCad group whose name does not start with ``block:`` belongs to the user. A command that deletes copper deletes it
out of such a group too, and puts no new copper in: which new track stands for the one the user grouped cannot be told.
:func:`with_whole_groups` compares the board a command read with the one it is about to write. It takes every member
that names nothing out of the user's groups, where KiCad would drop it on its next save without a message, and says
what each group no longer holds (:class:`GroupLoss`), whether KiCad dropped it while the command ran or it goes here.

A member that named nothing on the board before goes too but is no loss. A track that new ones stand for
(:class:`~kicad_skill.domain.pcb.replaced_copper.ReplacedItem`) is none either, as long as the group holds one of them.
The block groups are not touched: what they lost keeps a board from being written
(:mod:`~kicad_skill.domain.pcb.kept_blocks`), and a member taken out here would hide it.

A board without a group of the user's is told from its text and never parsed; any other is parsed once, and the board
to be written once, however many groups they hold.

Example:
    >>> track = '(segment (start 0 0) (end 5 0) (layer "F.Cu") (net "A") (uuid "s1"))'
    >>> board = f'(kicad_pcb (via (at 0 0) (uuid "v1")) {track} (group "mine" (uuid "g1") (members "s1" "v1")))'
    >>> done = with_whole_groups(board, board.replace(track, ""))
    >>> done.text.endswith('(group "mine" (uuid "g1") (members "v1")))')
    True
    >>> [(loss.name, loss.left.value, loss.tracks, loss.vias) for loss in done.lost]
    [('mine', 'with_members', 1, 0)]
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Final, NamedTuple

from kicad_skill.domain.pcb.board_groups import BLOCK_PREFIX, cut_members, groups_of
from kicad_skill.domain.pcb.copper_lock import CopperKind, item_id
from kicad_skill.domain.routing.copper import board_span
from kicad_skill.domain.text_splice import splice

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

    from kicad_skill.domain.pcb.board_groups import BoardGroup
    from kicad_skill.domain.pcb.replaced_copper import ReplacedItem
    from kicad_skill.domain.sexpr import Span

__all__ = ["GroupLeft", "GroupLoss", "WholeGroups", "with_whole_groups"]

#: A group whose name is not written as a block group's: the user's, or one only the parse can tell.
_USER_GROUP: Final = re.compile(rf'\(\s*group\b(?!\s*"{BLOCK_PREFIX})')
#: The id of an item at any depth. One nested in a footprint names something too, so it is never taken for dead.
_IDS: Final = re.compile(r'\(\s*(?:uuid|tstamp|id)\s*"?([^\s")]+)')
_TRACKS: Final = frozenset({CopperKind.SEGMENT.value, CopperKind.ARC.value})


class GroupLeft(str, Enum):
    """What is left of a group that lost members."""

    WITH_MEMBERS = "with_members"
    EMPTY = "empty"
    GONE = "gone"


@dataclass(frozen=True)
class GroupLoss:
    """What a group of the user's held on the board before and holds no longer.

    Attributes:
        name: the group's name as KiCad shows it; ``""`` for an unnamed one.
        uuid: its UUID.
        left: whether it still has members, is empty, or is off the board (KiCad drops an empty group when it saves).
        tracks: how many tracks it lost, arcs counted.
        vias: how many vias.
        groups: how many groups that were inside it.
        others: how many items of any other kind.
    """

    name: str
    uuid: str
    left: GroupLeft
    tracks: int
    vias: int
    groups: int
    others: int


class WholeGroups(NamedTuple):
    """A board on which every member of the user's groups names something, and what those groups lost."""

    text: str
    lost: tuple[GroupLoss, ...] = ()


def with_whole_groups(before: str, after: str, replaced: Sequence[ReplacedItem] = ()) -> WholeGroups:
    """The board ``after`` with no member in a group of the user's that names nothing, and what each of them lost.

    Args:
        before: the board as the command read it.
        after: the board about to be written; every other byte of it stays.
        replaced: which new tracks stand for which old ones; none for a command that replaces no copper.

    Raises:
        BoardFileError: one of the two holds a group of the user's and is not a whole board.
    """
    if not _USER_GROUP.search(before) and not _USER_GROUP.search(after):
        return WholeGroups(after)
    was, now = board_span(before), board_span(after)
    alive = _named_ids(after)
    edits = [edit for group in _user_spans(now) for edit in cut_members(after, group, _dead(group, alive))]
    stand = {entry.new: entry.old for entry in replaced}
    return WholeGroups(splice(after, edits), tuple(_losses(_Sides(before, was, now, alive), stand)))


def _named_ids(text: str) -> frozenset[str]:
    return frozenset(_IDS.findall(text))


def _is_users(group: BoardGroup) -> bool:
    return not group.name.startswith(BLOCK_PREFIX)


def _user_spans(board: Span) -> Iterator[Span]:
    written = (item for item in board.items if item.is_list and item.head == "group")
    return (item for item, group in zip(written, groups_of(board), strict=True) if _is_users(group))


def _dead(group: Span, alive: frozenset[str]) -> set[str]:
    listed = next((child for child in group.items if child.is_list and child.head == "members"), None)
    members = listed.items[1:] if listed is not None else ()
    return {member.text for member in members if not member.is_list and member.text not in alive}


@dataclass(frozen=True)
class _Sides:
    """Both boards as parsed: the one before with its text, the one after with the ids it holds."""

    before: str
    was: Span
    now: Span
    alive: frozenset[str]


def _losses(sides: _Sides, replaced: Mapping[str, tuple[str, ...]]) -> Iterator[GroupLoss]:
    named = _named_ids(sides.before)
    kinds = {item_id(item): item.head for item in sides.was.items if item.is_list and item_id(item)}
    groups = groups_of(sides.was)
    found = _Found(groups, groups_of(sides.now))
    for group in filter(_is_users, groups):
        after = found.group_like(group)
        kept = {member for member in after.members if member in sides.alive} if after is not None else set[str]()
        stands_for = {old for new in kept for old in replaced.get(new, ())}
        lost = [m for m in dict.fromkeys(group.members) if m in named and m not in kept and m not in stands_for]
        if lost:
            left = GroupLeft.GONE if after is None else GroupLeft.WITH_MEMBERS if kept else GroupLeft.EMPTY
            yield _loss(group, left, Counter(kinds.get(member, "") for member in lost))


def _loss(group: BoardGroup, left: GroupLeft, heads: Counter[str]) -> GroupLoss:
    tracks = sum(heads[head] for head in _TRACKS)
    vias, groups = heads[CopperKind.VIA.value], heads["group"]
    others = heads.total() - tracks - vias - groups
    return GroupLoss(group.name, group.uuid, left, tracks=tracks, vias=vias, groups=groups, others=others)


@dataclass(frozen=True)
class _Found:
    """The groups of both boards, to find one of the board before on the board after."""

    was: tuple[BoardGroup, ...]
    now: tuple[BoardGroup, ...]

    def group_like(self, group: BoardGroup) -> BoardGroup | None:
        """The group with the UUID of ``group``; else one of its name whose UUID the board before did not have.

        KiCad gives a group whose id is no UUID a new one when it saves.
        """
        if group.uuid and (same := next((g for g in self.now if g.uuid == group.uuid), None)) is not None:
            return same
        known = {g.uuid for g in self.was if g.uuid}
        return next((g for g in self.now if g.name == group.name and g.uuid not in known), None)
