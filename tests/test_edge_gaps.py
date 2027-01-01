"""The gaps of a row of vias along an outline: which grew the most, told by its place and not by its length alone."""

from __future__ import annotations

import math

import pytest

from kicad_skill.domain.pcb.edge_gaps import EdgeGap, grown_gap
from kicad_skill.domain.pcb.polygon import Box, Point, Polygon, regular_polygon

#: 40 x 20 mm; its line begins in the corner at 0, 0 and runs right first.
_OUTLINE = Box(0, 0, 40, 20).polygon()
_IN = 1.0


def _row(*, step: float = 2.0) -> list[Point]:
    """A via every ``step`` mm along all four sides, 1 mm in, from corner to corner."""
    across = [_IN + step * k for k in range(round(38 / step) + 1)]
    down = [_IN + step * k for k in range(1, round(18 / step))]
    return [Point(x, y) for y in (1, 19) for x in across] + [Point(x, y) for x in (1, 39) for y in down]


def _without(row: list[Point], x: tuple[float, float], y: tuple[float, float]) -> list[Point]:
    return [at for at in row if not (x[0] <= at.x <= x[1] and y[0] <= at.y <= y[1])]


def _gap(before: list[Point], after: list[Point], outline: Polygon = _OUTLINE) -> EdgeGap | None:
    return grown_gap(outline, before, after, beyond=3.0)


def test_a_piece_that_went_is_told_by_its_ends_and_by_what_was_there() -> None:
    row = _row()
    # those at x 15 to 23 on the top side
    found = _gap(row, _without(row, (15, 23), (1, 1)))
    assert found == EdgeGap(before=2, after=12, start=(13, 1), end=(25, 1))


def test_one_via_that_went_is_not_worth_telling() -> None:
    row = _row()
    assert _gap(row, _without(row, (15, 15), (1, 1))) is None


def test_the_same_row_has_no_gap_that_grew() -> None:
    row = _without(_row(), (15, 23), (1, 1))
    assert _gap(row, row) is None


def test_a_gap_the_start_had_does_not_hide_a_new_one_elsewhere_though_it_is_longer() -> None:
    old = _without(_row(), (9, 27), (1, 1))
    found = _gap(old, _without(old, (39, 39), (7, 11)))
    assert found == EdgeGap(before=2, after=8, start=(39, 5), end=(39, 13))


def test_a_gap_the_start_had_that_grew_at_its_end_is_told_whole() -> None:
    old = _without(_row(), (9, 17), (1, 1))
    found = _gap(old, _without(old, (19, 23), (1, 1)))
    assert found == EdgeGap(before=12, after=18, start=(7, 1), end=(25, 1))


def test_a_new_gap_beside_an_old_one_is_measured_by_its_own_stretch() -> None:
    """Only the via between them stays, so the old gap ends where the new one begins."""
    old = _without(_row(), (9, 17), (1, 1))
    found = _gap(old, _without(old, (21, 27), (1, 1)))
    assert found == EdgeGap(before=2, after=10, start=(19, 1), end=(29, 1))


def test_a_gap_across_the_corner_where_the_outline_begins_is_one_gap() -> None:
    row = _row()
    # the corner itself, two beside it along the top and two down the left
    found = _gap(row, _without(row, (1, 5), (1, 5)))
    assert found is not None
    assert (found.after, {found.start, found.end}) == (14, {(1, 7), (7, 1)})


def test_of_two_that_grew_the_one_that_grew_more_is_told() -> None:
    row = _row()
    after = _without(_without(row, (9, 15), (1, 1)), (9, 17), (19, 19))
    found = _gap(row, after)
    assert found is not None
    assert (found.after, {found.start, found.end}) == (12, {(7, 19), (19, 19)})


@pytest.mark.parametrize("turned", [False, True])
def test_the_answer_does_not_follow_the_order_of_the_vias_or_the_way_the_outline_runs(*, turned: bool) -> None:
    row = _row()
    after = _without(row, (15, 23), (1, 1))
    points = _OUTLINE.points
    outline = Polygon(tuple(reversed(points))) if turned else Polygon((*points[2:], *points[:2]))
    found = _gap(row[::-1], after[::-1], outline)
    assert found is not None
    assert (found.before, found.after, {found.start, found.end}) == (2, 12, {(13, 1), (25, 1)})


def test_a_round_outline_is_walked_along_its_curve() -> None:
    ring = regular_polygon(Point(0, 0), 20, 180)
    row = [Point(19 * math.cos(math.tau * k / 60), 19 * math.sin(math.tau * k / 60)) for k in range(60)]
    found = _gap(row, row[10:], ring)
    assert found is not None
    # the outline is drawn with 180 straight pieces, so a via 1 mm inside meets it up to 0.02 mm beside its own angle
    assert (found.before, found.after) == (pytest.approx(math.tau * 20 / 60, abs=0.05), pytest.approx(23.04, abs=0.05))


@pytest.mark.parametrize(("before", "after"), [([], _row()), (_row(), []), ([], [])])
def test_without_a_row_on_both_boards_nothing_is_compared(before: list[Point], after: list[Point]) -> None:
    assert _gap(before, after) is None


def test_a_single_via_leaves_the_whole_way_round() -> None:
    found = _gap(_row(), [Point(21, 1)])
    assert found is not None
    assert (found.after, found.start, found.end) == (120, (21, 1), (21, 1))
