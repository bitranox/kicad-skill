"""Whether a part's courtyard stands wholly on the board and clear of every other part on its side."""

from __future__ import annotations

from role_fixtures import board, part

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.lint_support import part_fits
from kicad_skill.domain.placement import move_footprint


def test_a_part_with_room_around_it_fits() -> None:
    assert part_fits(read_board(board(part("J5", 20, 20), part("R1", 30, 20))), "J5")


def test_a_part_whose_courtyard_overlaps_a_neighbour_does_not_fit() -> None:
    assert not part_fits(read_board(board(part("J5", 20, 20), part("R1", 23, 20))), "J5")


def test_a_turn_that_swings_the_courtyard_into_a_neighbour_does_not_fit() -> None:
    """The 4 x 2 mm courtyard stands 2 x 4 after a quarter turn and reaches the part below; a half turn does not."""
    text = board(part("J5", 20, 20), part("R1", 20, 22.6))
    assert part_fits(read_board(move_footprint(text, "J5", rotate=180).text), "J5")
    assert not part_fits(read_board(move_footprint(text, "J5", rotate=90).text), "J5")


def test_a_part_past_the_board_edge_does_not_fit() -> None:
    assert not part_fits(read_board(board(part("J5", 1, 20))), "J5")


def test_a_part_the_board_lacks_does_not_fit() -> None:
    assert not part_fits(read_board(board(part("R1", 30, 20))), "J5")


def test_a_part_meant_to_stick_out_past_the_edge_fits_as_the_placement_key_exempts_it() -> None:
    """The roles' overhang exempts a part from the board edge, as ``courtyard-outside-board`` does."""
    assert part_fits(read_board(board(part("J5", 1, 20))), "J5", overhang={"J5"})


def test_a_part_meant_to_stick_out_still_does_not_fit_on_another_part() -> None:
    assert not part_fits(read_board(board(part("J5", 1, 20), part("R1", 3, 20))), "J5", overhang={"J5"})
