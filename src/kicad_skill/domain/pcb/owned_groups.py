"""What a command drew earlier, found again by its KiCad group: cleared off the board, and put there anew.

A command that adds items to a board keeps them in KiCad groups with a name of its own. :func:`cleared_groups` takes
its items off the board and leaves the groups empty, :func:`with_groups` fills them again. A group keeps its UUID, its
lock and its place in another group that way. An item outside the groups is never touched, so ungrouping in KiCad makes
the items the user's.

KiCad 10.0.8 drops a group without members when it saves a board and leaves its UUID behind in a group around it
(measured), so a group nothing is put into is taken away, there too.

An item is written with :data:`NO_ID` where its UUID belongs, and :func:`numbered` gives it one that follows from what
it says: the same items on the same board get the same UUIDs.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.board_groups import BoardGroup, cut_members, render_group, shown_name
from kicad_skill.domain.pcb.copper_lock import item_id
from kicad_skill.domain.pcb.frame import child
from kicad_skill.domain.pcb.texts import reference_item
from kicad_skill.domain.pcb.zones import insert_items, item_cut
from kicad_skill.domain.routing.copper import board_span
from kicad_skill.domain.sexpr import quoted
from kicad_skill.domain.text_splice import TextEdit, splice

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Mapping

    from kicad_skill.domain.sexpr import Span

__all__ = [
    "NO_ID",
    "ClearedBoard",
    "called",
    "cleared_groups",
    "group_members",
    "members_named",
    "mm",
    "numbered",
    "used_ids",
    "with_groups",
]

#: Stands in an item until :func:`numbered` gives it its own UUID.
NO_ID = "00000000-0000-0000-0000-000000000000"
_ANY_ID = re.compile(r'\((?:uuid|tstamp)\s+"?([^"\s)]+)')


@dataclass(frozen=True)
class ClearedBoard:
    """A board without the items an earlier run put into its groups.

    Attributes:
        text: the board, those groups empty where it has them.
        left_group: what else was in the groups, one name each; it stays on the board, in the groups no longer.
    """

    text: str
    left_group: tuple[str, ...] = ()


def cleared_groups(
    text: str, named: Callable[[str], bool], is_own: Callable[[Span], bool], *, kept: Collection[str] = ()
) -> ClearedBoard:
    """``text`` without the items of the command's groups.

    Of several groups of one name (a group copied in KiCad) the first stays and the others go, but for one that holds
    an item to keep.

    Args:
        text: the board.
        named: tells the name of a group of the command.
        is_own: tells an item the command draws; any other in such a group is the user's.
        kept: UUIDs of items that stay where they are, in their group.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    board = board_span(text)
    groups = _groups(board)
    firsts: dict[str, Span] = {}
    more = [group for group in groups if named(_name(group)) and firsts.setdefault(_name(group), group) is not group]
    if not firsts:
        return ClearedBoard(text)
    copies = [group for group in more if not set(kept).intersection(_members(group))]
    held = set[str]().union(*(_members(group) for group in (*firsts.values(), *more))) - set(kept)
    mine = [item for item in board.items if item.is_list and item_id(item) in held]
    drawn = [item for item in mine if is_own(item)]
    gone = {item_id(item) for item in (*drawn, *copies)}
    edits = [item_cut(text, item) for item in (*drawn, *copies)]
    for group in (*firsts.values(), *(group for group in more if group not in copies)):
        edits += cut_members(text, group, held)
    for group in groups:
        if not named(_name(group)):
            edits += cut_members(text, group, gone)
    return ClearedBoard(splice(text, edits), tuple(called(item) for item in mine if item not in drawn))


def with_groups(text: str, wanted: Mapping[str, Mapping[str, str]]) -> str:
    """The board ``text`` (:func:`cleared_groups`) with new items on it, each in its group.

    Args:
        text: the board.
        wanted: by the group's name, its new items by their UUIDs. A group without any item is taken away.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    groups = _groups(board_span(text))
    present: dict[str, Span] = {}
    for group in groups:
        present.setdefault(_name(group), group)
    emptied = [
        present[name] for name, items in wanted.items() if not items and name in present and not _members(present[name])
    ]
    gone = {item_id(group) for group in emptied}
    edits = [item_cut(text, group) for group in emptied]
    for group in groups:
        if _name(group) not in wanted:
            edits += cut_members(text, group, gone)
    used, new = used_ids(text), list[str]()
    for name, items in wanted.items():
        if items and name in present:
            edits += _filled(text, present[name], items)
        elif items:
            new += [*items.values(), render_group(BoardGroup(name, _new_id(name, name, used), tuple(sorted(items))))]
    return insert_items(splice(text, edits), new) if new else splice(text, edits)


def _filled(text: str, group: Span, items: Mapping[str, str]) -> list[TextEdit]:
    listed = child(group, "members")
    names = "(members " + " ".join(quoted(member) for member in sorted({*_members(group), *items})) + ")"
    line = item_cut(text, group).start
    start, end = (listed.start, listed.end) if listed is not None else (group.end - 1, group.end - 1)
    return [TextEdit(line, line, "".join(items.values())), TextEdit(start, end, names)]


def used_ids(text: str) -> set[str]:
    """Every UUID the board ``text`` gives to something."""
    return set(_ANY_ID.findall(text))


def numbered(bodies: Iterable[str], used: set[str], *, space: str) -> dict[str, str]:
    """Each of ``bodies`` with a UUID in place of :data:`NO_ID`, by that UUID; ``used`` ones are passed by and grow.

    Args:
        bodies: the items.
        used: the UUIDs that are taken.
        space: a name that sets these UUIDs apart from another command's for the same body.
    """
    items: dict[str, str] = {}
    for body in bodies:
        own = _new_id(space, body, used)
        items[own] = body.replace(NO_ID, own)
    return items


def _new_id(space: str, says: str, used: set[str]) -> str:
    """A UUID that follows from ``says`` and is not in ``used``, which it joins."""
    names = uuid.uuid5(uuid.NAMESPACE_URL, space)
    name, tries = str(uuid.uuid5(names, says)), 0
    while name in used:
        tries += 1
        name = str(uuid.uuid5(names, f"{says}#{tries}"))
    used.add(name)
    return name


def called(item: Span) -> str:
    """What the user knows ``item`` by: a part's reference, a text's words, else its kind and UUID."""
    label = reference_item(item) if item.head == "footprint" else None
    if label is not None:
        return shown_name(label[1])
    says = quoted(item.items[1].text) if item.head in {"gr_text", "group"} and len(item.items) > 1 else item_id(item)
    return f"{item.head} {says}"


def mm(value: float) -> str:
    """A length or a position as KiCad writes it, a nanometre fine.

    Example:
        >>> mm(2.5), mm(-1e-9)
        ('2.5', '0')
    """
    text = f"{value:.6f}".rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def group_members(board: Span, name: str) -> frozenset[str]:
    """The UUIDs of what is in the groups called ``name`` on ``board``."""
    return members_named(board, lambda called: called == name)


def members_named(board: Span, named: Callable[[str], bool]) -> frozenset[str]:
    """The UUIDs of what is in the groups on ``board`` whose names ``named`` takes."""
    return frozenset(member for group in _groups(board) if named(_name(group)) for member in _members(group))


def _groups(board: Span) -> list[Span]:
    return [item for item in board.items if item.is_list and item.head == "group"]


def _name(group: Span) -> str:
    return group.items[1].text if len(group.items) > 1 and group.items[1].quoted else ""


def _members(group: Span) -> list[str]:
    listed = child(group, "members")
    return [item.text for item in listed.items[1:] if not item.is_list] if listed is not None else []
