"""The largest rectangle of a board that no part lies in: the empty area one sees.

It is exact, not read off a grid: each of its sides touches a courtyard or the edge of the board. Parts on both sides of
the board fill it. The room round a part something is plugged into is in use, so it is not empty: such a part counts
larger by the room its plug needs beside a tall part. Without that, connectors set apart as they should be would leave a
larger empty strip than connectors no hand can reach.

Keep-out areas do not fill it, though the engine that puts parts into rows counts them as filled: an area without parts
looks empty whatever the reason.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.plug_room import room_of
from kicad_skill.domain.pcb.polygon import EPSILON, Box, upright_boxes

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry

__all__ = ["EmptyRectangle", "largest_empty"]


@dataclass(frozen=True)
class EmptyRectangle:
    """The largest empty rectangle of a board; on a full one it has no area.

    Attributes:
        box: where it lies.
    """

    box: Box

    @property
    def area(self) -> float:
        """Its area, mm2."""
        return self.box.width * self.box.height


def largest_empty(board: BoardGeometry, *, plug_room: float | None) -> EmptyRectangle:
    """The largest rectangle within the box round the board's outline that no courtyard reaches into.

    Args:
        board: the placed board. Its outline is taken for a rectangle, which
            :func:`~kicad_skill.domain.pcb.row_problem.row_problem` asks of it.
        plug_room: one room for every plug, mm, or ``None`` for the table's
            (:func:`~kicad_skill.domain.pcb.plug_room.room_of`).

    Raises:
        ValueError: the board has no outline.

    Example:
        >>> from kicad_skill.domain.pcb.geometry import read_board
        >>> board = read_board('''(kicad_pcb (gr_rect (start 0 0) (end 30 20) (layer "Edge.Cuts"))
        ...   (footprint "R" (layer "F.Cu") (at 9 10) (property "Reference" "R1" (at 0 0))
        ...     (fp_rect (start -1 -1) (end 1 1) (layer "F.CrtYd"))))''')
        >>> largest_empty(board, plug_room=None)
        EmptyRectangle(box=Box(x0=10.0, y0=0.0, x1=30.0, y1=20.0))
    """
    if board.outline is None:
        raise ValueError("the board has no outline, so nothing says how much of it is empty")
    return EmptyRectangle(_largest(board.outline.box, sorted(_filled(board, plug_room), key=_from_the_top)))


def _filled(board: BoardGeometry, plug_room: float | None) -> Iterator[Box]:
    for footprint in board.footprints:
        room = room_of(footprint, plug_room)
        x, y = room.beside_tall if room else (0.0, 0.0)
        for courtyard in footprint.courtyards:
            for box in upright_boxes(courtyard):
                yield Box(box.x0 - x, box.y0 - y, box.x1 + x, box.y1 + y)


def _from_the_top(box: Box) -> tuple[float, float, float, float]:
    return box.y0, box.y1, box.x0, box.x1


def _largest(whole: Box, boxes: Sequence[Box]) -> Box:
    """Every pair of a left and a right side that could still win, and between them the highest gap."""
    best, most = Box(whole.x0, whole.y0, whole.x0, whole.y0), 0.0
    lefts = sorted({whole.x0, *(box.x1 for box in boxes if whole.x0 < box.x1 < whole.x1)})
    rights = sorted({whole.x1, *(box.x0 for box in boxes if whole.x0 < box.x0 < whole.x1)}, reverse=True)
    for left in lefts:
        beside = [box for box in boxes if box.x1 > left + EPSILON]
        for right in rights:
            if (right - left) * whole.height <= most:
                break  # the ones after it are narrower still
            top, bottom = _highest_gap(whole, [box for box in beside if box.x0 < right - EPSILON])
            if (right - left) * (bottom - top) > most:
                best, most = Box(left, top, right, bottom), (right - left) * (bottom - top)
    return best


def _highest_gap(whole: Box, boxes: Sequence[Box]) -> tuple[float, float]:
    """The highest strip between ``boxes``, which come from the top down; the upper one of two equal ones."""
    start, found = whole.y0, (whole.y0, whole.y0)
    for upper, lower in (*((box.y0, box.y1) for box in boxes), (whole.y1, whole.y1)):
        end = min(upper, whole.y1)
        if end - start > found[1] - found[0]:
            found = (start, end)
        start = max(start, lower)
    return found
