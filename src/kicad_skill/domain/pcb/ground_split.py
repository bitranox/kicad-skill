"""A second ground's pour outline, traced from the parts on that ground (rule 6, a split ground).

A board with two ground nets (an analog and a digital one, joined at one net tie) pours one ground over the
board and gives the other its own area. That area has to follow the parts on its ground: a box around them
takes in every part of the other ground that sits between them, and cuts the first ground's pour into
islands (measured on pwm-pump-controller, 2026-12-05: 59 to 151 orphaned stitching vias and 10 to 22 open
pads with a box, against 1 to 2 open pads with this outline).

The outline is found on a grid of :data:`STEP` mm over the board's box: every courtyard box of a part with a
pad on the ground is filled, gaps narrower than ``2 x`` :data:`CLOSE` are closed (grown by
``CLOSE + GROW``, then shrunk by ``CLOSE``), and each filled cluster is traced as one polygon. Its edges run
along the axes, corners mitred, never rounded: Freerouting drops a keep-out with rounded corners, and the
same outline feeds both routers. Holes inside a cluster are filled in. The grid covers the board's box, so a
piece never reaches past it; on an outline that is not a rectangle KiCad clips the fill to the board edge.

A part with pads on this ground and another (a net tie) adds only its pads on this ground, and the cells
nearer another ground's pad than any pad of this one are cut out, so the edge runs between a tie's pads.

The outline must not cut the other grounds' pour in two: an area that reaches from one board edge to the
other walls off what lies beyond it. A gap between two pieces is no way through when other nets' pads fill
it, since a pour cannot pass a pad closer than :data:`PASS` (measured on pwm-pump-controller, 2026-12-06: a
pin header and two resistors filled the one channel the outline left, and the digital pour stayed in two
pieces). So the check runs twice: on the outline alone (no pad of the other grounds enclosed or cut off),
and with every other net's copper pad as a wall, where the other grounds' pads that a pour without this
outline joins must stay joined (a ground pin its own part's close pins enclose is alone either way). When
it fails, one part of the ground is left outside the outline (its ground pad is then reached by a routed
track): the one whose leaving out passes both checks with the fewest pieces left, preferring a part that is
not an edge connector, then the fewest pads on the ground. On pwm-pump-controller that is the pot on the
top edge, while the input terminals on the bottom edge stay in.

Pieces can be joined (``join=``, off by default): a strip :data:`CORRIDOR` wide runs from the main piece (the one
holding an edge connector's ground pad, else the largest) to the nearest other piece, along the shortest way that
keeps its copper :data:`PASS` from every pad of another net, and then to the next nearest, the
joined pieces counting as the main one. A strip is kept only when the other grounds' pour stays whole with it
(the same two checks as above); a piece no kept strip reaches stays apart (``apart``), and so does every piece
farther than the limit. A piece left apart is not poured: its ground pads are reached by routed tracks, since a
pour piece joined to the rest only by a track is the split rule 6 forbids. A strip is ground copper, not a track:
it carries the return currents of the pieces it joins, so the ground's pour is one piece, which is what
``board pour-check`` asks of it.

Cost: one byte per grid cell, the board's area over ``STEP**2`` (an 80 x 40 mm board is 51,200 cells); each
spreading pass is linear in the cells whatever the distance, since it works on running sums, and each check
labels the free cells once, so a wall costs one labelling per part of the ground tried. Joining searches the cells
once per strip.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from itertools import accumulate
from math import hypot, inf
from typing import TYPE_CHECKING

from kicad_skill.domain.pcb.lint_support import natural
from kicad_skill.domain.pcb.polygon import Box, Point, Polygon
from kicad_skill.domain.pcb.roles import is_edge_connector

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Sequence

    from kicad_skill.domain.pcb.geometry import BoardGeometry, FootprintView

__all__ = ["CLOSE", "CORRIDOR", "GROW", "PASS", "STEP", "GroundOutline", "Joining", "ground_outline"]

#: Grid pitch the outline is traced on, mm.
STEP = 0.25
#: Gaps between parts narrower than twice this are closed, mm.
CLOSE = 2.0
#: How far the outline stands off the parts' courtyards, mm.
GROW = 1.0
#: How far another net's pad keeps a pour away when the outline is checked for a path, mm: the pour's
#: clearance (0.2 to 0.3 mm) plus half a strip of copper, so it passes only between pads 1 mm apart or more.
PASS = 0.5
#: Width of the strip of ground copper that joins two pieces, mm.
CORRIDOR = 2.0

_Grid = list[bytearray]
_Cell = tuple[int, int]
_STEPS = ((1, 0), (-1, 0), (0, 1), (0, -1))


@dataclass(frozen=True)
class Joining:
    """How the pieces of an outline are joined.

    Attributes:
        most: the longest strip made, mm; a piece farther from the joined ones stays apart.
        width: the strip's width, mm.

    Raises:
        ValueError: a limit or a width that is not positive.
    """

    most: float = inf
    width: float = CORRIDOR

    def __post_init__(self) -> None:
        if self.most <= 0 or self.width <= 0:
            raise ValueError(f"the limit and the width must be positive, got {self.most} and {self.width}")


def _spread(cells: Sequence[int], reach: int) -> bytearray:
    """1 where any cell within ``reach`` is set, by running sums."""
    total = [0, *accumulate(cells)]
    n = len(cells)
    return bytearray(1 if total[min(n, i + reach + 1)] - total[max(0, i - reach)] else 0 for i in range(n))


def _dilate(grid: _Grid, reach: int) -> _Grid:
    rows = [_spread(row, reach) for row in grid]
    columns = [_spread(column, reach) for column in zip(*rows, strict=True)]
    return [bytearray(row) for row in zip(*columns, strict=True)]


def _erode(grid: _Grid, reach: int) -> _Grid:
    """Shrink by ``reach``; cells past the grid's border count as filled, so a piece at the edge keeps it."""
    inverted = [bytearray(1 - c for c in row) for row in grid]
    return [bytearray(1 - c for c in row) for row in _dilate(inverted, reach)]


def _mark(grid: _Grid, frame: Box, boxes: Iterable[Box], value: int) -> None:
    """Set every cell a box touches to ``value``."""
    ny, nx = len(grid), len(grid[0])
    for box in boxes:
        i0, i1 = max(0, int((box.x0 - frame.x0) / STEP)), min(nx - 1, int((box.x1 - frame.x0) / STEP))
        for j in range(max(0, int((box.y0 - frame.y0) / STEP)), min(ny - 1, int((box.y1 - frame.y0) / STEP)) + 1):
            grid[j][i0 : i1 + 1] = bytes([value]) * max(0, i1 - i0 + 1)


def _fill(boxes: Iterable[Box], frame: Box) -> _Grid:
    grid = [bytearray(int(frame.width / STEP) + 1) for _ in range(int(frame.height / STEP) + 1)]
    _mark(grid, frame, boxes, 1)
    return grid


def _grown(box: Box, by: float) -> Box:
    return Box(box.x0 - by, box.y0 - by, box.x1 + by, box.y1 + by)


def _edges(grid: _Grid) -> dict[_Cell, _Cell]:
    """Every boundary edge of the filled cells, as corner to next corner, the filled side on the left."""
    ny, nx = len(grid), len(grid[0])

    def filled(i: int, j: int) -> bool:
        return 0 <= i < nx and 0 <= j < ny and bool(grid[j][i])

    step: dict[_Cell, _Cell] = {}
    for j in range(ny):
        for i in range(nx):
            if not grid[j][i]:
                continue
            if not filled(i, j - 1):
                step[(i, j)] = (i + 1, j)
            if not filled(i + 1, j):
                step[(i + 1, j)] = (i + 1, j + 1)
            if not filled(i, j + 1):
                step[(i + 1, j + 1)] = (i, j + 1)
            if not filled(i - 1, j):
                step[(i, j + 1)] = (i, j)
    return step


def _loops(step: dict[_Cell, _Cell]) -> list[list[_Cell]]:
    loops: list[list[_Cell]] = []
    while step:
        start = next(iter(step))
        loop, corner = [start], step.pop(start)
        while corner != start and corner in step:
            loop.append(corner)
            corner = step.pop(corner)
        loops.append(loop)
    return loops


def _signed_area(loop: Sequence[_Cell]) -> float:
    return sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(loop, [*loop[1:], loop[0]], strict=True)) / 2


def _corners(loop: Sequence[_Cell]) -> list[_Cell]:
    """Only the corners where the direction turns."""
    n = len(loop)
    turns: list[_Cell] = []
    for k in range(n):
        a, b, c = loop[k - 1], loop[k], loop[(k + 1) % n]
        if (b[0] - a[0]) * (c[1] - b[1]) != (b[1] - a[1]) * (c[0] - b[0]):
            turns.append(b)
    return turns


@dataclass(frozen=True)
class GroundOutline:
    """A ground's traced pour outline.

    Attributes:
        pieces: the outline, one closed polygon per cluster of the ground's parts.
        left_out: parts of the ground left outside it so the other grounds' pour stays one piece; their
            ground pads are reached by routed tracks.
        split: the outline still cuts the other grounds' pour in two, and no single part left out joins it.
        joined: how many strips join its pieces (only when joining was asked for).
        apart: the ground's parts in pieces no strip joined to the main one (only when joining was asked for);
            those pieces are not poured, and the parts' ground pads are reached by routed tracks.
    """

    pieces: tuple[Polygon, ...]
    left_out: tuple[str, ...] = ()
    split: bool = False
    joined: int = 0
    apart: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Ground:
    """What one ground's outline is traced from: the board, the ground, the other grounds."""

    board: BoardGeometry
    net: str
    others: Collection[str]
    frame: Box

    def bridging(self, fp: FootprintView) -> bool:
        """The part has pads on this ground and another (a net tie)."""
        return any(pad.net in self.others for pad in fp.pads)

    def members(self) -> list[FootprintView]:
        """The parts with a pad on this ground."""
        return [fp for fp in self.board.footprints if any(pad.net == self.net for pad in fp.pads)]

    def rest(self) -> list[Point]:
        """Where the other grounds' pads are."""
        return [pad.centre for fp in self.board.footprints for pad in fp.pads if pad.net in self.others]

    def grid(self, skip: str = "") -> _Grid | None:
        """The traced cells, part ``skip`` left out; ``None`` when no part is left to trace."""
        boxes = _sources(self, skip)
        if not boxes:
            return None
        grid = _erode(_dilate(_fill(boxes, self.frame), round((CLOSE + GROW) / STEP)), round(CLOSE / STEP))
        own = [pad.outline.box for fp in self.board.footprints for pad in fp.pads if pad.net == self.net]
        foreign = [pad.outline.box for fp in self.board.footprints for pad in fp.pads if pad.net in self.others]
        _carve(grid, self.frame, foreign, own)
        return grid

    def passage(self, grid: _Grid | None = None) -> _Grid:
        """Where the other grounds' pour cannot go: ``grid`` (none: the board without this outline), plus
        every copper pad of a net that is not one of those grounds grown by :data:`PASS`, minus those
        grounds' own pads (their targets)."""
        walls = [bytearray(row) for row in grid] if grid is not None else _fill((), self.frame)
        pads = [pad for fp in self.board.footprints for pad in fp.pads if pad.is_copper]
        _mark(walls, self.frame, [_grown(pad.outline.box, PASS) for pad in pads if pad.net not in self.others], 1)
        _mark(walls, self.frame, [pad.outline.box for pad in pads if pad.net in self.others], 0)
        return walls


def _sources(ground: _Ground, skip: str) -> list[Box]:
    """What the outline is traced from: each part's courtyard, but only the pads on ``net`` of a part that
    also has a pad on another ground (a net tie), whose courtyard would take in that ground's pad."""
    boxes: list[Box] = []
    for fp in ground.members():
        if fp.reference == skip:
            continue
        own = [pad.outline.box for pad in fp.pads if pad.net == ground.net]
        boxes.extend(own if ground.bridging(fp) else [fp.courtyard_box])
    return boxes


def _rest_whole(grid: _Grid, frame: Box, rest: Sequence[Point]) -> bool:
    """The other grounds' pads all lie in one free region of ``grid`` (the carve has cleared each pad's own
    cells, so a pad the outline encloses is a region of its own and counts as cut off, which it is: the
    trace fills that hole in). The closing makes every free path at least
    ``2 x (CLOSE - GROW)`` wide, between two pieces and between a piece and the board edge alike, so a
    path found here is wide enough for a pour as far as ground copper goes; the pads of other nets in it
    are :func:`_joined`'s to judge."""
    ny, nx = len(grid), len(grid[0])
    cells = {(int((p.x - frame.x0) / STEP), int((p.y - frame.y0) / STEP)) for p in rest}
    cells = {(i, j) for i, j in cells if 0 <= i < nx and 0 <= j < ny}
    if len(cells) <= 1:  # one pad, or none, is always in one piece
        return True
    start = next(iter(cells))
    seen, todo = {start}, [start]
    while todo:
        i, j = todo.pop()
        for step in ((i + 1, j), (i - 1, j), (i, j + 1), (i, j - 1)):
            a, b = step
            if 0 <= a < nx and 0 <= b < ny and not grid[b][a] and step not in seen:
                seen.add(step)
                todo.append(step)
    return cells <= seen


def _labels(walls: _Grid) -> list[list[int]]:
    """Each free cell's region number (from 1), each wall cell 0."""
    ny, nx = len(walls), len(walls[0])
    label = [[0] * nx for _ in range(ny)]
    count = 0
    for j0 in range(ny):
        for i0 in range(nx):
            if walls[j0][i0] or label[j0][i0]:
                continue
            count += 1
            label[j0][i0], todo = count, [(i0, j0)]
            while todo:
                i, j = todo.pop()
                for a, b in ((i + 1, j), (i - 1, j), (i, j + 1), (i, j - 1)):
                    if 0 <= a < nx and 0 <= b < ny and not walls[b][a] and not label[b][a]:
                        label[b][a] = count
                        todo.append((a, b))
    return label


def _joined(walls: _Grid, baseline: list[list[int]], frame: Box, rest: Sequence[Point]) -> bool:
    """The other grounds' pads that their pour joins on the board without this outline (``baseline``, from
    :meth:`_Ground.passage`) are still joined with it, other nets' pads counted as walls. A pad its own
    part's neighbouring pins enclose (a fine-pitch ground pin) is alone either way: the pour reaches it
    by a spoke or the ground pass by a short track, and this outline changes nothing about it."""
    ny, nx = len(walls), len(walls[0])
    cells = {(int((p.x - frame.x0) / STEP), int((p.y - frame.y0) / STEP)) for p in rest}
    label = _labels(walls)
    regions: dict[int, set[int]] = {}
    for i, j in cells:
        if 0 <= i < nx and 0 <= j < ny:
            regions.setdefault(baseline[j][i], set()).add(label[j][i])
    return all(len(found) == 1 for found in regions.values())  # passage() frees each pad's own cells


def _open(ground: _Ground, grid: _Grid, rest: Sequence[Point], baseline: list[list[int]]) -> bool:
    """The outline ``grid`` leaves the other grounds' pour whole: no pad enclosed or walled off by the
    outline itself, and no channel through it that only other nets' pads fill."""
    return _rest_whole(grid, ground.frame, rest) and _joined(ground.passage(grid), baseline, ground.frame, rest)


def _trace(grid: _Grid, frame: Box) -> tuple[Polygon, ...]:
    # the last grid row and column end up to one STEP past the board's box: corners are clipped back to it.
    # y runs down, so an outer loop with the filled side on its left has a positive signed area
    outer = [loop for loop in _loops(_edges(grid)) if _signed_area(loop) > 0]
    return tuple(
        Polygon(
            tuple(
                Point(min(frame.x0 + i * STEP, frame.x1), min(frame.y0 + j * STEP, frame.y1)) for i, j in _corners(loop)
            )
        )
        for loop in outer
    )


def _opened(ground: _Ground, rest: Sequence[Point], baseline: list[list[int]]) -> tuple[_Grid, str] | None:
    """The outline with the one part left out that joins the other grounds' pour again, preferring fewest
    pieces (a part at the end of the wall, not in its middle), then a part that is not an edge connector (a
    connector's ground pin carries the outside circuit's return current, so it stays in the pour), then
    fewest pads on the ground, then the reference; ``None`` when no single part does it."""
    best: tuple[tuple[int, bool, int, str], _Grid] | None = None
    for fp in ground.members():
        grid = ground.grid(skip=fp.reference)
        if grid is None or not _open(ground, grid, rest, baseline):
            continue
        pieces = _trace(grid, ground.frame)
        pads = sum(1 for pad in fp.pads if pad.net == ground.net)
        key = (len(pieces), is_edge_connector(fp), pads, fp.reference)
        if best is None or key < best[0]:
            best = (key, grid)
    return None if best is None else (best[1], best[0][3])


def _box_distance(point: Point, box: Box) -> float:
    return hypot(max(box.x0 - point.x, 0.0, point.x - box.x1), max(box.y0 - point.y, 0.0, point.y - box.y1))


def _carve(grid: _Grid, frame: Box, foreign: Sequence[Box], own: Sequence[Box]) -> None:
    """Clear every cell within :data:`GROW` of another ground's pad that lies nearer that pad than any pad
    of this ground, so the boundary runs midway between a net tie's two pads and the other ground's pour can
    reach its pad. Only a cut at a piece's edge opens it: a pad deep inside a piece leaves a hole, which the
    trace fills in again (outer loops only)."""
    ny, nx = len(grid), len(grid[0])
    reach = round(GROW / STEP) + 1
    for box in foreign:
        i0, j0 = int((box.x0 - frame.x0) / STEP) - reach, int((box.y0 - frame.y0) / STEP) - reach
        i1, j1 = int((box.x1 - frame.x0) / STEP) + reach, int((box.y1 - frame.y0) / STEP) + reach
        for j in range(max(0, j0), min(ny - 1, j1) + 1):
            for i in range(max(0, i0), min(nx - 1, i1) + 1):
                centre = Point(frame.x0 + (i + 0.5) * STEP, frame.y0 + (j + 0.5) * STEP)
                gap = _box_distance(centre, box)
                if grid[j][i] and gap <= GROW and all(gap < _box_distance(centre, o) for o in own):
                    grid[j][i] = 0


def _pieces(grid: _Grid) -> list[list[int]]:
    """Each filled cell's piece number (from 1), each free cell 0."""
    return _labels([bytearray(1 - c for c in row) for row in grid])


@dataclass(frozen=True)
class _Joined:
    """The outline's cells after joining, how many strips it took, and its pieces."""

    ground: _Ground
    grid: _Grid
    count: int
    pieces: list[list[int]]
    main: int

    def poured(self) -> _Grid:
        """The main piece's cells only: the pieces left apart are not poured."""
        return [bytearray(1 if label == self.main else 0 for label in row) for row in self.pieces]

    def apart(self, left_out: Collection[str]) -> tuple[str, ...]:
        """The ground's parts with a ground pad outside the main piece (in a piece left apart, or off the grid)."""
        refs = {
            fp.reference
            for fp in self.ground.members()
            if fp.reference not in left_out
            for pad in fp.pads
            if pad.net == self.ground.net and self._piece(pad.centre) != self.main
        }
        return tuple(sorted(refs, key=natural))

    def _piece(self, point: Point) -> int:
        i, j = int((point.x - self.ground.frame.x0) / STEP), int((point.y - self.ground.frame.y0) / STEP)
        inside = 0 <= j < len(self.pieces) and 0 <= i < len(self.pieces[0])
        return self.pieces[j][i] if inside else 0


@dataclass(frozen=True)
class _Joiner:
    """Joins an outline's pieces one strip at a time, nearest first (see the module text)."""

    ground: _Ground
    rest: Sequence[Point]
    baseline: list[list[int]]
    join: Joining

    def run(self, grid: _Grid) -> _Joined:
        walls = self._walls()
        reach = round(self.join.width / 2 / STEP)
        apart: set[int] = set()  # one cell of each piece left apart, by flat index
        count = 0
        while True:
            pieces = _pieces(grid)
            main = self._main(pieces)
            found = _Search(pieces, walls, main, apart, self.join.most).nearest()
            if found is None:
                return _Joined(self.ground, grid, count, pieces, main)
            cell, path = found
            painted = _painted(grid, path, reach)
            if _open(self.ground, painted, self.rest, self.baseline):
                grid, count = painted, count + 1
            else:
                apart.add(cell)

    def _walls(self) -> bytearray:
        """Where a strip's middle may not run: within half a strip and :data:`PASS` of another net's copper pad,
        and outside the board or inside a cut-out."""
        board, frame = self.ground.board, self.ground.frame
        keep = self.join.width / 2 + PASS
        pads = [
            pad.outline.box
            for fp in board.footprints
            for pad in fp.pads
            if pad.is_copper and pad.net != self.ground.net
        ]
        grid = _fill([_grown(box, keep) for box in pads], frame)
        _mark(grid, frame, [cut.box for cut in board.cutouts], 1)
        outline = board.outline
        if outline is not None and outline.area < frame.width * frame.height * (1 - 1e-6):
            for j, row in enumerate(grid):
                for i in range(len(row)):
                    if not outline.contains(Point(frame.x0 + (i + 0.5) * STEP, frame.y0 + (j + 0.5) * STEP)):
                        row[i] = 1
        return bytearray(cell for row in grid for cell in row)

    def _main(self, pieces: list[list[int]]) -> int:
        """The piece holding an edge connector's ground pad, else the largest, else the first."""
        size: dict[int, int] = {}
        for row in pieces:
            for label in row:
                if label:
                    size[label] = size.get(label, 0) + 1
        frame = self.ground.frame
        connected = {
            pieces[j][i]
            for fp in self.ground.members()
            if is_edge_connector(fp)
            for pad in fp.pads
            if pad.net == self.ground.net
            for i, j in [(int((pad.centre.x - frame.x0) / STEP), int((pad.centre.y - frame.y0) / STEP))]
            if 0 <= j < len(pieces) and 0 <= i < len(pieces[0])
        }
        return min(size, key=lambda label: (label not in connected, -size[label], label))


def _painted(grid: _Grid, path: Sequence[int], reach: int) -> _Grid:
    """``grid`` with a strip ``reach`` cells either side of the ``path`` cells (flat indices) filled."""
    nx = len(grid[0])
    strip = [bytearray(nx) for _ in grid]
    for cell in path:
        strip[cell // nx][cell % nx] = 1
    grown = _dilate(strip, reach)
    return [bytearray(a | b for a, b in zip(row, extra, strict=True)) for row, extra in zip(grid, grown, strict=True)]


@dataclass(frozen=True)
class _Search:
    """The shortest way from the main piece to the nearest other piece, cell by cell, never through a wall or a
    piece left apart, and no longer than the limit."""

    pieces: list[list[int]]
    walls: bytearray
    main: int
    apart: Collection[int]
    most: float

    def nearest(self) -> tuple[int, list[int]] | None:
        """A cell of the piece reached and the strip's middle cells; ``None`` when no other piece lies within
        the limit."""
        nx = len(self.pieces[0])
        label = [cell for row in self.pieces for cell in row]
        shut = {label[cell] for cell in self.apart}
        parent = [-1] * len(label)
        depth = [-1] * len(label)
        queue: deque[int] = deque()
        for cell, value in enumerate(label):
            if value == self.main and any(label[nxt] != self.main for nxt in _around(cell, nx, len(label))):
                depth[cell] = 0
                queue.append(cell)
        while queue:
            cell = queue.popleft()
            if label[cell] not in (0, self.main):
                return cell, self._path(parent, cell)
            if depth[cell] * STEP > self.most:  # a strip through the next cell would be longer than the limit
                continue
            for nxt in _around(cell, nx, len(label)):
                value = label[nxt]
                blocked = value == self.main or value in shut or (value == 0 and self.walls[nxt])
                if not blocked and depth[nxt] < 0:
                    depth[nxt], parent[nxt] = depth[cell] + 1, cell
                    queue.append(nxt)
        return None

    @staticmethod
    def _path(parent: Sequence[int], cell: int) -> list[int]:
        """The cells back to the main piece; the ends lie in the pieces, so painting them changes nothing."""
        path = [cell]
        while parent[cell] >= 0:
            cell = parent[cell]
            path.append(cell)
        return path


def _around(cell: int, nx: int, n: int) -> list[int]:
    """The cell's four neighbours inside the grid."""
    i = cell % nx
    return [cell + di + dj * nx for di, dj in _STEPS if 0 <= i + di < nx and 0 <= cell + di + dj * nx < n]


def ground_outline(
    board: BoardGeometry, net: str, *, others: Collection[str], join: Joining | None = None
) -> GroundOutline:
    """The pour outline for ground ``net``: one polygon per cluster of its parts (see the module text).

    Args:
        board: the board's geometry; its outline sets the grid's frame.
        net: the ground net whose parts the outline follows.
        others: the board's other ground nets, whose pads the outline leaves out.
        join: join the pieces with strips of copper; ``None`` leaves one piece per cluster.

    Returns:
        The pieces, each a closed polygon with axis-parallel edges; ``()`` when no part has a pad on ``net``
        or the board has no outline.

    Example:
        >>> from kicad_skill.domain.pcb.geometry import read_board
        >>> text = (
        ...     '(kicad_pcb (gr_rect (start 0 0) (end 40 20) (layer "Edge.Cuts"))'
        ...     ' (footprint "L:X" (at 10 10) (property "Reference" "R1")'
        ...     ' (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net "GNDA"))))'
        ... )
        >>> len(ground_outline(read_board(text), "GNDA", others=("GNDD",)).pieces)
        1
    """
    if board.outline is None:
        return GroundOutline(())
    ground = _Ground(board, net, others, board.outline.box)
    grid = ground.grid()
    if grid is None:
        return GroundOutline(())
    rest, baseline = ground.rest(), _labels(ground.passage())
    left_out: tuple[str, ...] = ()
    if not _open(ground, grid, rest, baseline):
        opened = _opened(ground, rest, baseline)
        if opened is None:
            return GroundOutline(_trace(grid, ground.frame), split=True)
        grid, left_out = opened[0], (opened[1],)
    if join is None:
        return GroundOutline(_trace(grid, ground.frame), left_out=left_out)
    joined = _Joiner(ground, rest, baseline, join).run(grid)
    return GroundOutline(
        _trace(joined.poured(), ground.frame), left_out=left_out, joined=joined.count, apart=joined.apart(left_out)
    )
