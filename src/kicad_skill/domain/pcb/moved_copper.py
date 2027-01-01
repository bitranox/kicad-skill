"""The tracks, arcs and vias of a routed block carried with its parts: one turn about a point, then one shift.

KiCad 10 writes copper in board coordinates: a track as ``(start x y)`` and ``(end x y)``, an arc with a ``(mid x y)``
on its curve as well, a via as ``(at x y)`` with no angle. :func:`carried_copper` rewrites those points and nothing
else, so each item keeps its UUID, its lock, its width, its layer, its net and its place in its group.

Example:
    >>> board = '(kicad_pcb (segment (start 1 0) (end 2 0) (locked yes) (net "A") (uuid "s1")))'
    >>> carried_copper(board, ["s1"], RigidMotion(angle=90, pivot=(0, 0), shift=(10, 0)))
    '(kicad_pcb (segment (start 10 -1) (end 10 -2) (locked yes) (net "A") (uuid "s1")))'
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kicad_skill.domain.pcb import frame
from kicad_skill.domain.pcb.copper_lock import item_id
from kicad_skill.domain.placement import PlacementError, RigidMotion, point_text
from kicad_skill.domain.routing.copper import board_span
from kicad_skill.domain.text_splice import TextEdit, splice

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator

    from kicad_skill.domain.sexpr import Span

__all__ = ["carried_copper"]

#: The points each kind of copper is written with.
_POINTS = {"segment": ("start", "end"), "arc": ("start", "mid", "end"), "via": ("at",)}


def carried_copper(text: str, copper: Collection[str], motion: RigidMotion) -> str:
    """The board ``text`` with each track, arc and via whose UUID is in ``copper`` moved by ``motion``.

    Raises:
        BoardFileError: the text is not a whole board.
        PlacementError: an item of ``copper`` is not on the board, or a point of one cannot be read.
    """
    wanted = set(copper)
    items = [i for i in board_span(text).items if i.is_list and i.head in _POINTS and item_id(i) in wanted]
    if missing := wanted - {item_id(item) for item in items}:
        raise PlacementError(f"the board has no track or via {', '.join(sorted(missing))}")
    return splice(text, [edit for item in items for edit in _edits(item, motion)])


def _edits(item: Span, motion: RigidMotion) -> Iterator[TextEdit]:
    for head in _POINTS[item.head]:
        written = frame.child(item, head)
        try:
            point = frame.xy(written)
        except frame.FrameError as error:
            raise PlacementError(f"the {item.head} {item_id(item)}: {error}") from None
        if written is None or point is None:
            raise PlacementError(f"the {item.head} {item_id(item)} has no ({head} x y)")
        yield TextEdit(written.start, written.end, point_text(written, motion.apply(point)))
