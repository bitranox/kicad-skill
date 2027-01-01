"""Where a table goes on a board's silkscreen: the free rectangle with the fewest holes under its letters.

The room is looked up in a grid of squares :data:`TABLE_STEP` wide over the board, each square free or not; a board of
more than :data:`MOST_CELLS` of them is refused. The :data:`MOST_TABLE_PLACES` free places nearest the middle of the
board are looked at, :data:`STEP` apart, and the one with the fewest holes under its letters wins, then the nearest. The
table moves as a whole and is always upright.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from itertools import accumulate, product
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.geometry import Side
from kicad_skill.domain.pcb.polygon import Box, Point
from kicad_skill.domain.pcb.text_area import PlacedText, TextKind, union
from kicad_skill.domain.pcb.text_holes import NO_CUT, Cut, lettering
from kicad_skill.domain.pcb.text_request import TextsError
from kicad_skill.domain.pcb.text_table import drawn_table

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence

    from kicad_skill.domain.pcb.text_area import TextArea
    from kicad_skill.domain.pcb.text_holes import Lettering
    from kicad_skill.domain.pcb.text_request import TextTable
    from kicad_skill.domain.pcb.text_table import TableDrawing

__all__ = ["MOST_CELLS", "MOST_TABLE_PLACES", "STEP", "TABLE_STEP", "PlacedTable", "place_table"]

#: The width of the squares a table's room is looked up in, mm.
TABLE_STEP = 0.5
#: The most squares looked at on one side: a board of half a metre by half a metre.
MOST_CELLS = 1_000_000
#: The most places the table is tried at, those nearest the middle of the board.
MOST_TABLE_PLACES = 50_000
#: How far apart the places tried for a text or the table lie, mm.
STEP = 0.1
_CELL = 0.05  # the squares the letters of the table are drawn in to look for holes under them
_EPSILON = 1e-6
_DECIMALS = 4  # of a millimetre, in a written position


@dataclass(frozen=True)
class PlacedTable:
    """The table with its place: the box round its ink, its texts and the middle of its lines."""

    side: Side
    box: Box
    texts: tuple[PlacedText, ...]
    lines: tuple[tuple[Point, Point], ...]
    over_via: bool


def place_table(area: TextArea, asked: TextTable, side: Side) -> PlacedTable | None:
    """The table on the free rectangle of ``side`` with the fewest holes under its letters; ``None`` when none is free.

    Raises:
        TextsError: the board is too large to look for one.
    """
    drawing = drawn_table(asked.groups, area.limits, side)
    limits, justify = area.limits, {"left"} if side is Side.FRONT else {"left", "mirror"}
    height, pen = limits.min_height, limits.min_pen
    letters = [lettering(cell.text, height, pen, justify, angle=0.0) for cell in drawing.texts]
    box = _best_rectangle(area, drawing, letters, side)
    if box is None:
        return None
    texts: list[PlacedText] = []
    for cell, says in zip(drawing.texts, letters, strict=True):
        x, y = round(box.x0 + cell.anchor.x, _DECIMALS), round(box.y0 + cell.anchor.y, _DECIMALS)
        there = Box(says.ink.x0 + x, says.ink.y0 + y, says.ink.x1 + x, says.ink.y1 + y)
        cut = area.holes.under(says, Point(x, y), side)
        texts.append(PlacedText(TextKind.TABLE, "table", cell.text, side, Point(x, y), 0.0, there, cut=cut))
    lines = tuple((_moved(a, box), _moved(b, box)) for a, b in drawing.lines)
    return PlacedTable(side, box, tuple(texts), lines, area.room.over_via(box, side))


def _moved(point: Point, box: Box) -> Point:
    return Point(round(point.x + box.x0, _DECIMALS), round(point.y + box.y0, _DECIMALS))


def _best_rectangle(area: TextArea, drawing: TableDrawing, letters: Sequence[Lettering], side: Side) -> Box | None:
    """The free place for ``drawing`` with the fewest holes under its ``letters``, then nearest the board's middle."""
    if area.outline is None:
        return None
    board = area.outline.box
    if int(board.width / TABLE_STEP) * int(board.height / TABLE_STEP) > MOST_CELLS:
        size = f"{board.width:g} x {board.height:g} mm"
        raise TextsError([f"table: the board is {size}, too large to look for a free place; leave the table out"])
    under = _UnderTable(area, drawing, letters, side)
    best: tuple[Cut, float] | None = None
    found: Box | None = None
    tried = 0
    for boxes in _free_rectangles(area, drawing, side):
        holes = under.holes_near(union(boxes))
        for box in boxes:
            cut = under.cut(box, holes, None if best is None else best[0])
            rank = cut, math.dist((box.centre.x, box.centre.y), (board.centre.x, board.centre.y))
            if (best is None or rank < best) and not area.labels_without_place([area.block(box, side)]):
                best, found = rank, box
        tried += len(boxes)
        if tried >= MOST_TABLE_PLACES or (best is not None and best[0] == NO_CUT):
            break
    return found


class _UnderTable:
    """The holes under the letters of a table, told for one place after the other.

    The letters are drawn once into squares :data:`_CELL` wide, so a hole at a place is one look into them.
    """

    def __init__(self, area: TextArea, drawing: TableDrawing, letters: Sequence[Lettering], side: Side) -> None:
        self._holes, self._side = area.holes, side
        self._letters = tuple(zip((cell.anchor for cell in drawing.texts), letters, strict=True))
        self._drawn: dict[float, dict[tuple[int, int], Cut]] = {}

    def holes_near(self, box: Box) -> list[tuple[Point, dict[tuple[int, int], Cut]]]:
        """Each hole that reaches into ``box``, with the squares of the table it must not lie in."""
        return [(centre, self._squares(radius)) for centre, radius in self._holes.near(box, self._side)]

    def cut(self, box: Box, holes: Iterable[tuple[Point, dict[tuple[int, int], Cut]]], most: Cut | None) -> Cut:
        """What ``holes`` do to the letters with the table at ``box``; not counted further once past ``most``."""
        total = NO_CUT
        for centre, squares in holes:
            hit = squares.get((round((centre.x - box.x0) / _CELL), round((centre.y - box.y0) / _CELL)))
            if hit is not None:
                total += hit
                if most is not None and most < total:
                    break
        return total

    def _squares(self, radius: float) -> dict[tuple[int, int], Cut]:
        if radius not in self._drawn:
            squares: dict[tuple[int, int], Cut] = {}
            for anchor, says in self._letters:
                for square, hit in says.squares(anchor, radius, _CELL).items():
                    squares[square] = squares.get(square, NO_CUT) + hit
            self._drawn[radius] = squares
        return self._drawn[radius]


def _free_rectangles(area: TextArea, drawing: TableDrawing, side: Side) -> Iterator[list[Box]]:
    """The free places for ``drawing``, :data:`STEP` apart, those that begin in one square together, nearest first."""
    if area.outline is None:
        return
    board = area.outline.box
    columns, rows = int(board.width / TABLE_STEP), int(board.height / TABLE_STEP)
    taken = _summed(area, board, side, (columns, rows))
    across = [_spans(drawing.width, column, columns) for column in range(columns)]
    down = [_spans(drawing.height, row, rows) for row in range(rows)]
    middle = (board.width - drawing.width) / 2, (board.height - drawing.height) / 2

    def far(square: tuple[int, int]) -> float:
        return math.dist([(at + 0.5) * TABLE_STEP for at in square], middle)

    for column, row in sorted(product(range(columns), range(rows)), key=far):
        boxes = [
            Box(board.x0 + x, board.y0 + y, board.x0 + x + drawing.width, board.y0 + y + drawing.height)
            for (x, right), (y, low) in product(across[column], down[row])
            if not taken[low][right] - taken[row][right] - taken[low][column] + taken[row][column]
        ]
        if boxes:
            yield boxes


def _spans(length: float, square: int, squares: int) -> list[tuple[float, int]]:
    """Where a side of ``length`` can begin in ``square``, and the square after the last it reaches into then."""
    begins = [square * TABLE_STEP + step * STEP for step in range(round(TABLE_STEP / STEP))]
    ends = [(begin, math.ceil((begin + length) / TABLE_STEP - _EPSILON)) for begin in begins]
    return [(begin, end) for begin, end in ends if end <= squares]


def _summed(area: TextArea, board: Box, side: Side, size: tuple[int, int]) -> list[list[int]]:
    """How many squares up to each corner of the grid are not free: the ones in a rectangle are told by its corners."""
    columns, rows = size
    sums = [[0] * (columns + 1)]
    for row in range(rows):
        y = board.y0 + row * TABLE_STEP
        squares = (
            Box(x, y, x + TABLE_STEP, y + TABLE_STEP) for x in (board.x0 + c * TABLE_STEP for c in range(columns))
        )
        here = accumulate((not area.free(square, side) for square in squares), initial=0)
        sums.append([above + now for above, now in zip(sums[-1], here, strict=True)])
    return sums
