"""The figures of a board's tracks: what counts, where it is told, and what a pour's net is left out of."""

from __future__ import annotations

import math

import pytest
from test_pcb_redraw_problem import board, pour, smd, track, via

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.redraw_figures import Gap, Spot, TrackFigures, track_figures

XY = tuple[float, float]

#: A net a zone pours, with a via and a track of its own.
GROUND = (pour("GND"), via("GND", 1, 1), track("GND", (1, 1), (4, 1)))


def figures(*items: str) -> TrackFigures:
    return track_figures(read_board(board(*items)))


def test_vias_and_lengths_leave_the_ground_out() -> None:
    drawn = figures(*GROUND, track("A", (2, 5), (8, 5)), via("A", 8, 5), track("A", (8, 5), (12, 5), layer="B.Cu"))
    assert (drawn.vias, drawn.length, drawn.length_back) == (1, 10.0, 4.0)


def test_the_longest_45_is_one_straight_and_no_flat_track() -> None:
    drawn = figures(track("A", (2, 2), (4, 4)), track("A", (4, 4), (5, 5)), track("A", (5, 5), (15, 5)))
    assert drawn.longest_45 == 2.83


@pytest.mark.parametrize(
    ("other", "gap"),
    [
        (track("B", (2, 3.4), (18, 3.4)), Gap("A", "F.Cu", "track B", 0.15, 2.0, 3.0)),
        (via("B", 9, 3.6), Gap("A", "F.Cu", "via B", 0.175, 9.0, 3.0)),
        (smd("B", 9, 3.9), Gap("A", "F.Cu", "pad R9_3.9.1", 0.275, 8.5, 3.0)),
        (smd("", 9, 3.9), Gap("A", "F.Cu", "pad R9_3.9.1", 0.275, 8.5, 3.0)),
        (smd("GND", 9, 3.9), Gap("A", "F.Cu", "pad R9_3.9.1", 0.275, 8.5, 3.0)),
    ],
    ids=["track", "via", "pad", "pad without a net", "pad of the ground"],
)
def test_a_gap_under_half_a_millimetre_is_named_with_its_place(other: str, gap: Gap) -> None:
    (found,) = figures(*GROUND, track("A", (2, 3), (18, 3)), other).gaps
    assert (found.net, found.layer, found.other, found.gap) == (gap.net, gap.layer, gap.other, gap.gap)
    assert found.y == 3.0
    assert 2.0 <= found.x <= 18.0


@pytest.mark.parametrize(
    "other",
    [
        track("B", (2, 3.8), (18, 3.8)),
        track("B", (2, 3.3), (18, 3.3), layer="B.Cu"),
        track("A", (2, 3.3), (18, 3.3)),
        via("GND", 9, 3.6),
        smd("B", 9, 3.9, layer="B.Cu"),
    ],
    ids=["further off", "other side", "own net", "ground via", "pad on the back"],
)
def test_what_is_no_narrow_gap(other: str) -> None:
    assert figures(*GROUND, track("A", (2, 3), (18, 3)), other).gaps == ()


def test_a_via_near_a_foreign_pad_or_beside_its_own_is_named() -> None:
    drawn = figures(smd("A", 5, 5), smd("B", 9, 5), via("A", 6, 5), via("A", 10, 5), via("A", 5.2, 5))
    assert [(gap.net, gap.other, gap.gap, gap.x) for gap in drawn.gaps] == [
        ("A", "own pad R5_5.1", 0.2, 6.0),
        ("A", "pad R9_5.1", 0.2, 10.0),
    ]


def test_two_vias_near_each_other_are_told_once() -> None:
    drawn = figures(via("A", 5, 5), via("B", 5.9, 5))
    assert [(gap.net, gap.other, gap.gap) for gap in drawn.gaps] == [("A", "via B", 0.3)]


def test_the_narrowest_gap_comes_first_and_one_neighbour_is_told_once() -> None:
    drawn = figures(
        track("A", (2, 3), (9, 3)), track("A", (9, 3), (18, 3)), track("B", (2, 3.6), (18, 3.6)), via("C", 9, 2.5)
    )
    assert [(gap.net, gap.other, gap.gap) for gap in drawn.gaps] == [("A", "via C", 0.075), ("A", "track B", 0.35)]


def test_a_track_that_leaves_its_pad_slanted_is_told() -> None:
    drawn = figures(
        smd("A", 5, 5),
        track("A", (5, 5), (7, 7)),
        smd("B", 9, 5),
        track("B", (9, 5), (9, 8)),
        track("B", (9, 8), (11, 10)),
    )
    assert drawn.slanted_pads == (Spot("A", "F.Cu", 5.5, 5.5),)


def turn(start: XY, centre: XY, degrees: float, *, net: str = "A") -> str:
    """An arc from ``start`` round ``centre``, counted from the x axis to the y axis."""

    def at(share: float) -> XY:
        turned = math.radians(degrees) * share
        x, y = start[0] - centre[0], start[1] - centre[1]
        return (
            centre[0] + x * math.cos(turned) - y * math.sin(turned),
            centre[1] + x * math.sin(turned) + y * math.cos(turned),
        )

    (mx, my), (ex, ey) = at(0.5), at(1.0)
    ends = f"(start {start[0]} {start[1]}) (mid {mx:.6f} {my:.6f}) (end {ex:.6f} {ey:.6f})"
    return f'\t(arc {ends} (width 0.25) (layer "F.Cu") (net "{net}"))'


@pytest.mark.parametrize(
    ("radius", "told"),
    [(4.0, False), (3.0, False), (2.5, True), (1.0, True)],
    ids=["7 degrees", "9.6 degrees", "11.5 degrees", "30 degrees"],
)
def test_an_arc_is_judged_by_its_direction_at_the_edge_of_the_pad(radius: float, *, told: bool) -> None:
    spots = figures(smd("A", 5, 5), turn((5, 5), (5, 5 + radius), 45)).slanted_pads
    deep = 5 + radius - math.sqrt(radius**2 - 0.25)
    assert [(spot.net, spot.layer, spot.x) for spot in spots] == [("A", "F.Cu", 5.5)] * told
    assert [spot.y for spot in spots] == pytest.approx([deep] * told, abs=2e-3)


def test_a_straight_that_slants_as_little_as_an_arc_at_its_start_is_told() -> None:
    assert len(figures(smd("A", 5, 5), track("A", (5, 5), (11, 5.5))).slanted_pads) == 1


def test_an_arc_that_leaves_a_track_along_it_is_no_slanted_branch() -> None:
    through = track("A", (2, 5), (18, 5))
    assert figures(through, turn((9, 5), (9, 7), 45)).slanted_branches == ()
    assert figures(through, turn((9, 5), (11, 5), -45)).slanted_branches == ()  # at 90 degrees, then to the side
    away = turn((9, 5), (9 - math.sqrt(2), 5 + math.sqrt(2)), 45)
    assert figures(through, away).slanted_branches == (Spot("A", "F.Cu", 9.0, 5.0),)


def test_a_track_that_meets_an_arc_on_its_way_is_judged_by_the_direction_there() -> None:
    bend = turn((9, 5), (9, 9), 90)  # its middle lies at 45 degrees from the centre
    x, y = 9 + 4 * math.sin(math.radians(45)), 9 - 4 * math.cos(math.radians(45))
    assert figures(bend, track("A", (x, y), (x + 1.5, y - 1.5))).slanted_branches == ()
    assert len(figures(bend, track("A", (x, y), (x + 2, y))).slanted_branches) == 1


def test_a_pad_that_is_turned_is_left_along_its_own_sides_or_the_boards() -> None:
    turned = smd("A", 5, 5, angle=45)
    assert figures(turned, track("A", (5, 5), (7, 7))).slanted_pads == ()
    assert figures(turned, track("A", (5, 5), (5, 8))).slanted_pads == ()
    assert len(figures(turned, track("A", (5, 5), (6, 8))).slanted_pads) == 1


@pytest.mark.parametrize(("branch", "slanted"), [((9, 8), 0), ((11, 7), 1)], ids=["at 90 degrees", "at 45 degrees"])
@pytest.mark.parametrize("split", [False, True], ids=["on a track", "where two tracks meet"])
def test_a_branch_at_another_angle_than_90_degrees_is_told(
    branch: tuple[int, int], slanted: int, *, split: bool
) -> None:
    through = (track("A", (2, 5), (9, 5)), track("A", (9, 5), (18, 5))) if split else (track("A", (2, 5), (18, 5)),)
    drawn = figures(*through, track("A", (9, 5), branch))
    assert drawn.slanted_branches == (Spot("A", "F.Cu", 9.0, 5.0),) * slanted


def test_a_bend_a_pad_and_a_via_are_no_branch() -> None:
    star = [track("A", (9, 5), end) for end in ((2, 5), (18, 5), (11, 7))]
    assert figures(*star, via("A", 9, 5)).slanted_branches == ()
    assert figures(*star, smd("A", 9, 5)).slanted_branches == ()
    assert figures(track("A", (2, 5), (9, 5)), track("A", (9, 5), (11, 7))).slanted_branches == ()
