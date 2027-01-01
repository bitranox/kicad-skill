"""A list of part moves, as an LLM or a person proposes them, applied exactly; the parts that no longer fit are named.

The moves are judged together: one move may make room another needs, so the fit is checked once, after all of them.
A part's decoupling caps move with it by default, as one rigid group (the user's rule for turns and shifts alike). A
block move takes a group of parts, a block by its name or the parts it lists, and turns it about the centre of the
box around all their courtyards.
"""

from __future__ import annotations

import cProfile
import tracemalloc
from typing import TYPE_CHECKING

import pytest
from read_count import reads
from role_fixtures import board, pad, part

from kicad_skill.adapters.operations.routing_inputs import MAX_MOVED_PARTS as MAX_MOVED
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import BlockMove, PartMove, apply_moves, labels_to_place, nearest_fit
from kicad_skill.domain.placement import PlacementError, shift_group, turn_block

if TYPE_CHECKING:
    from collections.abc import Callable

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


#: The blocks the roles give U1, C1 and R1: U1 and its cap in ``mcu``, R1 in ``out``.
BLOCKS = {"U1": "mcu", "C1": "mcu", "R1": "out"}


def _pad(text: str, reference: str, number: str) -> tuple[float, float]:
    found = next(fp for fp in read_board(text).footprints if fp.reference == reference)
    centre = next(p for p in found.pads if p.number == number).centre
    return (round(centre.x, 6), round(centre.y, 6))


def test_a_block_turns_about_the_centre_of_the_box_around_all_its_courtyards() -> None:
    """U1's courtyard spans x 18..22, R1's 28..32, both y 9..11: the joint centre is (25, 10). U1's pad 8 lies at
    (18.5, 10), 6.5 mm left of it; a quarter turn counter-clockwise on screen (y down) puts it 6.5 mm below, at
    (25, 16.5). Turned about U1's own centre (20, 10), as a part move turns, it would land at (20, 11.5)."""
    move = BlockMove(parts=("U1", "R1"), rotate=90, caps_along=False)
    applied = apply_moves(board(U1, C1, R1), [move], caps=CAPS)
    assert _pad(applied.text, "U1", "8") == (25, 16.5)
    assert _origin(applied.text, "U1") == (25, 15)
    assert _origin(applied.text, "R1") == (25, 5)
    assert _origin(applied.text, "C1") == (20, 13), "caps_along false leaves C1"
    assert applied.moved == ("U1", "R1")


def test_a_blocks_caps_go_along_and_count_in_its_box() -> None:
    """With C1 along the box is x 18..32, y 9..14, centre (25, 11.5): a half turn swaps the three across it."""
    applied = apply_moves(board(U1, C1, R1), [BlockMove(parts=("U1", "R1"), rotate=180)], caps=CAPS)
    assert applied.moved == ("U1", "R1", "C1")
    assert (_origin(applied.text, "U1"), _origin(applied.text, "R1"), _origin(applied.text, "C1")) == (
        (30, 13),
        (20, 13),
        (30, 10),
    )


def test_a_block_by_name_moves_the_parts_the_roles_put_in_it_and_no_other() -> None:
    applied = apply_moves(board(U1, C1, R1), [BlockMove(block="mcu", shift=(0, 5))], caps={}, blocks=BLOCKS)
    assert applied.moved == ("U1", "C1")
    assert (_origin(applied.text, "U1"), _origin(applied.text, "C1"), _origin(applied.text, "R1")) == (
        (20, 15),
        (20, 18),
        (30, 10),
    )


def test_a_block_the_roles_do_not_name_is_refused_naming_the_blocks_they_do() -> None:
    with pytest.raises(PlacementError, match="the board has no block 'power'; its blocks are mcu, out"):
        apply_moves(board(U1, C1, R1), [BlockMove(block="power", shift=(1, 0))], caps={}, blocks=BLOCKS)


@pytest.mark.parametrize("blocks", [None, {"U1": "", "C1": "", "R1": ""}], ids=["none-given", "all-unblocked"])
def test_a_block_by_name_on_a_board_naming_no_blocks_says_where_blocks_come_from(
    blocks: dict[str, str] | None,
) -> None:
    """A part in no block has the block ``""``; that name is no block either."""
    with pytest.raises(PlacementError, match=r"names no blocks.*pass the board's netlist.*roles file"):
        apply_moves(board(U1, C1, R1), [BlockMove(block="", shift=(1, 0))], caps={}, blocks=blocks)


#: Block moves that name their group both ways or neither, or move it nothing, and the words each refusal carries.
UNMOVABLE: dict[str, tuple[Callable[[], BlockMove], str]] = {
    "both": (lambda: BlockMove(block="mcu", parts=("U1", "R1"), shift=(1, 0)), "one of the two"),
    "neither": (lambda: BlockMove(shift=(1, 0)), "one of the two"),
    "full-turn": (lambda: BlockMove(block="mcu", rotate=360), "block mcu turns and shifts nothing"),
    "no-motion": (lambda: BlockMove(parts=("U1", "R1")), "parts U1, R1 turns and shifts nothing"),
}


@pytest.mark.parametrize(("make", "problem"), UNMOVABLE.values(), ids=UNMOVABLE.keys())
def test_a_block_move_names_its_group_one_way_and_moves_it(make: Callable[[], BlockMove], problem: str) -> None:
    with pytest.raises(PlacementError, match=problem):
        make()


def test_a_block_holding_a_part_the_board_lacks_is_refused_whole() -> None:
    with pytest.raises(PlacementError, match="no footprint R9"):
        apply_moves(board(U1, C1, R1), [BlockMove(parts=("U1", "R9"), rotate=90)], caps=CAPS)


@pytest.mark.parametrize(
    "move", [BlockMove(parts=("U1", "R1"), shift=(1, 0)), BlockMove(parts=("U1", "R1"), rotate=90)]
)
def test_a_block_holding_a_locked_part_is_refused_whether_shifted_or_turned(move: BlockMove) -> None:
    text = board(U1, C1, R1)
    at = text.index("(at 30 10")
    locked = text[:at] + "(locked yes) " + text[at:]
    with pytest.raises(PlacementError, match="R1 is locked"):
        apply_moves(locked, [move], caps=CAPS)


@pytest.mark.parametrize(
    ("parts", "rotate", "problem"), [((), 90, "names no part"), (("U1",), -720, "nothing to turn")]
)
def test_a_block_turn_of_no_part_or_by_whole_turns_is_refused(
    parts: tuple[str, ...], rotate: float, problem: str
) -> None:
    """Refused as a placement error with its reason, not any error the empty or unturned group happens to raise."""
    with pytest.raises(ValueError) as refused:
        turn_block(board(U1, C1, R1), parts, rotate)
    assert (type(refused.value), problem in str(refused.value)) == (PlacementError, True)


def test_a_part_named_twice_in_a_block_turn_is_turned_once() -> None:
    once = turn_block(board(U1, C1, R1), ["U1", "R1"], 90)
    assert turn_block(board(U1, C1, R1), ["U1", "R1", "U1"], 90) == once


def _grid(count: int) -> str:
    """A board of ``count`` two-pad parts R0, R1, ... in rows of 16."""
    return board(
        *(
            part(f"R{i}", 5 + (i % 16) * 2.5, 5 + (i // 16) * 1.5, pad("1", -1, 0, f"N{i}"), pad("2", 1, 0, f"M{i}"))
            for i in range(count)
        )
    )


def _turn_peak(text: str, parts: list[str]) -> int:
    """The peak memory of one turn of ``parts``, bytes."""
    tracemalloc.start()
    try:
        turn_block(text, parts, 90)
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def _turn_calls(text: str, parts: list[str]) -> int:
    """The function calls one turn of ``parts`` makes, Python and C, as cProfile counts them."""
    profile = cProfile.Profile()
    profile.enable()
    try:
        turn_block(text, parts, 90)
    finally:
        profile.disable()
    return sum(entry.callcount for entry in profile.getstats())


def _extra_calls(board_parts: int, few: list[str], every: list[str]) -> int:
    """How many more calls turning ``every`` makes than turning ``few``, on a board of ``board_parts`` parts."""
    text = _grid(board_parts)
    return _turn_calls(text, every) - _turn_calls(text, few)


def _shift_reads(text: str, parts: int) -> int:
    """How often a shift of the first ``parts`` parts reads the board."""
    return reads(lambda: shift_group(text, [f"R{i}" for i in range(parts)], (1, 0)))


def test_a_block_turn_reads_the_board_once_whatever_the_number_of_its_parts() -> None:
    """Turning 8 times as many parts adds work that does not grow with the board: the board is read and its footprints
    indexed once, whatever the number of parts, and its text held once, so memory does not follow the part count.

    The work is counted in function calls, not timed. A timing ratio could not separate the two designs on a loaded
    machine: alone, turning 256 parts took about 1.4 times as long as turning 32 (a scan of the board per part: 2.1 to
    3.9 times), and while ``make test-all`` ran every interpreter's suite at once the same code read 2.1 by wall clock
    and 2.4 by thread CPU time (measured 2026-12-14). Call counts do not move with load: the extra calls were 68,768 on
    boards of 256, 512 and 1,024 parts alike, and with a scan per part they grew with the board (356,384, 643,104,
    1,216,544). A shift is held to the same by how often it reads the board: 4 parts or 40, once.
    """
    few, every = [f"R{i}" for i in range(MAX_MOVED // 8)], [f"R{i}" for i in range(MAX_MOVED)]
    text = _grid(MAX_MOVED)
    few_peak, all_peak = _turn_peak(text, few), _turn_peak(text, every)
    assert all_peak < few_peak * 1.25, (few_peak, all_peak)
    small, large = _extra_calls(MAX_MOVED, few, every), _extra_calls(2 * MAX_MOVED, few, every)
    assert large < small * 1.05, (small, large)
    assert [_shift_reads(text, parts) for parts in (4, 40)] == [1, 1]
