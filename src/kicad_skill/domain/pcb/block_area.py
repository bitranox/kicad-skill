"""The area a block of a board is routed in: its parts' courtyards grown by a margin, inside the board outline.

``route-blocks`` routes each schematic block on a temporary board whose outline is this area, so the router keeps
the block's copper inside it. The area is the union of the block's courtyards, each grown by ``margin``, cut back
to the board. Where the parts stand apart that union falls into pieces, and no net can be routed from one to another;
the area is then the convex hull of all the block's courtyards instead, grown and cut back the same way. It still has
several pieces when the board's edge or a slot parts the hull: then a net with pads in two of them stays open.

It is found on a grid of :data:`STEP` mm. A cell is filled when its centre lies within ``margin`` plus half a cell
diagonal of a courtyard, so every point within ``margin`` of a courtyard lies in a filled cell; a cell is kept only
when its four corners lie inside the board outline and outside every cut-out, so the area never reaches past the
board. Each cluster of cells is one piece, traced as an outline whose edges run along the axes. A hole inside a
cluster is filled in, and a cluster standing in that hole is part of the piece round it, so no piece lies inside
another. A cut-out of the board inside a piece is therefore inside the outline too: :func:`~.cut_out.cut_out` writes
it into the cut-out board as a hole of its own. So the area covers the grown courtyards (or their grown hull) and
reaches at most about two cells past them, and the board's edge can stand up to one cell further in than it is, which
only keeps the router's copper further from the real edge.

The margin may not be smaller than :func:`margin_floor`, the board's copper edge clearance plus one track width of
its Default net class: below that the router's tracks run along the area's edge closer than the board allows to
pads that sit at the edge of the block. Measured on an SMD board (2026-12-20): margin 0 gave
``copper_edge_clearance`` errors on the cut-out, the floor (0.3 + 0.4 mm) none naming routed copper.

Cost: one byte per grid cell plus two rows of corner bytes; the grid is refused past :data:`MAX_CELLS` before any
is allocated (a 200 x 200 mm block at :data:`STEP`), and each courtyard is measured only over the cells of its own
box. Tracing holds one entry per edge of the area's outline, which grows with its perimeter, not its area.

Example:
    >>> from kicad_skill.domain.pcb.geometry import read_board
    >>> board = read_board('''(kicad_pcb (gr_rect (start 0 0) (end 30 20) (layer "Edge.Cuts"))
    ...   (footprint "X" (layer "F.Cu") (at 10 10) (property "Reference" "R1" (at 0 0) (layer "F.Fab"))
    ...     (fp_rect (start -1 -1) (end 1 1) (layer "F.CrtYd"))))''')
    >>> (piece,) = block_area(board, ["R1"], margin=0.5)
    >>> box = piece.box
    >>> 8.3 < box.x0 <= 8.5 and 11.5 <= box.x1 < 11.7
    True
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.cell_outline import Grid, outer_loops
from kicad_skill.domain.pcb.keep_clear import track_gaps
from kicad_skill.domain.pcb.polygon import Box, Point, Polygon, convex_hull, point_polygon_distance
from kicad_skill.domain.routing.steer import default_class_width

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry

__all__ = ["DEFAULT_TRACK_WIDTH", "MAX_CELLS", "STEP", "BlockAreaError", "area_margin", "block_area", "margin_floor"]

#: Grid pitch the area is found on, mm.
STEP = 0.1
#: The most grid cells an area may span: a 200 x 200 mm block at :data:`STEP`.
MAX_CELLS = 4_000_000
#: KiCad's Default net class track width, mm, for a project that names none.
DEFAULT_TRACK_WIDTH = 0.2

_HALF_DIAGONAL = STEP * math.sqrt(2) / 2


class BlockAreaError(ValueError):
    """The block has no area to be routed in, or the margin asked for is no number or below the floor."""


def margin_floor(project: str | None) -> float:
    """The smallest margin a block's area may have: the copper edge clearance plus the Default class track width.

    Both are read from the ``.kicad_pro`` text; what it does not set keeps KiCad's defaults.

    Example:
        >>> rules = '"board": {"design_settings": {"rules": {"min_copper_edge_clearance": 0.3}}}'
        >>> classes = '"net_settings": {"classes": [{"name": "Default", "track_width": 0.4}]}'
        >>> margin_floor("{" + rules + ", " + classes + "}")
        0.7
    """
    # KiCad writes a width of 0 for "not set"
    return round(track_gaps(project).edge + (default_class_width(project) or DEFAULT_TRACK_WIDTH), 6)


def area_margin(project: str | None, given: float | None) -> float:
    """The margin to grow a block's courtyards by: ``given``, or the floor when none is given.

    Raises:
        BlockAreaError: ``given`` is not a finite number, or is below :func:`margin_floor`.
    """
    floor = margin_floor(project)
    if given is None:
        return floor
    if not math.isfinite(given):
        raise BlockAreaError(f"a margin of {given} mm is not a finite number of mm")
    if given < floor:
        raise BlockAreaError(
            f"a margin of {given} mm is below the board's floor of {floor} mm "
            "(its copper edge clearance plus one Default track width)"
        )
    return given


def _frame(courtyards: Sequence[Polygon], reach: float) -> Box:
    box = Box.around(point for polygon in courtyards for point in polygon.points)
    return Box(box.x0 - reach, box.y0 - reach, box.x1 + reach, box.y1 + reach)


def _filled(courtyards: Sequence[Polygon], frame: Box, reach: float) -> Grid:
    nx, ny = math.ceil(frame.width / STEP), math.ceil(frame.height / STEP)
    if nx * ny > MAX_CELLS:
        side = math.sqrt(MAX_CELLS) * STEP
        raise BlockAreaError(
            f"the block spans {frame.width:.0f} x {frame.height:.0f} mm, more than this check reads: "
            f"{side * side:.0f} mm2 at most (a square of {side:.0f} x {side:.0f} mm)"
        )
    grid = [bytearray(nx) for _ in range(ny)]
    for polygon in courtyards:
        box = polygon.box
        i0, i1 = max(0, int((box.x0 - reach - frame.x0) / STEP)), min(nx - 1, int((box.x1 + reach - frame.x0) / STEP))
        j0, j1 = max(0, int((box.y0 - reach - frame.y0) / STEP)), min(ny - 1, int((box.y1 + reach - frame.y0) / STEP))
        for j in range(j0, j1 + 1):
            row, y = grid[j], frame.y0 + (j + 0.5) * STEP
            for i in range(i0, i1 + 1):
                if not row[i] and point_polygon_distance(Point(frame.x0 + (i + 0.5) * STEP, y), polygon) <= reach:
                    row[i] = 1
    return grid


def _on_board(board: BoardGeometry, point: Point) -> bool:
    outline = board.outline
    return outline is not None and outline.contains(point) and not any(c.contains(point) for c in board.cutouts)


def _clip(grid: Grid, frame: Box, board: BoardGeometry) -> None:
    """Empty every filled cell with a corner off the board.

    Each corner is judged once, and only two rows of corners are held (0 not judged yet, 1 on the board, 2 off it),
    so the clip adds one row's bytes to the grid's, whatever the block's size.
    """

    def on_board(corners: bytearray, i: int, j: int) -> bool:
        if not corners[i]:
            corners[i] = 1 if _on_board(board, Point(frame.x0 + i * STEP, frame.y0 + j * STEP)) else 2
        return corners[i] == 1

    width = len(grid[0]) + 1 if grid else 0
    top, bottom = bytearray(width), bytearray(width)
    for j, row in enumerate(grid):
        for i in range(len(row)):
            if row[i] and not (
                on_board(top, i, j)
                and on_board(top, i + 1, j)
                and on_board(bottom, i, j + 1)
                and on_board(bottom, i + 1, j + 1)
            ):
                row[i] = 0
        top, bottom = bottom, bytearray(width)


def _start(piece: Polygon) -> Point:
    """A point half a cell along the first edge of ``piece``.

    Another piece's outline may meet this one at a grid corner, never inside a cell's edge, so the point lies plainly
    inside or outside every other piece.
    """
    (a, b), half = piece.points[:2], STEP / 2
    along = half / math.dist((a.x, a.y), (b.x, b.y))
    return Point(a.x + (b.x - a.x) * along, a.y + (b.y - a.y) * along)


def _pieces(board: BoardGeometry, courtyards: Sequence[Polygon], margin: float) -> tuple[Polygon, ...]:
    """The union of ``courtyards`` grown by ``margin`` and cut to the board, largest piece first, none in another."""
    reach = margin + _HALF_DIAGONAL
    frame = _frame(courtyards, reach)
    grid = _filled(courtyards, frame, reach)
    _clip(grid, frame, board)
    traced = [
        Polygon(tuple(Point(frame.x0 + i * STEP, frame.y0 + j * STEP) for i, j in loop)) for loop in outer_loops(grid)
    ]
    kept: list[Polygon] = []
    for piece in sorted(traced, key=lambda piece: -piece.area):
        if not any(outer.contains(_start(piece)) for outer in kept):
            kept.append(piece)
    return tuple(kept)


def block_area(board: BoardGeometry, members: Collection[str], *, margin: float) -> tuple[Polygon, ...]:
    """The area of the block made of the parts ``members``: one polygon per piece, the largest first.

    One piece wherever the parts can be joined on the board (see the module text).

    Args:
        board: the board.
        members: the references of the block's parts.
        margin: how far the area reaches past each courtyard, mm.

    Raises:
        BlockAreaError: a member is not on the board, no member has a courtyard, the board has no outline, the block
            spans more than :data:`MAX_CELLS`, or no part of the area lies on the board.
    """
    found = {fp.reference: fp for fp in board.footprints if fp.reference in members}
    missing = sorted(set(members) - set(found))
    if missing:
        raise BlockAreaError(f"the board has no part {', '.join(missing)}")
    if board.outline is None:
        raise BlockAreaError("the board has no outline to cut the block's area to")
    courtyards = [polygon for fp in found.values() for polygon in fp.courtyards]
    if not courtyards:
        raise BlockAreaError("no part of the block has a courtyard")
    pieces = _pieces(board, courtyards, margin)
    if len(pieces) > 1:
        pieces = _pieces(board, [convex_hull(point for polygon in courtyards for point in polygon.points)], margin)
    if not pieces:
        raise BlockAreaError("no part of the block's area lies on the board")
    return pieces
