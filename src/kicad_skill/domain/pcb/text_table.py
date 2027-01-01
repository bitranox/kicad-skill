"""A table of silkscreen texts drawn to size: its lines and texts in its own frame, before it has a place.

The first column holds the group names, each in the first row of its group; the others hold the rows. A frame, a line
between the columns and one between the groups are drawn; a row is as high as its own tallest glyphs. Between
ink and ink there is the silk clearance and :data:`GLYPH_ROOM`, for the glyphs that reach a little past their measured
box (``Q`` and ``4``, see :mod:`kicad_skill.domain.pcb.texts`).
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import accumulate, islice
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.geometry import Side
from kicad_skill.domain.pcb.polygon import Point
from kicad_skill.domain.pcb.texts import INK_SLACK, ink_box

if TYPE_CHECKING:
    from kicad_skill.domain.pcb.silk import SilkLimits
    from kicad_skill.domain.pcb.text_request import TableGroup

__all__ = ["GLYPH_ROOM", "TableDrawing", "TableText", "drawn_table"]

GLYPH_ROOM = 0.1  # text heights


@dataclass(frozen=True)
class TableText:
    """One cell's text: its anchor, from which it runs to the reader's right."""

    text: str
    anchor: Point


@dataclass(frozen=True)
class TableDrawing:
    """A table with its outer corner of least x and y at the origin, as it lies on the board (mirrored on the back).

    Attributes:
        width: its extent along x, the frame's ink included, mm.
        height: its extent along y.
        texts: every cell that says something, group by group.
        lines: the middle of every line's pen, end to end.
    """

    width: float
    height: float
    texts: tuple[TableText, ...]
    lines: tuple[tuple[Point, Point], ...]


def drawn_table(groups: tuple[TableGroup, ...], limits: SilkLimits, side: Side) -> TableDrawing:
    """``groups`` drawn in the smallest size ``limits`` allow, for ``side``."""
    size, pen = (limits.min_height, limits.min_height), limits.min_pen
    room = limits.clearance + INK_SLACK + GLYPH_ROOM * limits.min_height
    cells = [("" if at else group.name, *row) for group in groups for at, row in enumerate(group.rows)]
    inks = {text: ink_box(text, size, pen, {"left"}) for row in cells for text in row if text}
    columns = [max(inks[text].width for text in column if text) for column in zip(*cells, strict=True)]
    edges = list(accumulate((width + 2 * room + pen for width in columns), initial=pen / 2))  # each line's middle
    levels, texts = [pen / 2], list[TableText]()
    rows = iter(cells)
    for group in groups:
        y = levels[-1] + pen / 2
        for row in islice(rows, len(group.rows)):
            said = [(text, x) for text, x in zip(row, edges, strict=False) if text]
            middle = y + room - min(inks[text].y0 for text, _ in said)
            texts += [TableText(text, Point(x + pen / 2 + room - inks[text].x0, middle)) for text, x in said]
            y = middle + max(inks[text].y1 for text, _ in said)
        levels.append(y + room + pen / 2)
    width, height = edges[-1] + pen / 2, levels[-1] + pen / 2
    lines = [(Point(x, levels[0]), Point(x, levels[-1])) for x in edges]
    lines += [(Point(edges[0], y), Point(edges[-1], y)) for y in levels]
    if side is Side.BACK:
        texts = [TableText(t.text, _mirrored(t.anchor, width)) for t in texts]
        lines = [(_mirrored(start, width), _mirrored(end, width)) for start, end in lines]
    return TableDrawing(width, height, tuple(texts), tuple(lines))


def _mirrored(point: Point, width: float) -> Point:
    return Point(width - point.x, point.y)
