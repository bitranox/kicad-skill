"""What a command's board lost of the routed blocks the board before it had.

The guard before a command (:mod:`~kicad_skill.adapters.operations.block_guard`) lets only whole blocks through. This
is the check after it, on the text about to be written: every block group is still there under its name and UUID, it
alone still lists each part and each track, arc and via it listed, the parts lie where they lay, and no copper lost its
lock or went to another net (KiCad gives a track or via that touches other copper that copper's net). Copper the
command replaced on purpose is told by the record of the function that replaced it
(:func:`~kicad_skill.domain.pcb.replaced_copper.replace_copper`): then the new item is what has to be in the group, and
locked when one of the old ones was.

Nothing here raises. The command has run by then, so a loss, or a board that cannot be read, is an answer it reports
beside a board it does not write.

A command that moves parts names the blocks it touched (:class:`MovedBlocks`). A block it carried has moved as one
rigid piece: every part, track, arc and via of it by the turn and shift of its first part, none left behind. A block it
routed again has a group of its own under the same name, which holds the same parts and other copper, all of it locked.
A group without copper is no routed block yet: its parts may move one by one, and it still has to list them.

What counts as no loss: another order of the members (KiCad sorts them on every save), copper or parts added, copper of
a block not carried that changed its place, width or layer under its own UUID, and copper that was not locked before. A
member of the old group that named no part and no copper on the old board is not looked for.

Example:
    >>> set(_SAYS) == set(BlockLossKind)
    True
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from kicad_skill.domain.board import BoardFileError
from kicad_skill.domain.pcb.board_groups import BLOCK_PREFIX, board_groups, may_hold_block_groups, shown_name
from kicad_skill.domain.pcb.copper_lock import CopperKind, copper_items
from kicad_skill.domain.pcb.geometry import BoardGeometryError, read_board
from kicad_skill.domain.placement import RigidMotion
from kicad_skill.domain.sexpr import SexprError, unescape_string

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

    from kicad_skill.domain.pcb.board_groups import BoardGroup
    from kicad_skill.domain.pcb.copper_lock import CopperItem
    from kicad_skill.domain.pcb.geometry import BoardGeometry, FootprintView
    from kicad_skill.domain.pcb.replaced_copper import ReplacedItem

__all__ = ["BlockLoss", "BlockLossKind", "MovedBlocks", "kept_blocks", "moved_blocks"]

_SAME: Final = 1e-6  # mm and degrees; KiCad's own grid is 1e-6 mm
#: How far an item of a carried block may lie from where its motion puts it, mm: each move of a list rounds to 1e-6 mm.
_TORN: Final = 1e-4


class BlockLossKind(str, Enum):
    """What a block lost."""

    GROUP_GONE = "group_gone"
    COPPER_GONE = "copper_gone"
    COPPER_UNLOCKED = "copper_unlocked"
    COPPER_RENETTED = "copper_renetted"
    COPPER_LEFT_BEHIND = "copper_left_behind"
    COPPER_OUT_OF_GROUP = "copper_out_of_group"
    PART_GONE = "part_gone"
    PART_OUT_OF_GROUP = "part_out_of_group"
    PART_MOVED = "part_moved"
    NOT_ROUTED_AGAIN = "not_routed_again"
    BOARD_UNREADABLE = "board_unreadable"


_SAYS: Final[Mapping[BlockLossKind, str]] = MappingProxyType(
    {
        BlockLossKind.GROUP_GONE: "block {block}: its group ({subject}) is gone",
        BlockLossKind.COPPER_GONE: "block {block}: the track or via {subject}{of_net} is gone",
        BlockLossKind.COPPER_UNLOCKED: "block {block}: the track or via {subject}{of_net} is no longer locked",
        BlockLossKind.COPPER_RENETTED: "block {block}: the track or via {subject}{of_net} is on another net now",
        BlockLossKind.COPPER_LEFT_BEHIND: "block {block}: the track or via {subject}{of_net} did not move "
        "with the parts",
        BlockLossKind.COPPER_OUT_OF_GROUP: "block {block}: the track or via {subject}{of_net} is no longer in its "
        "group alone",
        BlockLossKind.PART_GONE: "block {block}: {subject} is gone",
        BlockLossKind.PART_OUT_OF_GROUP: "block {block}: {subject} is no longer in its group alone",
        BlockLossKind.PART_MOVED: "block {block}: {subject} has moved",
        BlockLossKind.NOT_ROUTED_AGAIN: "block {block}: its group ({subject}) holds no new tracks",
        BlockLossKind.BOARD_UNREADABLE: "whether the routed blocks are whole cannot be told: {subject}",
    }
)


@dataclass(frozen=True)
class BlockLoss:
    """One thing a block lost.

    Attributes:
        kind: what happened.
        block: the block's name; ``""`` for :attr:`BlockLossKind.BOARD_UNREADABLE`.
        subject: the group's or the copper's UUID, the part's reference, or why the board cannot be read.
        net: the copper's net as KiCad shows it; ``""`` for anything else and for copper on no net.
    """

    kind: BlockLossKind
    block: str
    subject: str
    net: str = ""

    @property
    def message(self) -> str:
        """The loss in one line, naming the block."""
        of_net = f" of net {self.net}" if self.net else ""
        return _SAYS[self.kind].format(block=shown_name(self.block), subject=self.subject, of_net=of_net)


@dataclass(frozen=True)
class MovedBlocks:
    """The blocks a command moved on purpose.

    Attributes:
        carried: those it took along whole.
        again: those it routed again.
        unrouted: those whose group holds no copper, of which it moved a part.
    """

    carried: frozenset[str] = frozenset()
    again: frozenset[str] = frozenset()
    unrouted: frozenset[str] = frozenset()


_XY = tuple[float, float]


@dataclass(frozen=True)
class _Board:
    """One of the two boards.

    Attributes:
        groups: its groups, in file order.
        copper: its tracks, arcs and vias by UUID.
        points: the points each of them is written with.
        parts: its footprints by UUID.
    """

    groups: tuple[BoardGroup, ...]
    copper: Mapping[str, CopperItem]
    points: Mapping[str, tuple[_XY, ...]]
    parts: Mapping[str, FootprintView]

    @property
    def blocks(self) -> tuple[BoardGroup, ...]:
        """Its block groups."""
        return tuple(group for group in self.groups if group.name.startswith(BLOCK_PREFIX))

    def group_like(self, group: BoardGroup) -> BoardGroup | None:
        """The group with the name and UUID of ``group``; by its name alone when that one had no UUID."""
        named = (g for g in self.groups if g.name == group.name and group.uuid in ("", g.uuid))
        return next(named, None)


def _read(text: str) -> _Board:
    copper, board = copper_items(text), read_board(text)
    return _Board(
        groups=board_groups(text),
        copper={item.uuid: item for item in copper if item.uuid},
        points=_points(copper, board),
        parts={part.uuid: part for part in board.footprints if part.uuid},
    )


def _points(copper: Sequence[CopperItem], board: BoardGeometry) -> dict[str, tuple[_XY, ...]]:
    """Start, middle and end of each track and arc, the centre of each via, by UUID; both readings are in file order."""
    tracks = [item.uuid for item in copper if item.kind is not CopperKind.VIA]
    vias = [item.uuid for item in copper if item.kind is CopperKind.VIA]
    points = {
        ident: tuple((p.x, p.y) for p in (track.start, track.mid, track.end) if p is not None)
        for ident, track in zip(tracks, board.tracks, strict=True)
    }
    return points | {ident: ((v.position.x, v.position.y),) for ident, v in zip(vias, board.vias, strict=True)}


def _motion(group: BoardGroup, was: _Board, now: _Board) -> RigidMotion | None:
    """How the first part of ``group`` moved; ``None`` when no part of it is on both boards."""
    member = next((member for member in group.members if member in was.parts and member in now.parts), None)
    if member is None:
        return None
    old, new = was.parts[member], now.parts[member]
    at = (old.position.x, old.position.y)
    return RigidMotion(new.angle - old.angle, at, (new.position.x - at[0], new.position.y - at[1]))


def _apart(first: _XY, second: _XY) -> float:
    return max(abs(first[0] - second[0]), abs(first[1] - second[1]))


def _moved(was: FootprintView, now: FootprintView) -> bool:
    """Whether it lies elsewhere, on the other side or turned; -90 and 270 degrees are one turn."""
    turn = abs((now.angle - was.angle + 180) % 360 - 180)
    apart = max(abs(now.position.x - was.position.x), abs(now.position.y - was.position.y))
    return was.side != now.side or apart >= _SAME or turn >= _SAME


@dataclass(frozen=True)
class _Kept:
    """One block group on both boards.

    Attributes:
        group: the group on the board before.
        was: the board before.
        now: the board after.
        alone: the UUIDs its group on the board after lists and no other group does.
        replaced: the record's entries by each old UUID.
        motion: how the block was carried; ``None`` for one that has to lie where it lay.
        unrouted: whether its parts may lie anywhere, since no copper of the group joins them.
    """

    group: BoardGroup
    was: _Board
    now: _Board
    alone: frozenset[str]
    replaced: Mapping[str, tuple[ReplacedItem, ...]]
    motion: RigidMotion | None = None
    unrouted: bool = False

    @property
    def block(self) -> str:
        return self.group.name[len(BLOCK_PREFIX) :]

    def losses(self) -> Iterator[BlockLoss]:
        """What it lost, in the order the old group lists its members; a new item for several old ones once."""
        told: set[str] = set()
        for member in self.group.members:
            if member in self.was.parts:
                yield from self._part(member)
            elif member in self.was.copper:
                yield from self._copper(member, told)

    def _part(self, member: str) -> Iterator[BlockLoss]:
        was, now = self.was.parts[member], self.now.parts.get(member)
        if now is None:
            yield BlockLoss(BlockLossKind.PART_GONE, self.block, was.reference)
            return
        if member not in self.alone:
            yield BlockLoss(BlockLossKind.PART_OUT_OF_GROUP, self.block, was.reference)
        if not self.unrouted and self._elsewhere(was, now):
            yield BlockLoss(BlockLossKind.PART_MOVED, self.block, was.reference)

    def _elsewhere(self, was: FootprintView, now: FootprintView) -> bool:
        """Whether it lies where neither its old place nor the block's motion puts it."""
        if self.motion is None:
            return _moved(was, now)
        turn = abs((now.angle - was.angle - self.motion.angle + 180) % 360 - 180)
        due = self.motion.apply((was.position.x, was.position.y))
        return was.side != now.side or turn > _TORN or _apart(due, (now.position.x, now.position.y)) > _TORN

    def _left_behind(self, member: str) -> bool:
        """Whether a track or via of a carried block lies where the block's motion does not put it."""
        if self.motion is None:
            return False
        due = [self.motion.apply(point) for point in self.was.points[member]]
        found = self.now.points[member]
        return len(due) != len(found) or any(_apart(a, b) > _TORN for a, b in zip(due, found, strict=True))

    def _copper(self, member: str, told: set[str]) -> Iterator[BlockLoss]:
        was = self.was.copper[member]
        entries = self.replaced.get(member, ())
        if member in self.now.copper or not entries:
            yield from self._item(member, net=was.net, locked=was.locked)
            if member in self.now.copper and self._left_behind(member):
                yield BlockLoss(BlockLossKind.COPPER_LEFT_BEHIND, self.block, member, unescape_string(was.net))
        for entry in entries:
            if entry.new not in told:
                told.add(entry.new)
                locked = any(self.was.copper[old].locked for old in entry.old if old in self.was.copper)
                yield from self._item(entry.new, net=was.net, locked=locked)

    def _item(self, ident: str, *, net: str, locked: bool) -> Iterator[BlockLoss]:
        """What is wrong with the item ``ident`` of the board after, which has to be locked when ``locked``."""
        now, shown = self.now.copper.get(ident), unescape_string(net)
        if now is None:
            yield BlockLoss(BlockLossKind.COPPER_GONE, self.block, ident, shown)
            return
        if ident not in self.alone:
            yield BlockLoss(BlockLossKind.COPPER_OUT_OF_GROUP, self.block, ident, shown)
        if locked and not now.locked:
            yield BlockLoss(BlockLossKind.COPPER_UNLOCKED, self.block, ident, shown)
        if unescape_string(now.net) != shown:
            yield BlockLoss(BlockLossKind.COPPER_RENETTED, self.block, ident, shown)


def _routed_again(group: BoardGroup, was: _Board, now: _Board) -> Iterator[BlockLoss]:
    """What is missing of the block of ``group`` on the board ``now``, on which it has been routed again."""
    block = group.name[len(BLOCK_PREFIX) :]
    after = next((other for other in now.groups if other.name == group.name), None)
    if after is None:
        yield BlockLoss(BlockLossKind.GROUP_GONE, block, group.uuid)
        return
    for part in (was.parts[member] for member in group.members if member in was.parts):
        if part.uuid not in now.parts:
            yield BlockLoss(BlockLossKind.PART_GONE, block, part.reference)
        elif part.uuid not in after.members:
            yield BlockLoss(BlockLossKind.PART_OUT_OF_GROUP, block, part.reference)
    copper = [now.copper[member] for member in after.members if member in now.copper]
    if not copper or {item.uuid for item in copper} & set(group.members):
        yield BlockLoss(BlockLossKind.NOT_ROUTED_AGAIN, block, after.uuid)
    for item in copper:
        if not item.locked:
            yield BlockLoss(BlockLossKind.COPPER_UNLOCKED, block, item.uuid, unescape_string(item.net))


def _compared(was: _Board, now: _Board, replaced: Sequence[ReplacedItem], moved: MovedBlocks) -> Iterator[BlockLoss]:
    entries: dict[str, tuple[ReplacedItem, ...]] = {}
    for entry in replaced:
        for old in entry.old:
            entries[old] = (*entries.get(old, ()), entry)
    for group in was.blocks:
        block = group.name[len(BLOCK_PREFIX) :]
        if block in moved.again:
            yield from _routed_again(group, was, now)
            continue
        after = now.group_like(group)
        if after is None:
            yield BlockLoss(BlockLossKind.GROUP_GONE, block, group.uuid)
            continue
        others = {member for other in now.groups if other is not after for member in other.members}
        motion = _motion(group, was, now) if block in moved.carried else None
        alone, unrouted = frozenset(after.members) - others, block in moved.unrouted
        yield from _Kept(group, was, now, alone, entries, motion, unrouted).losses()


def moved_blocks(before: str, after: str) -> MovedBlocks:
    """Which blocks of the board ``before`` moved on ``after``, read from the two boards alone.

    A block of which no old copper is left and which has other copper was routed again; any other block of which a part
    lies elsewhere was carried, or is unrouted when its group held no copper. Whether either was done whole is for
    :func:`kept_blocks` to say.

    Raises:
        BoardFileError, SexprError: a text is not a whole board.
        BoardGeometryError: a number in it is not one.
    """
    if not may_hold_block_groups(before):
        return MovedBlocks()
    was, now = _read(before), _read(after)
    carried: set[str] = set()
    again: set[str] = set()
    unrouted: set[str] = set()
    for group in was.blocks:
        block = group.name[len(BLOCK_PREFIX) :]
        other = next((one for one in now.groups if one.name == group.name), None)
        old_left = any(member in now.copper for member in group.members)
        if other is not None and not old_left and any(member in now.copper for member in other.members):
            again.add(block)
        elif any(
            _moved(was.parts[member], now.parts[member])
            for member in group.members
            if member in was.parts and member in now.parts
        ):
            (carried if any(member in was.copper for member in group.members) else unrouted).add(block)
    return MovedBlocks(carried=frozenset(carried), again=frozenset(again), unrouted=frozenset(unrouted))


def kept_blocks(
    before: str, after: str, replaced: Sequence[ReplacedItem], *, moved: MovedBlocks | None = None
) -> tuple[BlockLoss, ...]:
    """What the routed blocks of the board ``before`` lost on the board ``after``; nothing when each is whole.

    Args:
        before: the board the command read, whose block groups the guard found intact.
        after: the board it is about to write. Without a block group in ``before`` neither is parsed.
        replaced: which items stand for which old ones; empty for a command that replaces none.
        moved: the blocks the command moved on purpose; every other one has to lie where it lay.

    Example:
        >>> board = '(kicad_pcb (via (at 1 1) (net "A") (uuid "v1")) (group "block:mcu" (uuid "g1") (members "v1")))'
        >>> kept_blocks(board, board, ())
        ()
        >>> [loss.message for loss in kept_blocks(board, '(kicad_pcb (group "block:mcu" (uuid "g1") (members)))', ())]
        ['block mcu: the track or via v1 of net A is gone']
    """
    if not may_hold_block_groups(before):
        return ()
    side = "the board before"
    try:
        was = _read(before)
        if not was.blocks:
            return ()
        side = "the board after"
        now = _read(after)
    except (BoardFileError, BoardGeometryError, SexprError) as error:
        return (BlockLoss(BlockLossKind.BOARD_UNREADABLE, "", f"{side}: {error}"),)
    return tuple(_compared(was, now, replaced, moved or MovedBlocks()))
