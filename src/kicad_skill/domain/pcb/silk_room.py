"""Where on a board there is room for more silkscreen text: the free-room test the labels are placed with.

:func:`read_room` reads a board once; :class:`SilkRoom` then answers for any box of ink and side, as often as asked.
What is in the way is kept in squares of a grid (:class:`Grid`), so a question looks only at what is near the box, not
at every pad, via and line of the board.

What a text keeps clear of, on its side:

* pads, vias the mask leaves open and every other opening of the mask, by the clearance. KiCad's ``silk_over_copper``
  reports only an overlap (measured on 10.0.8 for pads, vias and mask drawings alike); the clearance is the fab's, which
  clips silkscreen off open copper and gets no closer to it with its print than to a pad,
* other silkscreen, by the clearance and :data:`~kicad_skill.domain.pcb.texts.INK_SLACK` (``silk_overlap``); reference
  labels are left to the caller, who moves them,
* what the parts cover once they are fitted (:meth:`~kicad_skill.domain.pcb.geometry.FootprintView.covers`), and the
  board's edge and cut-outs.

The distance is measured to the line or the filled shape itself. Pads, vias and the parts' own silkscreen are taken as
the boxes round them, line by line.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Generic, TypeVar

from kicad_skill.domain.pcb.board_ink import Area, Strip, board_ink, grown
from kicad_skill.domain.pcb.geometry import Side
from kicad_skill.domain.pcb.lint_support import pad_sides
from kicad_skill.domain.pcb.polygon import (
    Box,
    Polygon,
    boundary_distance,
    polygon_inside,
    polygons_overlap,
    segment_distance,
)
from kicad_skill.domain.pcb.texts import INK_SLACK

if TYPE_CHECKING:
    from collections.abc import Iterator

    from kicad_skill.domain.pcb.board_ink import BoardInk, Shape
    from kicad_skill.domain.pcb.geometry import BoardGeometry
    from kicad_skill.domain.sexpr import Span

__all__ = ["Grid", "SilkRoom", "apart", "read_room"]

_EPSILON = 1e-6
_CELL = 2.0  # mm, about a label's length: a label looks at four to six squares
_MOST_CELLS = 1024  # an item over more squares than this is kept apart and always looked at

_Item = TypeVar("_Item")


def apart(first: Box, second: Box) -> bool:
    """The two boxes share no area; touching counts as apart.

    Example:
        >>> apart(Box(0, 0, 1, 1), Box(1, 0, 2, 1)), apart(Box(0, 0, 1, 1), Box(0.9, 0, 2, 1))
        (True, False)
    """
    return (
        first.x1 <= second.x0 + _EPSILON
        or second.x1 <= first.x0 + _EPSILON
        or first.y1 <= second.y0 + _EPSILON
        or second.y1 <= first.y0 + _EPSILON
    )


class Grid(Generic[_Item]):
    """Items filed under the squares their boxes touch, so those near a box are found without looking at the rest.

    Example:
        >>> grid: Grid[str] = Grid()
        >>> grid.add(Box(0, 0, 1, 1), "near")
        >>> grid.add(Box(50, 50, 51, 51), "far")
        >>> list(grid.near(Box(0.5, 0.5, 1.5, 1.5)))
        ['near']
    """

    def __init__(self) -> None:
        self._cells: defaultdict[tuple[int, int], list[tuple[Box, _Item]]] = defaultdict(list)
        self._wide: list[tuple[Box, _Item]] = []

    def add(self, box: Box, item: _Item) -> None:
        """File ``item``, which lies within ``box``."""
        cells = self._touched(box)
        for held in (self._wide,) if cells is None else (self._cells[cell] for cell in cells):
            held.append((box, item))

    def near(self, box: Box) -> Iterator[_Item]:
        """Every item whose box shares area with ``box``; one over several squares may come more than once."""
        cells = self._touched(box)
        held = self._cells.values() if cells is None else (self._cells[c] for c in cells if c in self._cells)
        for listed in (self._wide, *held):
            for other, item in listed:
                if not apart(box, other):
                    yield item

    @staticmethod
    def _touched(box: Box) -> list[tuple[int, int]] | None:
        """The squares ``box`` touches; ``None`` for too many, or for a box that is not finite."""
        if not (box.width / _CELL + 2) * (box.height / _CELL + 2) <= _MOST_CELLS:
            return None
        columns = range(math.floor(box.x0 / _CELL), math.floor(box.x1 / _CELL) + 1)
        rows = range(math.floor(box.y0 / _CELL), math.floor(box.y1 / _CELL) + 1)
        return [(column, row) for column in columns for row in rows]


@dataclass(frozen=True, slots=True)
class _Kept:
    """A shape and how far the ink stays off it; ``None`` for one taken as the box it is filed under."""

    shape: Shape | None
    reach: float = 0.0

    def in_the_way(self, ink: Box) -> bool:
        """The ink comes nearer than ``reach``. It is only asked for ink that meets the box this is filed under."""
        if self.shape is None:
            return True
        if isinstance(self.shape, Area):
            # Its edge is filed as strips of its own, so ink that meets none of them is all inside or all outside.
            return self.shape.polygon.contains(ink.centre)
        return _strip_distance(ink.polygon(), self.shape) < self.shape.half + self.reach - _EPSILON


def _strip_distance(ink: Polygon, strip: Strip) -> float:
    if ink.contains(strip.a):
        return 0.0
    return min(segment_distance(strip.a, strip.b, c, d) for c, d in ink.edges())


@dataclass(frozen=True)
class _SideRoom:
    """What stands in the way on one side."""

    blocked: Grid[_Kept] = field(default_factory=Grid[_Kept])
    tented: Grid[_Kept] = field(default_factory=Grid[_Kept])
    covers: Grid[tuple[str, Polygon]] = field(default_factory=Grid[tuple[str, Polygon]])
    ink: Grid[Shape] = field(default_factory=Grid["Shape"])


class SilkRoom:
    """The room a board has for silkscreen text (see the module text). Boxes are of ink, mm, on the board.

    Attributes:
        not_read: items on the silkscreen or the mask whose ink is unknown, so text may land on them.

    Example:
        >>> from kicad_skill.domain.pcb.geometry import read_board
        >>> from kicad_skill.domain.sexpr import spans
        >>> text = '''(kicad_pcb (gr_rect (start 0 0) (end 30 20) (layer "Edge.Cuts"))
        ...   (gr_line (start 5 5) (end 25 5) (stroke (width 0.2)) (layer "F.SilkS")))'''
        >>> room = read_room(read_board(text), spans(text), clearance=0.15, edge=0.3)
        >>> on_the_line, below_it = Box(10, 4.5, 12, 5.5), Box(10, 5.5, 12, 6.5)
        >>> room.free(on_the_line, Side.FRONT), room.free(on_the_line, Side.BACK), room.free(below_it, Side.FRONT)
        (False, True, True)
    """

    def __init__(self, board: BoardGeometry, ink: BoardInk, *, clearance: float, edge: float) -> None:
        self._board, self._edge, self._silk = board, edge, clearance + INK_SLACK
        self._sides = {side: _SideRoom() for side in Side}
        self.not_read = ink.not_read
        self._rim: Grid[None] = Grid()
        for polygon in (*((board.outline,) if board.outline is not None else ()), *board.cutouts):
            for a, b in polygon.edges():
                self._rim.add(Box.around((a, b)), None)
        self._keep_parts(clearance)
        self._keep_ink(ink, clearance)

    def _keep_parts(self, clearance: float) -> None:
        for fp in self._board.footprints:
            for side, outlines in fp.covered:
                for outline in outlines:
                    self._sides[side].covers.add(grown(outline.box, _EPSILON), (fp.reference, outline))
            for pad in fp.pads:
                for side in pad_sides(pad):
                    self._sides[side].blocked.add(grown(pad.outline.box, clearance), _Kept(None))

    def _keep_ink(self, ink: BoardInk, clearance: float) -> None:
        for via in ink.vias:
            for side in via.open:
                self._sides[side].blocked.add(grown(via.box, clearance), _Kept(None))
            for side in via.tented:
                self._sides[side].tented.add(via.box, _Kept(None))
        for side, shape in ink.openings:
            self._sides[side].blocked.add(grown(shape.box, clearance), _Kept(shape, clearance))
        silk = self._silk
        for side, shape in ink.drawn:
            self._sides[side].blocked.add(grown(shape.box, silk), _Kept(shape, silk))
            self._sides[side].ink.add(shape.box, shape)
        for side, line in ink.part_lines:
            self._sides[side].blocked.add(grown(line.box, silk), _Kept(None))
            self._sides[side].ink.add(line.box, line)
        for side, box in ink.part_texts:
            self._sides[side].blocked.add(grown(box, silk), _Kept(None))
            self._sides[side].ink.add(box, Area(box.polygon()))

    def free(self, ink: Box, side: Side) -> bool:
        """There is room for ``ink``: it is clear of everything, under no part and on the board."""
        return self.clear(ink, side) and self.off_parts(ink, side) and self.on_board(ink)

    def clear(self, ink: Box, side: Side) -> bool:
        """``ink`` keeps clear of open copper, the mask's openings and all silkscreen but the reference labels."""
        return not any(kept.in_the_way(ink) for kept in self._sides[side].blocked.near(ink))

    def add(self, ink: Box, side: Side) -> None:
        """Text put on the board since it was read: from now on it is in the way."""
        self._sides[side].blocked.add(grown(ink, self._silk), _Kept(None))
        self._sides[side].ink.add(ink, Area(ink.polygon()))

    def off_parts(self, ink: Box, side: Side) -> bool:
        """``ink`` lies under no part."""
        return next(self._over(ink, side), None) is None

    def parts_over(self, ink: Box, side: Side) -> tuple[str, ...]:
        """The parts that hide some of ``ink`` once they are fitted, each named once."""
        return tuple(dict.fromkeys(self._over(ink, side)))

    def _over(self, ink: Box, side: Side) -> Iterator[str]:
        polygon = ink.polygon()
        return (ref for ref, outline in self._sides[side].covers.near(ink) if polygons_overlap(polygon, outline))

    def on_board(self, ink: Box) -> bool:
        """``ink`` lies on the board, off its edge and every cut-out."""
        outline, polygon = self._board.outline, ink.polygon()
        if outline is None:
            return True
        if not any(True for _ in self._rim.near(grown(ink, self._edge + 2 * _EPSILON))):
            return outline.contains(ink.centre) and not any(cut.contains(ink.centre) for cut in self._board.cutouts)
        if not polygon_inside(polygon, outline) or boundary_distance(polygon, outline) < self._edge - _EPSILON:
            return False
        return all(
            not polygons_overlap(polygon, cut) and boundary_distance(polygon, cut) >= self._edge - _EPSILON
            for cut in self._board.cutouts
        )

    def over_via(self, ink: Box, side: Side) -> bool:
        """``ink`` lies over a via the mask covers: allowed, but the print may break at its rim."""
        return any(True for _ in self._sides[side].tented.near(ink))

    def across_ink(self, ink: Polygon, side: Side) -> bool:
        """``ink`` lies on other silkscreen, the reference labels left out."""
        return any(_meets(ink, shape) for shape in self._sides[side].ink.near(ink.box))


def _meets(ink: Polygon, shape: Shape) -> bool:
    if isinstance(shape, Area):
        return polygons_overlap(ink, shape.polygon)
    return _strip_distance(ink, shape) < shape.half - _EPSILON


def read_room(board: BoardGeometry, root: Span, *, clearance: float, edge: float) -> SilkRoom:
    """The room for silkscreen text on ``board``, whose text ``root`` is.

    Args:
        board: the board, as :func:`~kicad_skill.domain.pcb.geometry.read_board` reads it.
        root: the same board's text, as :func:`~kicad_skill.domain.sexpr.spans` reads it.
        clearance: what text keeps from silkscreen and from open copper, mm.
        edge: what it keeps from the board's edge and cut-outs, mm.

    Raises:
        FrameError: a coordinate or a size of a drawing is not a number.
    """
    return SilkRoom(board, board_ink(root), clearance=clearance, edge=edge)
