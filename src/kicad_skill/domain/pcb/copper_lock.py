"""A board's routed copper by UUID: which tracks, arcs and vias are locked, and locking, unlocking or deleting them.

A routed block keeps its copper locked so no router pass moves or removes it: KiCadRoutingTools refuses to rip any
copper written ``(locked yes)``, and its whole-net undo refuses a net that holds any (measured on the pinned build).
So kicad-skill takes a net's copper away itself, item by item: :func:`delete_copper` cuts the named items out of
the text, and a nets-scoped route then joins the rest again.

Every change names items by UUID and touches nothing else: a UUID that names no track, arc or via is refused
(:class:`CopperLockError`), whole, before anything changes, since a UUID that names nothing (a footprint, a stale
group member) means the caller's picture of the board is wrong. ``(locked yes)`` is written where KiCad 10 writes
it, so a KiCad save leaves the text as it is: before a segment's or arc's ``(layer ...)``, after a via's
``(layers ...)``, set off by the same blanks as that child (a line of its own on a board KiCad wrote). An unlock
takes each lock away with the blanks before it, so it undoes a lock exactly; KiCad 6's bare ``locked``
(``(segment locked ...``) is read as locked and removed by an unlock. Each change cuts the text into slices and
joins them once, so its cost grows in step with the board, however many items it names.

Example:
    >>> board = '(kicad_pcb (segment (start 0 0) (end 5 0) (width 0.25) (layer "F.Cu") (net "A") (uuid "s1")))'
    >>> locked = lock_copper(board, ["s1"])
    >>> locked
    '(kicad_pcb (segment (start 0 0) (end 5 0) (width 0.25) (locked yes) (layer "F.Cu") (net "A") (uuid "s1")))'
    >>> copper_items(locked)
    (CopperItem(kind=<CopperKind.SEGMENT: 'segment'>, uuid='s1', net='A', locked=True),)
    >>> unlock_copper(locked, ["s1"]) == board, delete_copper(board, ["s1"])
    (True, '(kicad_pcb)')
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.zones import cut_items
from kicad_skill.domain.routing.copper import board_span, item_net, item_uuid, net_numbers
from kicad_skill.domain.sexpr import spans
from kicad_skill.domain.text_splice import TextEdit, splice

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator

    from kicad_skill.domain.sexpr import Span

__all__ = [
    "CopperItem",
    "CopperKind",
    "CopperLockError",
    "copper_items",
    "delete_copper",
    "item_id",
    "lock_copper",
    "lock_written",
    "unlock_copper",
]

_LOCK = "(locked yes)"
_BLANKS = " \t\r\n"


class CopperKind(str, Enum):
    """What a copper item is, as its keyword in the board text."""

    SEGMENT = "segment"
    ARC = "arc"
    VIA = "via"


_KINDS = frozenset(kind.value for kind in CopperKind)


class CopperLockError(ValueError):
    """A UUID names no track, arc or via of the board.

    Attributes:
        unknown: the UUIDs that name none, sorted.
    """

    def __init__(self, unknown: Collection[str]) -> None:
        self.unknown = tuple(sorted(unknown))
        super().__init__(f"no track, arc or via of the board has the UUID {', '.join(self.unknown)}")


@dataclass(frozen=True)
class CopperItem:
    """One track, arc or via of a board.

    Attributes:
        kind: segment, arc or via.
        uuid: its UUID (its ``tstamp`` on boards older than KiCad 8); ``""`` when it has none (such an item cannot
            be named).
        net: its net, ``""`` for none.
        locked: KiCad shows it locked; no router pass moves or removes it.
    """

    kind: CopperKind
    uuid: str
    net: str
    locked: bool


def item_id(item: Span) -> str:
    """Return a board item's id: its ``(uuid ...)``, else a pre-KiCad-8 ``(tstamp ...)``; ``""`` for neither.

    Example:
        >>> from kicad_skill.domain.sexpr import spans
        >>> item_id(spans('(segment (tstamp "t1"))')), item_id(spans('(segment (uuid "u1") (tstamp "t1"))'))
        ('t1', 'u1')
    """
    if found := item_uuid(item):
        return found
    tstamp = next((child for child in item.items if child.is_list and child.head == "tstamp"), None)
    return tstamp.items[1].text if tstamp is not None and len(tstamp.items) > 1 else ""


def _is_lock(child: Span) -> bool:
    """A ``(locked yes)`` child, or KiCad 6's bare ``locked`` word after the keyword."""
    if child.is_list:
        return child.head == "locked" and len(child.items) > 1 and child.items[1].text == "yes"
    return child.text == "locked" and not child.quoted


def _locks(item: Span) -> list[Span]:
    return [child for child in item.items[1:] if _is_lock(child)]


def _copper(text: str) -> Iterator[tuple[Span, CopperItem]]:
    board = board_span(text)
    numbered = net_numbers(board)
    for item in board.items:
        if item.is_list and item.head in _KINDS:
            found = CopperItem(CopperKind(item.head), item_id(item), item_net(item, numbered), bool(_locks(item)))
            yield item, found


def copper_items(text: str) -> tuple[CopperItem, ...]:
    """Every track, arc and via of the board ``text``, in file order.

    Raises:
        BoardFileError: the text is not a whole board.
    """
    return tuple(found for _, found in _copper(text))


def _named(text: str, uuids: Collection[str]) -> list[Span]:
    """The items whose UUID is in ``uuids``; every one of ``uuids`` must name one."""
    wanted = set(uuids)
    items = [item for item, found in _copper(text) if found.uuid and found.uuid in wanted]
    unknown = wanted - {item_id(item) for item in items}
    if unknown:
        raise CopperLockError(unknown)
    return items


def _lock_edit(text: str, item: Span) -> TextEdit:
    """The lock KiCad 10 writes: before a segment's or arc's ``(layer ...)``, after a via's ``(layers ...)``."""
    anchor = "layers" if item.head == CopperKind.VIA else "layer"
    index = next((i for i, c in enumerate(item.items) if c.is_list and c.head == anchor), None)
    if index is None:
        return TextEdit(item.end - 1, item.end - 1, " " + _LOCK)
    child = item.items[index]
    gap = text[item.items[index - 1].end : child.start]
    if anchor == "layers":
        return TextEdit(child.end, child.end, gap + _LOCK)
    return TextEdit(child.start, child.start, _LOCK + gap)


def lock_copper(text: str, uuids: Collection[str]) -> str:
    """The board ``text`` with each track, arc and via named in ``uuids`` locked; one already locked stays as it is.

    Raises:
        BoardFileError: the text is not a whole board.
        CopperLockError: one of ``uuids`` names no track, arc or via.
    """
    return splice(text, (_lock_edit(text, item) for item in _named(text, uuids) if not _locks(item)))


def lock_written(written: str) -> str:
    """One track, arc or via written as ``written``, locked; one already locked stays as it is.

    Example:
        >>> lock_written('(segment (width 0.25) (layer "F.Cu"))')
        '(segment (width 0.25) (locked yes) (layer "F.Cu"))'
    """
    item = spans(written)
    return written if _locks(item) else splice(written, [_lock_edit(written, item)])


def _unlock_edit(text: str, lock: Span) -> TextEdit:
    """The lock taken away with the blanks before it, which :func:`_lock_edit` set it off by."""
    start = lock.start
    while start > 0 and text[start - 1] in _BLANKS:
        start -= 1
    return TextEdit(start, lock.end, "")


def unlock_copper(text: str, uuids: Collection[str]) -> str:
    """The board ``text`` with every lock of each track, arc and via named in ``uuids`` taken away.

    Raises:
        BoardFileError: the text is not a whole board.
        CopperLockError: one of ``uuids`` names no track, arc or via.
    """
    return splice(text, (_unlock_edit(text, lock) for item in _named(text, uuids) for lock in _locks(item)))


def delete_copper(text: str, uuids: Collection[str]) -> str:
    """The board ``text`` without the tracks, arcs and vias named in ``uuids``, locked ones included.

    Raises:
        BoardFileError: the text is not a whole board.
        CopperLockError: one of ``uuids`` names no track, arc or via.
    """
    return cut_items(text, _named(text, uuids))
