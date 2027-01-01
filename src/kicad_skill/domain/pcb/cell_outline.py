"""The outer outlines of the filled cells of a grid: one closed loop of grid corners per cluster of cells.

A grid is a list of rows (``bytearray``), a cell filled when its byte is not 0; ``grid[j][i]`` is column ``i`` of row
``j``. Cell ``(i, j)`` spans the corners ``(i, j)`` to ``(i + 1, j + 1)``. Cells that share an edge belong to one
cluster; cells that meet only at a corner belong to two. Holes inside a cluster are not traced: a caller that needs
the outline to hold everything inside it gets that for free. A cluster that meets itself at a corner is traced along
its own cells there too, so what it encloses lies outside the loop, joined to the outside through that corner. Each
loop lists only the corners where it turns.

Example:
    >>> outer_loops([bytearray([1, 1]), bytearray([1, 0])])
    [[(0, 0), (2, 0), (2, 1), (1, 1), (1, 2), (0, 2)]]
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

__all__ = ["Cell", "Grid", "outer_loops"]

#: A grid corner (column, row).
Cell = tuple[int, int]
#: Rows of cells, a cell filled when its byte is not 0.
Grid = list[bytearray]


def _edges(grid: Grid) -> dict[Cell, list[Cell]]:
    """Every boundary edge of the filled cells, as corner to next corner, the filled side on the left.

    A corner has two next corners where two filled cells meet only there, else one.
    """
    ny, nx = len(grid), len(grid[0]) if grid else 0

    def filled(i: int, j: int) -> bool:
        return 0 <= i < nx and 0 <= j < ny and bool(grid[j][i])

    step: dict[Cell, list[Cell]] = {}
    for j in range(ny):
        for i in range(nx):
            if not grid[j][i]:
                continue
            if not filled(i, j - 1):
                step.setdefault((i, j), []).append((i + 1, j))
            if not filled(i + 1, j):
                step.setdefault((i + 1, j), []).append((i + 1, j + 1))
            if not filled(i, j + 1):
                step.setdefault((i + 1, j + 1), []).append((i, j + 1))
            if not filled(i - 1, j):
                step.setdefault((i, j + 1), []).append((i, j))
    return step


def _round_the_cell(before: Cell, corner: Cell) -> Cell:
    """The next corner of the cell whose edge runs from ``before`` to ``corner``."""
    return corner[0] - (corner[1] - before[1]), corner[1] + (corner[0] - before[0])


def _take(step: dict[Cell, list[Cell]], corner: Cell, ahead: Cell) -> Cell:
    """Take the edge from ``corner`` to ``ahead`` out of ``step``."""
    step[corner].remove(ahead)
    if not step[corner]:
        del step[corner]
    return ahead


def _loop(step: dict[Cell, list[Cell]]) -> list[Cell]:
    """Take one closed loop out of ``step``, staying at a corner with two ways on with the cell it came along.

    The start, the first corner left, never has two ways on: the upper of the two cells that meet at such a corner
    lists the corner before it first, so the loop is closed when it is back at its start.
    """
    start = next(iter(step))
    loop, before, corner = [start], start, _take(step, start, step[start][0])
    while corner != start:
        loop.append(corner)
        ahead = _round_the_cell(before, corner)
        before, corner = corner, _take(step, corner, ahead if ahead in step[corner] else step[corner][0])
    return loop


def _loops(step: dict[Cell, list[Cell]]) -> Iterator[list[Cell]]:
    while step:
        yield _loop(step)


def _signed_area(loop: Sequence[Cell]) -> float:
    return sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(loop, [*loop[1:], loop[0]], strict=True)) / 2


def _corners(loop: Sequence[Cell]) -> list[Cell]:
    """Only the corners where the direction turns."""
    n = len(loop)
    turns: list[Cell] = []
    for k in range(n):
        a, b, c = loop[k - 1], loop[k], loop[(k + 1) % n]
        if (b[0] - a[0]) * (c[1] - b[1]) != (b[1] - a[1]) * (c[0] - b[0]):
            turns.append(b)
    return turns


def outer_loops(grid: Grid) -> list[list[Cell]]:
    """The outer outline of each cluster of filled cells in ``grid``, its turning corners in order.

    Rows run down (y grows with ``j``), so an outer loop, its filled side on the left, has a positive signed area;
    the loops round holes run the other way and are left out.
    """
    return [_corners(loop) for loop in _loops(_edges(grid)) if _signed_area(loop) > 0]
