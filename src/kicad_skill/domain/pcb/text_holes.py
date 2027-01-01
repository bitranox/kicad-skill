"""Which drilled holes lie under the strokes of a silkscreen text.

A hole takes the print away where it lies, whether the solder mask covers it or not: a letter loses a piece, and a minus
with a gap in its middle reads as two. :class:`Holes` counts them for a text at a place. A hole counts when it reaches
the pen's line itself; one between two strokes of a letter does no harm.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from itertools import product
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.board_ink import grown
from kicad_skill.domain.pcb.frame import turn
from kicad_skill.domain.pcb.geometry import Side
from kicad_skill.domain.pcb.polygon import Box, Point, point_segment_distance
from kicad_skill.domain.pcb.silk_room import Grid
from kicad_skill.domain.pcb.stroke_font import SIGNS, Stroke, text_strokes
from kicad_skill.domain.pcb.texts import ink_box
from kicad_skill.domain.schematic.lint import drawn_text

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator

    from kicad_skill.domain.pcb.geometry import BoardGeometry

__all__ = ["NO_CUT", "Cut", "Holes", "Lettering", "lettering"]

_EPSILON = 1e-6


@dataclass(frozen=True, order=True)
class Cut:
    """What the holes do to a text, the harmless first: whether one hits the middle of a sign, and how many hit it."""

    sign: bool = False
    holes: int = 0

    def __add__(self, other: Cut) -> Cut:
        return Cut(self.sign or other.sign, self.holes + other.holes)


#: No hole under it.
NO_CUT = Cut()


@dataclass(frozen=True)
class Lettering:
    """A text's strokes about its anchor, turned as it lies on the board.

    Attributes:
        strokes: the pen's lines; empty when a glyph's are not known.
        ink: the box round its ink.
        pen: the stroke width, mm.
        has_sign: it says one of :data:`~kicad_skill.domain.pcb.stroke_font.SIGNS`.
    """

    strokes: tuple[Stroke, ...]
    ink: Box
    pen: float
    has_sign: bool

    def hit(self, hole: Point, radius: float) -> Cut:
        """What one hole of ``radius`` does whose centre is ``hole`` from the anchor; of unknown strokes, the worst."""
        if not self.strokes:
            return Cut(self.has_sign, 1) if grown(self.ink, radius).contains(hole) else NO_CUT
        reach = radius + self.pen / 2 - _EPSILON
        met = [stroke for stroke in self.strokes if point_segment_distance(hole, stroke.a, stroke.b) < reach]
        return Cut(any(stroke.sign for stroke in met), int(bool(met)))

    def squares(self, at: Point, radius: float, width: float) -> dict[tuple[int, int], Cut]:
        """What a hole of ``radius`` does in each square of a raster ``width`` wide, this text's anchor ``at``.

        A square is named by its middle in widths; a hole in one that is missing does no harm.
        """
        if not self.strokes:
            box = grown(self.ink, radius)
            return dict.fromkeys(
                _raster(Box(box.x0 + at.x, box.y0 + at.y, box.x1 + at.x, box.y1 + at.y), width), Cut(self.has_sign, 1)
            )
        reach = radius + self.pen / 2 - _EPSILON
        found: dict[tuple[int, int], Cut] = {}
        for stroke in self.strokes:
            a, b = Point(stroke.a.x + at.x, stroke.a.y + at.y), Point(stroke.b.x + at.x, stroke.b.y + at.y)
            for square in _raster(grown(Box.around((a, b)), reach), width):
                known = found.get(square)
                if known is not None and known.sign >= stroke.sign:
                    continue
                if point_segment_distance(Point(square[0] * width, square[1] * width), a, b) < reach:
                    found[square] = Cut(stroke.sign, 1)
        return found


def _raster(box: Box, width: float) -> Iterator[tuple[int, int]]:
    """The squares whose middle lies in ``box``."""
    columns = range(math.ceil(box.x0 / width), math.floor(box.x1 / width) + 1)
    return product(columns, range(math.ceil(box.y0 / width), math.floor(box.y1 / width) + 1))


def lettering(text: str, height: float, pen: float, justify: Collection[str], *, angle: float) -> Lettering:
    """The one-line ``text`` turned by ``angle``, about its anchor."""
    ink = Box.around(
        _turned(corner, angle) for corner in ink_box(text, (height, height), pen, justify).polygon().points
    )
    strokes = text_strokes(text, (height, height), pen, justify) or ()
    turned = tuple(Stroke(_turned(s.a, angle), _turned(s.b, angle), s.sign) for s in strokes)
    return Lettering(turned, ink, pen, not SIGNS.isdisjoint(drawn_text(text)))


def _turned(point: Point, angle: float) -> Point:
    return Point(*turn((point.x, point.y), angle)) if angle else point


class Holes:
    """The holes of a board's vias and pads that open on each side, found by where they are.

    Example:
        >>> from kicad_skill.domain.pcb.geometry import read_board
        >>> via = '(via (at 5 5) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu"))'
        >>> holes = Holes(read_board(f"(kicad_pcb {via})"))
        >>> minus = lettering("-", 1.0, 0.15, (), angle=0.0)
        >>> holes.under(minus, Point(5, 5), Side.FRONT).holes, holes.under(minus, Point(5, 9), Side.FRONT).holes
        (1, 0)
    """

    def __init__(self, board: BoardGeometry) -> None:
        self._sides: dict[Side, Grid[tuple[Point, float]]] = {side: Grid() for side in Side}
        for via in board.vias:
            for side in Side:
                if f"{side.value}.Cu" in via.layers:
                    self._add(side, via.position, via.drill / 2)
        for part in board.footprints:
            for pad in part.pads:
                if pad.drill is not None:
                    for side in Side:
                        self._add(side, pad.centre, max(pad.drill) / 2)

    def _add(self, side: Side, centre: Point, radius: float) -> None:
        self._sides[side].add(_round(centre, radius), (centre, radius))

    def near(self, box: Box, side: Side) -> Iterator[tuple[Point, float]]:
        """Each hole that reaches into ``box``: its centre and radius, once."""
        return iter(dict.fromkeys(self._sides[side].near(box)))

    def under(self, text: Lettering, anchor: Point, side: Side) -> Cut:
        """What the holes do to ``text`` at ``anchor``."""
        ink = text.ink
        there = Box(ink.x0 + anchor.x, ink.y0 + anchor.y, ink.x1 + anchor.x, ink.y1 + anchor.y)
        cut = NO_CUT
        for centre, radius in self.near(there, side):
            cut += text.hit(Point(centre.x - anchor.x, centre.y - anchor.y), radius)
        return cut


def _round(centre: Point, radius: float) -> Box:
    return Box(centre.x - radius, centre.y - radius, centre.x + radius, centre.y + radius)
