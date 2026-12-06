"""A list of part moves, as an LLM or a person proposes them, applied exactly; the parts that no longer fit are named.

The moves are judged together: one move may make room another needs, so the fit is checked once, after all of them.
A part's decoupling caps move with it by default, as one rigid group (the user's rule for turns and shifts alike).
"""

from __future__ import annotations

import pytest
from role_fixtures import board, pad, part

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import PartMove, apply_moves, nearest_fit
from kicad_skill.domain.placement import PlacementError

U1 = part("U1", 20, 10, pad("8", -1.5, 0, "VCC", "power_in"), pad("4", 1.5, 0, "GND", "power_in"))
C1 = part("C1", 20, 13, pad("1", -0.5, 0, "VCC"), pad("2", 0.5, 0, "GND"), value="100n")
R1 = part("R1", 30, 10, pad("1", -1, 0, "A"), pad("2", 1, 0, "B"))
CAPS = {"U1": ("C1",)}


def _origin(text: str, reference: str) -> tuple[float, float]:
    found = next(fp for fp in read_board(text).footprints if fp.reference == reference)
    return (found.position.x, found.position.y)


def test_a_shift_moves_the_part_and_its_caps_by_the_same_amount() -> None:
    applied = apply_moves(board(U1, C1, R1), [PartMove("U1", shift=(0, 5))], caps=CAPS)
    assert applied.moved == ("U1", "C1")
    assert _origin(applied.text, "U1") == (20, 15)
    assert _origin(applied.text, "C1") == (20, 18)
    assert _origin(applied.text, "R1") == (30, 10)
    assert applied.misfits == ()


def test_a_part_can_be_moved_without_its_caps_when_the_move_says_so() -> None:
    applied = apply_moves(board(U1, C1, R1), [PartMove("U1", shift=(0, 5), caps_along=False)], caps=CAPS)
    assert applied.moved == ("U1",)
    assert _origin(applied.text, "C1") == (20, 13)


def test_a_turn_and_a_shift_in_one_move_turn_the_group_first_then_shift_it() -> None:
    """U1's centre is (20, 10): turned 180 degrees C1 goes from 3 mm below to 3 mm above, then all shift 1 mm right."""
    applied = apply_moves(board(U1, C1, R1), [PartMove("U1", rotate=180, shift=(1, 0))], caps=CAPS)
    assert _origin(applied.text, "U1") == (21, 10)
    assert _origin(applied.text, "C1") == (21, 7)


def test_a_part_moved_onto_another_is_named_as_not_fitting_and_the_part_it_hit_is_not_listed() -> None:
    """Only moved parts are judged: R1 lands on U1, which stayed where it was."""
    applied = apply_moves(board(U1, C1, R1), [PartMove("R1", shift=(-9, 0))], caps=CAPS)
    assert applied.misfits == ("R1",)


def test_the_fit_is_judged_after_all_moves_so_one_move_can_make_room_for_the_next() -> None:
    moves = [PartMove("R1", shift=(-10, 0)), PartMove("U1", shift=(0, 20))]
    applied = apply_moves(board(U1, C1, R1), moves, caps=CAPS)
    assert applied.misfits == ()
    assert applied.moved == ("R1", "U1", "C1")


def test_a_part_moved_past_the_board_edge_does_not_fit() -> None:
    applied = apply_moves(board(U1, C1, R1), [PartMove("R1", shift=(25, 0))], caps=CAPS)
    assert applied.misfits == ("R1",)


def test_a_move_naming_a_part_the_board_lacks_is_refused_whole() -> None:
    with pytest.raises(PlacementError, match="no footprint R9"):
        apply_moves(board(U1, C1, R1), [PartMove("U1", shift=(0, 5)), PartMove("R9", shift=(1, 0))], caps=CAPS)


@pytest.mark.parametrize("rotate", [0, 360, -720])
def test_a_move_that_neither_turns_nor_shifts_is_refused(rotate: float) -> None:
    with pytest.raises(PlacementError, match="nothing to move"):
        PartMove("R1", rotate=rotate)


@pytest.mark.parametrize("move", [PartMove("R1", shift=(1, 0)), PartMove("R1", rotate=90)])
def test_a_locked_part_is_refused_whether_shifted_or_turned(move: PartMove) -> None:
    text = board(U1, C1, R1)
    at = text.index("(at 30 10")
    locked = text[:at] + "(locked yes) " + text[at:]
    with pytest.raises(PlacementError, match="R1 is locked"):
        apply_moves(locked, [move], caps=CAPS)


def _centre(text: str, reference: str) -> tuple[float, float]:
    box = next(fp for fp in read_board(text).footprints if fp.reference == reference).courtyards[0].box
    return ((box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2)


def test_the_nearest_fit_to_a_free_target_is_the_target_itself() -> None:
    text = board(U1, C1, R1)
    move = nearest_fit(text, "R1", (30, 25))
    assert move is not None
    assert (move.reference, move.shift, move.rotate % 360) == ("R1", (0.0, 15.0), 0.0)


def test_the_nearest_fit_to_a_taken_target_is_the_closest_free_spot_and_it_fits() -> None:
    """U1's courtyard holds (20, 10): R1 lands as near as the free room allows, and apply_moves accepts it."""
    text = board(U1, C1, R1)
    move = nearest_fit(text, "R1", (20, 10))
    assert move is not None
    applied = apply_moves(text, [move], caps={})
    assert applied.misfits == ()
    x, y = _centre(applied.text, "R1")
    assert ((x - 20) ** 2 + (y - 10) ** 2) ** 0.5 < 4.5


def test_the_nearest_fit_turns_the_part_when_only_a_quarter_turn_fits_the_free_slot() -> None:
    """Two columns of parts leave a 4.5 mm slot: R1 standing (2 mm plus 1 mm gap a side) fits, lying (4 mm) does not."""
    walls = [part(f"W{x}{y}", x, y) for x in (10, 18.5) for y in range(14, 27, 2)]
    text = board(*walls, R1)
    move = nearest_fit(text, "R1", (14.25, 20))
    assert move is not None
    assert move.rotate % 180 == 90
    applied = apply_moves(text, [move], caps={})
    assert applied.misfits == ()
    x, y = _centre(applied.text, "R1")
    assert ((x - 14.25) ** 2 + (y - 20) ** 2) ** 0.5 < 1.0
