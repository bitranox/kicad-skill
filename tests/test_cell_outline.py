"""Tracing the filled cells of a grid: one closed loop per cluster, clusters that meet at a corner kept apart."""

from __future__ import annotations

from itertools import pairwise, product

import pytest

from kicad_skill.domain.pcb.cell_outline import Cell, Grid, outer_loops
from kicad_skill.domain.pcb.polygon import Point, Polygon


def _grid(*rows: tuple[int, ...]) -> Grid:
    return [bytearray(row) for row in rows]


def _clusters(grid: Grid) -> list[set[Cell]]:
    """The filled cells grouped by shared edges, by flood fill: what the tracer must find by its own way."""
    left = {(i, j) for j, row in enumerate(grid) for i, cell in enumerate(row) if cell}
    found: list[set[Cell]] = []
    while left:
        cluster, todo = set[Cell](), [left.pop()]
        while todo:
            i, j = todo.pop()
            cluster.add((i, j))
            near = {(i + 1, j), (i - 1, j), (i, j + 1), (i, j - 1)} & left
            left -= near
            todo.extend(near)
        found.append(cluster)
    return found


def _covers(loop: list[Cell], cluster: set[Cell]) -> bool:
    outline = Polygon(tuple(Point(i, j) for i, j in loop))
    return all(outline.contains(Point(i + 0.5, j + 0.5)) for i, j in cluster)


@pytest.mark.parametrize(
    ("grid", "squares"),
    [
        (_grid((1, 0), (0, 1)), [[(0, 0), (1, 0), (1, 1), (0, 1)], [(1, 1), (2, 1), (2, 2), (1, 2)]]),
        (_grid((0, 1), (1, 0)), [[(1, 0), (2, 0), (2, 1), (1, 1)], [(0, 1), (1, 1), (1, 2), (0, 2)]]),
    ],
    ids=["falling diagonal", "rising diagonal"],
)
def test_two_cells_that_meet_only_at_a_corner_are_two_squares(grid: Grid, squares: list[list[Cell]]) -> None:
    assert sorted(sorted(loop) for loop in outer_loops(grid)) == sorted(sorted(square) for square in squares)


def test_every_small_grid_gives_one_axis_parallel_loop_per_cluster_holding_its_cells() -> None:
    # all 4096 grids of 4 x 3 cells: every way clusters can meet at a corner, a cluster meeting itself included
    for cells in product((0, 1), repeat=12):
        grid = _grid(cells[:4], cells[4:8], cells[8:])
        loops, clusters = outer_loops(grid), _clusters(grid)
        assert len(loops) == len(clusters), cells
        assert all(a[0] == b[0] or a[1] == b[1] for loop in loops for a, b in pairwise([*loop, loop[0]])), cells
        assert all(any(_covers(loop, cluster) for loop in loops) for cluster in clusters), cells
