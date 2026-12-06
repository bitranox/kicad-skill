"""The room kept free beside a ground pad its pour could not reach, so a placer leaves a way out for its track."""

from __future__ import annotations

import pytest
from role_fixtures import board, pad, part

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.ground_reach import REACH_DEPTH, ReachArea, reach_areas
from kicad_skill.domain.pcb.polygon import Box

#: A part at (20, 20) with its 4 x 2 mm courtyard (18..22, 19..21) and pads at a corner, an end and the middle.
PART = part(
    "J5",
    20,
    20,
    pad("6", -1.5, -0.5, "GND"),
    pad("3", 1.5, 0, "GND"),
    pad("1", 0, 0, "GND"),
    pad("2", -0.6, 0, "GND"),
)


def _areas(*pads: tuple[str, str]) -> list[ReachArea]:
    return reach_areas(read_board(board(PART)), pads)


def test_a_corner_pad_gets_room_beyond_both_near_courtyard_edges() -> None:
    left, up = _areas(("J5", "6"))
    pad_half = 0.5 + 0.6
    assert left == ReachArea("reach J5.6 left", Box(18 - REACH_DEPTH, 19.5 - pad_half, 18, 19.5 + pad_half), "J5")
    assert up == ReachArea("reach J5.6 up", Box(18.5 - pad_half, 19 - REACH_DEPTH, 18.5 + pad_half, 19), "J5")


def test_an_end_pad_gets_room_on_its_end_only() -> None:
    (right,) = _areas(("J5", "3"))
    assert right.name == "reach J5.3 right"
    assert right.box.x0 == pytest.approx(22)
    assert right.box.x1 == pytest.approx(22 + REACH_DEPTH)


def test_a_pad_in_the_middle_of_its_part_gets_none() -> None:
    assert _areas(("J5", "1")) == []


def test_a_pad_the_board_lacks_is_refused() -> None:
    with pytest.raises(ValueError, match=r"J5\.9"):
        _areas(("J5", "9"))


def test_the_depth_must_be_positive() -> None:
    with pytest.raises(ValueError, match="depth"):
        reach_areas(read_board(board(PART)), [("J5", "6")], depth=0.0)


def test_a_pad_only_a_little_off_the_middle_gets_none() -> None:
    """1.4 mm to the left edge against 2.6 mm to the right: nearer, but not near enough to count as at the edge."""
    assert _areas(("J5", "2")) == []
