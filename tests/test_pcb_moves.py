"""A list of part moves, as an LLM or a person proposes them, applied exactly; the parts that no longer fit are named.

The moves are judged together: one move may make room another needs, so the fit is checked once, after all of them.
A part's decoupling caps move with it by default, as one rigid group (the user's rule for turns and shifts alike).
"""

from __future__ import annotations

import pytest
from role_fixtures import board, pad, part

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import PartMove, apply_moves, labels_to_place, nearest_fit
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
    """Two columns of parts leave a 2.5 mm slot: R1 standing (2 mm) fits, lying (4 mm) does not."""
    walls = [part(f"W{x}{y}", x, y) for x in (10, 16.5) for y in range(14, 27, 2)]
    text = board(*walls, R1)
    move = nearest_fit(text, "R1", (13.25, 20))
    assert move is not None
    assert move.rotate % 180 == 90
    applied = apply_moves(text, [move], caps={})
    assert applied.misfits == ()
    x, y = _centre(applied.text, "R1")
    assert ((x - 13.25) ** 2 + (y - 20) ** 2) ** 0.5 < 1.0


def test_the_nearest_fit_takes_a_slot_the_courtyards_leave_free_though_narrower_than_the_packing_gap() -> None:
    """A 2.5 mm slot holds R1 standing (2 mm) with 0.25 mm a side: apply_moves accepts it, so nearest_fit offers it.

    The placer packs parts 1 mm apart; a repair judged by apply_moves only needs the courtyards clear (rule 26).
    """
    walls = [part(f"W{x}{y}", x, y) for x in (10, 16.5) for y in range(14, 27, 2)]
    text = board(*walls, R1)
    move = nearest_fit(text, "R1", (13.25, 20))
    assert move is not None
    applied = apply_moves(text, [move], caps={})
    assert applied.misfits == ()
    x, y = _centre(applied.text, "R1")
    assert ((x - 13.25) ** 2 + (y - 20) ** 2) ** 0.5 < 1.0


def test_the_nearest_fit_does_not_keep_room_for_another_parts_label() -> None:
    """Above W1 is where the placer keeps W1's silkscreen label; R1 may stand there, as apply_moves allows.

    Measured: with the room kept, R1 goes 2 mm further up (y 7.5); without it, onto the 0.5 mm grid spot at y 9.5.
    """
    labelled = part("W1", 30, 12).replace('(layer "F.Fab")', '(layer "F.SilkS")', 1)
    assert '"F.SilkS"' in labelled  # the fixture's premise: a silkscreen label, the kind the placer keeps room for
    text = board(labelled, part("R1", 10, 30, pad("1", -1, 0, "A"), pad("2", 1, 0, "B")))
    move = nearest_fit(text, "R1", (30, 9.75))
    assert move is not None
    applied = apply_moves(text, [move], caps={})
    assert applied.misfits == ()
    x, y = _centre(applied.text, "R1")
    assert ((x - 30) ** 2 + (y - 9.75) ** 2) ** 0.5 < 0.5


def _labelled(ref: str, x: float, y: float, at: tuple[float, float], layer: str = "F.SilkS") -> str:
    """A fixture part whose reference stands at ``at`` from its origin, on ``layer``."""
    return part(ref, x, y).replace('(at 0 -2.5) (layer "F.Fab")', f'(at {at[0]} {at[1]}) (layer "{layer}")', 1)


def test_the_labels_to_place_after_a_move_are_the_moved_parts_and_the_labels_they_cover() -> None:
    """R1 now stands on (30, 5): W1's silkscreen label there is covered; W2's is elsewhere, W3's is fab, W4's back."""
    text = board(
        part("R1", 30, 5),
        _labelled("W1", 30, 12, (0, -7)),
        _labelled("W2", 50, 12, (0, -7)),
        _labelled("W3", 30, 20, (0, -15), layer="F.Fab"),
        _labelled("W4", 40, 12, (-10, -7), layer="B.SilkS"),
    )
    assert labels_to_place(text, ["R1"]) == ("R1", "W1")


def test_the_labels_to_place_keep_the_moved_parts_order_and_name_a_covered_label_once() -> None:
    text = board(
        part("R2", 10, 5), part("R1", 30, 5), _labelled("W1", 30, 12, (0, -7)), _labelled("W5", 10, 12, (20, -7))
    )
    assert labels_to_place(text, ["R2", "R1"]) == ("R2", "R1", "W1", "W5")
