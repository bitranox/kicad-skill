"""New tracks, arcs and vias in place of old ones: they take over the old ones' group and lock.

A command that redraws copper (an arc for a bend, one long track for three) takes tracks off the board and writes
others. Where the old ones are in a KiCad group, a block's or one of the user's, the new ones have to be in it: a
group that still lists a deleted track is broken, and a block's new track outside its group is loose copper. A lock
says that no router pass may move the track, so it goes over to the new one as well. :func:`replace_copper` does all
of it in one text: the old items go, the new ones come, each group lists the new ones instead, and its name and UUID
stay. The record it returns says which UUIDs stand for which, so that
:func:`~kicad_skill.domain.pcb.kept_blocks.kept_blocks` can tell a replaced track from a lost one.

An old item is named by its place among the tracks, arcs and vias of the board, since one without a UUID has no other
name. On a board where no replaced item is grouped or locked the text comes out as if the new items had simply been
written for the old ones: nothing is added to them.

Example:
    >>> board = '''(kicad_pcb
    ... \t(segment (start 0 0) (end 5 0) (locked yes) (layer "F.Cu") (net "A") (uuid "s1"))
    ... \t(segment (start 5 0) (end 9 0) (locked yes) (layer "F.Cu") (net "A") (uuid "s2"))
    ... \t(group "block:mcu" (uuid "g1") (members "s1" "s2"))
    ... )
    ... '''
    >>> track = '(segment (start 0 0) (end 9 0) (layer "F.Cu") (net "A") (uuid "n1"))'
    >>> done = replace_copper(board, [CopperSwap(track, old=(0, 1))])
    >>> done.replaced
    (ReplacedItem(new='n1', old=('s1', 's2')),)
    >>> '(members "n1")' in done.text, '(end 9 0) (locked yes) (layer' in done.text
    (True, True)
"""

from __future__ import annotations

import uuid
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from kicad_skill.domain.pcb.block_copper import BlockCopperError
from kicad_skill.domain.pcb.board_groups import board_groups, cut_members
from kicad_skill.domain.pcb.copper_lock import CopperKind, copper_items, item_id, lock_written
from kicad_skill.domain.pcb.zones import insert_items
from kicad_skill.domain.routing.copper import board_span
from kicad_skill.domain.sexpr import SexprError, quoted, spans
from kicad_skill.domain.text_splice import TextEdit, splice

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from kicad_skill.domain.pcb.board_groups import BoardGroup
    from kicad_skill.domain.pcb.copper_lock import CopperItem
    from kicad_skill.domain.sexpr import Span

__all__ = [
    "CopperSwap",
    "ReplacedCopper",
    "ReplacedItem",
    "copper_owners",
    "joined_record",
    "owner_name",
    "replace_copper",
]

_COPPER: Final = frozenset(kind.value for kind in CopperKind)
_NEW_ITEMS: Final = uuid.UUID("5e0f6c1a-7f1b-4d59-9a43-2c8f0b7d61e4")


@dataclass(frozen=True)
class CopperSwap:
    """One new item and the old ones it stands for.

    Attributes:
        written: the new track, arc or via as a board writes it; its UUID may be left out.
        old: the places of the old items among all tracks, arcs and vias of the board
            (:func:`~kicad_skill.domain.pcb.copper_lock.copper_items`). An old item may stand in several swaps: a
            track cut in two is in both.
    """

    written: str
    old: tuple[int, ...]


@dataclass(frozen=True)
class ReplacedItem:
    """One new item on the board and the UUIDs of the old ones it stands for (an old one may have had none)."""

    new: str
    old: tuple[str, ...]


@dataclass(frozen=True)
class ReplacedCopper:
    """The board with the new items, and the record of what they replaced.

    Attributes:
        text: the board.
        replaced: one entry for each new item that has a UUID, in the order given.
    """

    text: str
    replaced: tuple[ReplacedItem, ...]


@dataclass(frozen=True)
class _New:
    """A new item ready to be written.

    Attributes:
        written: its text, locked and with its UUID where it needs them.
        uuid: its UUID; ``""`` when it was given none and no group has to name it.
        old: the items it stands for.
        groups: the places, among the board's groups, of those that list it.
    """

    written: str
    uuid: str
    old: tuple[CopperItem, ...]
    groups: frozenset[int]


@dataclass(frozen=True)
class _Held:
    """The board's tracks, arcs and vias, whose each is, and the board's groups."""

    items: tuple[CopperItem, ...]
    owners: tuple[frozenset[int], ...]
    groups: tuple[BoardGroup, ...]


def _one_item(written: str) -> str:
    """The one track, arc or via ``written`` holds, without the blanks around it."""
    try:
        item = spans(written)
    except SexprError:
        item = None
    if item is None or item.head not in _COPPER:
        raise BlockCopperError(f"not one track, arc or via: {written.strip()[:60]!r}")
    return written[item.start : item.end]


def copper_owners(items: Sequence[CopperItem], groups: Sequence[BoardGroup]) -> tuple[frozenset[int], ...]:
    """Whose each of ``items`` is: the places in ``groups`` of those that list it, none for an item without a UUID.

    One new item can stand for several old ones only when they have the same owner.

    Example:
        >>> from kicad_skill.domain.pcb.board_groups import BoardGroup
        >>> from kicad_skill.domain.pcb.copper_lock import CopperItem, CopperKind
        >>> items = [CopperItem(CopperKind.SEGMENT, uuid, "A", False) for uuid in ("s1", "s2", "")]
        >>> copper_owners(items, [BoardGroup("mine", "g1", ("s1", ""))])
        (frozenset({0}), frozenset(), frozenset())
    """
    holders: dict[str, set[int]] = {}
    for place, group in enumerate(groups):
        for member in group.members:
            holders.setdefault(member, set()).add(place)
    return tuple(frozenset(holders.get(item.uuid, ()) if item.uuid else ()) for item in items)


def owner_name(owner: frozenset[int], groups: Sequence[BoardGroup]) -> str:
    """What a message calls one of :func:`copper_owners`: the group's name, or ``no group``."""
    return " and ".join(groups[place].name or "an unnamed group" for place in sorted(owner)) or "no group"


def _owner(owners: Sequence[frozenset[int]], groups: Sequence[BoardGroup]) -> frozenset[int]:
    """The one owner all of ``owners`` are; copper of two owners cannot become one item."""
    if others := [owner for owner in owners if owner != owners[0]]:
        first, other = owner_name(owners[0], groups), owner_name(others[0], groups)
        raise BlockCopperError(
            f"one item cannot stand for copper of {first} and of {other}: it would leave one of them"
        )
    return owners[0]


def _replaced_by(swap: CopperSwap, items: Sequence[CopperItem]) -> tuple[CopperItem, ...]:
    if not swap.old:
        raise BlockCopperError(f"a new item replaces nothing: {swap.written.strip()[:60]!r}")
    if wrong := [place for place in swap.old if not 0 <= place < len(items)]:
        raise BlockCopperError(f"the board has no track, arc or via at place {wrong[0]}")
    return tuple(items[place] for place in swap.old)


def _new_item(place: int, swap: CopperSwap, held: _Held) -> _New:
    old, written = _replaced_by(swap, held.items), _one_item(swap.written)
    owner = _owner([held.owners[i] for i in swap.old], held.groups)
    ident = item_id(spans(written))
    if owner and not ident:
        # from what it replaces, so the same board and copper write the same text
        parts = (str(place), *(item.uuid for item in old), written)
        ident = str(uuid.uuid5(_NEW_ITEMS, "\n".join(parts)))
        written = f"{written[:-1]} (uuid {quoted(ident)}))"
    if any(item.locked for item in old):
        written = lock_written(written)
    return _New(written=written, uuid=ident, old=old, groups=owner)


def _refuse_taken(news: Sequence[_New], board: Span) -> None:
    counts = Counter(new.uuid for new in news if new.uuid)
    counts.update({item_id(item) for item in board.items if item.is_list} & counts.keys())
    if twice := sorted(ident for ident, count in counts.items() if count > 1):
        raise BlockCopperError(f"a new item has a UUID already on the board or given twice: {', '.join(twice)}")


def _member_edits(text: str, group: Span, gone: set[str], new: Sequence[str]) -> list[TextEdit]:
    """The edits that take ``gone`` out of the member list of ``group`` and put ``new`` at its end."""
    if not new:
        return []
    listed = next(child for child in group.items if child.is_list and child.head == "members")
    before, last = listed.items[-2:]
    gap = text[before.end : last.start]
    return [*cut_members(text, group, gone), TextEdit(last.end, last.end, "".join(gap + quoted(i) for i in new))]


def replace_copper(text: str, swaps: Sequence[CopperSwap]) -> ReplacedCopper:
    """The board ``text`` with the new item of each swap in place of the old ones it names.

    A new item is locked when one of its old ones was, is listed by the group that listed them, and gets a UUID when
    that group has to name it and it was given none. Without ``swaps`` the text is returned as it is.

    Raises:
        BoardFileError: the text is not a whole board.
        BlockCopperError: a new item is not one track, arc or via, replaces nothing or something the board does not
            have, stands for copper of two owners (two groups, or a group and none), or has a UUID already taken.
    """
    if not swaps:
        return ReplacedCopper(text, ())
    board, items, groups = board_span(text), copper_items(text), board_groups(text)
    held = _Held(items, copper_owners(items, groups), groups)
    news = [_new_item(place, swap, held) for place, swap in enumerate(swaps)]
    _refuse_taken(news, board)
    written = [item for item in board.items if item.is_list and item.head in _COPPER]
    cut = {i for swap in swaps for i in swap.old}
    # the exact span, without the blanks around it: round-bends has always left them
    edits = [TextEdit(written[i].start, written[i].end) for i in sorted(cut)]
    # a UUID an item that stays has too is still one the group holds
    kept = {item.uuid for i, item in enumerate(items) if i not in cut}
    gone = {items[i].uuid for i in cut} - kept - {""}
    for place, group in enumerate(item for item in board.items if item.is_list and item.head == "group"):
        edits.extend(_member_edits(text, group, gone, [new.uuid for new in news if place in new.groups]))
    done = insert_items(splice(text, edits), [f"\t{new.written}\n" for new in news])
    record = (ReplacedItem(new.uuid, tuple(item.uuid for item in new.old if item.uuid)) for new in news if new.uuid)
    return ReplacedCopper(done, tuple(record))


def joined_record(first: Sequence[ReplacedItem], second: Sequence[ReplacedItem]) -> tuple[ReplacedItem, ...]:
    """The record of two replacements in a row, as if it had been one: each new item with the first board's old ones.

    Example:
        >>> joined_record([ReplacedItem("b", ("a",))], [ReplacedItem("c", ("b", "z"))])
        (ReplacedItem(new='c', old=('a', 'z')),)
    """
    stood_for = {entry.new: entry.old for entry in first}
    gone = {old for entry in second for old in entry.old}
    left = (entry for entry in first if entry.new not in gone)
    through = (ReplacedItem(entry.new, _origins(entry.old, stood_for)) for entry in second)
    return (*left, *through)


def _origins(olds: Sequence[str], stood_for: Mapping[str, tuple[str, ...]]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(origin for old in olds for origin in stood_for.get(old, (old,))))
