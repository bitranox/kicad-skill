"""Dragging wire ends and the geometry checks of a drag, on hand-written wires and boxes (no KiCad needed)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from kicad_skill.domain.schematic.drag import (
    MAX_CORNER_CHOICES,
    Segment,
    body_overlap,
    corner_choices,
    diagonal_count,
    diagonal_wire,
    drag_wires,
    left_frame,
    wire_on_wire,
    wire_overlap,
)

if TYPE_CHECKING:
    from kicad_skill.domain.schematic.geometry import Point

RIGHT: Segment = ((0.0, 0.0), (5.08, 0.0))  # horizontal, its right end the one moved below
DOWN: Segment = ((0.0, 0.0), (0.0, 5.08))  # vertical, its lower end the one moved below


def test_a_drag_along_a_wire_keeps_it_straight_and_wires_it_does_not_reach_stay_as_they_are() -> None:
    other: Segment = ((10.16, 10.16), (12.7, 10.16))
    assert drag_wires([RIGHT, other], {(5.08, 0.0): (7.62, 0.0)}) == [((0.0, 0.0), (7.62, 0.0)), other]


@pytest.mark.parametrize(
    ("wire", "moves", "keeping", "other"),
    [
        (
            RIGHT,
            {(5.08, 0.0): (7.62, 2.54)},
            [((0.0, 0.0), (7.62, 0.0)), ((7.62, 0.0), (7.62, 2.54))],
            [((0.0, 0.0), (0.0, 2.54)), ((0.0, 2.54), (7.62, 2.54))],
        ),
        (
            DOWN,
            {(0.0, 5.08): (2.54, 7.62)},
            [((0.0, 0.0), (0.0, 7.62)), ((0.0, 7.62), (2.54, 7.62))],
            [((0.0, 0.0), (2.54, 0.0)), ((2.54, 0.0), (2.54, 7.62))],
        ),
        (
            RIGHT,
            {(0.0, 0.0): (-2.54, 2.54)},
            [((-2.54, 2.54), (-2.54, 0.0)), ((-2.54, 0.0), (5.08, 0.0))],
            [((-2.54, 2.54), (5.08, 2.54)), ((5.08, 2.54), (5.08, 0.0))],
        ),
    ],
    ids=["horizontal-end-b", "vertical-end-b", "horizontal-end-a"],
)
def test_choice_0_keeps_the_wire_s_direction_from_its_fixed_end_and_choice_1_turns_first(
    wire: Segment, moves: dict[Point, Point], keeping: list[Segment], other: list[Segment]
) -> None:
    assert drag_wires([wire], moves, choice=0) == keeping
    assert drag_wires([wire], moves, choice=1) == other


def test_each_diagonal_segment_reads_its_own_bit_of_the_choice_in_wire_order() -> None:
    second: Segment = ((20.32, 0.0), (25.4, 0.0))
    along = {(5.08, 0.0): (7.62, 0.0), (25.4, 0.0): (27.94, 0.0)}
    assert diagonal_count([RIGHT, second], along) == 0
    moves = {(5.08, 0.0): (7.62, 2.54), (25.4, 0.0): (27.94, 2.54)}
    assert diagonal_count([RIGHT, second], moves) == 2
    assert drag_wires([RIGHT, second], moves, choice=2) == [
        ((0.0, 0.0), (7.62, 0.0)),
        ((7.62, 0.0), (7.62, 2.54)),
        ((20.32, 0.0), (20.32, 2.54)),
        ((20.32, 2.54), (27.94, 2.54)),
    ]


def test_a_wire_whose_ends_meet_is_dropped() -> None:
    assert drag_wires([RIGHT], {(5.08, 0.0): (0.0, 0.0)}) == []


@pytest.mark.parametrize(("count", "tried"), [(0, [0]), (1, [0, 1]), (2, [0, 1, 2, 3]), (4, list(range(16)))])
def test_every_corner_choice_is_tried_up_to_four_diagonal_segments(count: int, tried: list[int]) -> None:
    assert list(corner_choices(count)) == tried


@pytest.mark.parametrize("count", [5, 9, 64])
def test_more_than_four_diagonal_segments_still_try_only_sixteen_choices(count: int) -> None:
    assert len(corner_choices(count)) == MAX_CORNER_CHOICES == 16


def test_the_corner_less_control_leaves_a_diagonal_wire_the_check_reports_and_the_drag_does_not() -> None:
    moves = {(5.08, 0.0): (7.62, 2.54)}
    corner_less: list[Segment] = [((0.0, 0.0), (7.62, 2.54))]
    assert diagonal_wire([RIGHT], corner_less) == "wire (0, 0)-(7.62, 2.54) is diagonal"
    assert diagonal_wire([RIGHT], drag_wires([RIGHT], moves)) is None


def test_a_diagonal_wire_drawn_before_the_drag_is_not_reported() -> None:
    slant: Segment = ((0.0, 0.0), (2.54, 2.54))
    assert diagonal_wire([slant], [slant]) is None


def test_two_wires_on_one_stretch_are_reported_and_wires_meeting_end_to_end_or_crossing_are_not() -> None:
    meeting: Segment = ((5.08, 0.0), (10.16, 0.0))
    crossing: Segment = ((2.54, -2.54), (2.54, 2.54))
    assert wire_overlap([], [RIGHT, meeting, crossing]) is None
    overlapping: Segment = ((10.16, 0.0), (2.54, 0.0))
    found = "wires (0, 0)-(5.08, 0) and (2.54, 0)-(10.16, 0) lie on one stretch"
    assert wire_overlap([], [RIGHT, overlapping]) == found


def test_vertical_wires_on_one_stretch_are_reported() -> None:
    assert wire_overlap([], [DOWN, ((0.0, 2.54), (0.0, 7.62))]) is not None


def test_a_wire_drawn_twice_is_on_one_stretch_with_itself() -> None:
    assert wire_overlap([RIGHT], [RIGHT, RIGHT]) == "wires (0, 0)-(5.08, 0) and (0, 0)-(5.08, 0) lie on one stretch"


def test_an_overlap_the_drawing_had_before_is_not_reported() -> None:
    pair = [RIGHT, ((2.54, 0.0), (10.16, 0.0))]
    assert wire_overlap(pair, pair) is None


def test_a_wire_end_landing_on_another_wire_s_middle_is_reported_and_one_on_its_end_is_not() -> None:
    tee: Segment = ((2.54, 2.54), (2.54, 0.0))
    assert wire_on_wire([RIGHT], [RIGHT, tee]) == "a wire end lands on the middle of another wire at (2.54, 0)"
    corner: Segment = ((5.08, 2.54), (5.08, 0.0))
    assert wire_on_wire([RIGHT], [RIGHT, corner]) is None


def test_a_tee_the_drawing_had_before_is_not_reported() -> None:
    tee: Segment = ((2.54, 2.54), (2.54, 0.0))
    assert wire_on_wire([RIGHT, tee], [((0.0, 0.0), (7.62, 0.0)), tee]) is None


def test_bodies_that_overlap_are_reported_and_bodies_that_touch_are_not() -> None:
    before = {"R1": (0.0, 0.0, 2.0, 5.0), "R2": (10.0, 0.0, 12.0, 5.0)}
    touching = {"R1": (0.0, 0.0, 2.0, 5.0), "R2": (2.0, 0.0, 4.0, 5.0)}
    on_top = {"R1": (0.0, 0.0, 2.0, 5.0), "R2": (1.0, 1.0, 3.0, 6.0)}
    assert body_overlap(before, touching) is None
    assert body_overlap(before, on_top) == "the bodies of R1 and R2 overlap"
    assert body_overlap(on_top, on_top) is None


FRAMES = [((0.0, 0.0, 50.0, 50.0), "its frame 'A'"), ((-100.0, -100.0, 200.0, 200.0), "the drawing area")]


def test_a_part_leaving_its_frame_is_reported_and_one_staying_inside_is_not() -> None:
    inside_a: tuple[float, float, float, float] = (10.0, 10.0, 20.0, 20.0)
    assert left_frame(inside_a, (30.0, 10.0, 40.0, 20.0), FRAMES) is None
    assert left_frame(inside_a, (45.0, 10.0, 55.0, 20.0), FRAMES) == "it leaves its frame 'A'"


def test_a_part_outside_every_frame_must_stay_in_the_drawing_area() -> None:
    outside_a: tuple[float, float, float, float] = (60.0, 10.0, 70.0, 20.0)
    assert left_frame(outside_a, (80.0, 10.0, 90.0, 20.0), FRAMES) is None
    assert left_frame(outside_a, (195.0, 10.0, 205.0, 20.0), FRAMES) == "it leaves the drawing area"
