"""Moving and turning one footprint in a board file: only that footprint's placement numbers change.

The expected numbers are worked by hand from KiCad's convention (y down, a positive angle turns
counter-clockwise on screen); ``test_footprint_move_kicad_oracle.py`` checks the same edit against
pcbnew's own rotation.
"""

from __future__ import annotations

import pytest

from kicad_skill.domain.placement import FootprintMove, Pivot, PlacementError, move_footprint, turn_group

COURTYARD = "".join(
    f'\t\t(fp_line (start {a}) (end {b}) (stroke (width 0.05) (type solid)) (layer "F.CrtYd") (uuid "c{i}"))\n'
    for i, (a, b) in enumerate([("-1 -1", "3 -1"), ("3 -1", "3 1"), ("3 1", "-1 1"), ("-1 1", "-1 -1")])
)
BOARD = (
    "(kicad_pcb\n"
    "\t(version 20260206)\n"
    '\t(footprint "R"\n'
    '\t\t(layer "F.Cu")\n'
    '\t\t(uuid "fp-1")\n'
    "\t\t(at 10 20)\n"
    '\t\t(property "Reference" "R1"\n\t\t\t(at 0 -2 0)\n\t\t\t(layer "F.SilkS")\n\t\t)\n'
    + COURTYARD
    + '\t\t(fp_line (start -5 -5) (end 7 -5) (stroke (width 0.1) (type solid)) (layer "F.SilkS") (uuid "s1"))\n'
    '\t\t(pad "1" thru_hole circle (at 0 0) (size 1 1) (drill 0.5) (layers "*.Cu"))\n'
    '\t\t(pad "2" thru_hole circle (at 2 0) (size 1 1) (drill 0.5) (layers "*.Cu"))\n'
    '\t\t(zone (layer "F.Cu") (polygon (pts (xy 10 20) (xy 11 20) (xy 11 21))))\n'
    "\t)\n"
    '\t(footprint "R"\n\t\t(layer "F.Cu")\n\t\t(at 50 50)\n\t\t(property "Reference" "R2" (at 0 0 0))\n\t)\n'
    '\t(segment (start 10 20) (end 30 20) (width 0.25) (layer "F.Cu") (net "A"))\n'
    ")\n"
)


def test_a_quarter_turn_about_the_courtyard_centre_turns_origin_pads_texts_and_zones() -> None:
    moved = move_footprint(BOARD, "R1", rotate=90)
    assert moved.pivot == (11.0, 20.0)
    assert (moved.before.x, moved.before.y, moved.before.angle) == (10, 20, 0)
    assert (moved.after.x, moved.after.y, moved.after.angle) == (11, 21, 90)
    expected = (
        BOARD.replace("(at 10 20)", "(at 11 21 90)")
        .replace("(at 0 -2 0)", "(at 0 -2 90)")
        .replace("(at 0 0) (size", "(at 0 0 90) (size")
        .replace("(at 2 0) (size", "(at 2 0 90) (size")
        .replace("(xy 10 20) (xy 11 20) (xy 11 21)", "(xy 11 21) (xy 11 20) (xy 12 20)")
    )
    assert moved.text == expected


def test_turning_about_the_origin_keeps_the_origin_where_kicad_keeps_it() -> None:
    moved = move_footprint(BOARD, "R1", rotate=90, about=Pivot.ORIGIN)
    assert moved.pivot == (10.0, 20.0)
    assert (moved.after.x, moved.after.y, moved.after.angle) == (10, 20, 90)
    assert "(xy 10 20) (xy 10 19) (xy 11 19)" in moved.text


def test_a_move_without_a_turn_rewrites_the_origin_and_shifts_the_zone_only() -> None:
    moved = move_footprint(BOARD, "R1", to=(30.5, 40.25))
    expected = BOARD.replace("(at 10 20)", "(at 30.5 40.25)").replace(
        "(xy 10 20) (xy 11 20) (xy 11 21)", "(xy 30.5 40.25) (xy 31.5 40.25) (xy 31.5 41.25)"
    )
    assert moved.text == expected


def test_a_move_and_a_turn_together_end_at_the_given_origin_and_angle() -> None:
    moved = move_footprint(BOARD, "R1", to=(0, 0), rotate=-90)
    assert (moved.after.x, moved.after.y, moved.after.angle) == (0, 0, -90)
    assert "(at 0 0 270) (size" in moved.text  # pads take KiCad's 0..360 range


def test_angles_wrap_into_kicads_ranges() -> None:
    board = BOARD.replace("(at 10 20)", "(at 10 20 170)").replace("(at 2 0)", "(at 2 0 170)")
    moved = move_footprint(board, "R1", rotate=30, about=Pivot.ORIGIN)
    assert moved.after.angle == -160
    assert "(at 10 20 -160)" in moved.text
    assert "(at 2 0 200)" in moved.text


def test_a_full_turn_writes_no_angle_where_there_was_none() -> None:
    moved = move_footprint(BOARD, "R1", rotate=360, about=Pivot.ORIGIN)
    assert moved.text == BOARD


def test_without_a_courtyard_the_outline_of_shapes_and_pads_is_the_centre() -> None:
    board = BOARD.replace('"F.CrtYd"', '"F.Fab"')
    # the silk line spans x -5..7 at y -5 and the fab box reaches y 1: the box centre is (1, -2) on the part
    assert move_footprint(board, "R1", rotate=90).pivot == (11.0, 18.0)


@pytest.mark.parametrize(
    ("board", "reference", "message"),
    [
        (BOARD, "R9", "no footprint R9"),
        (BOARD.replace('"R2"', '"R1"'), "R1", "2 footprints are R1"),
        (BOARD.replace('(uuid "fp-1")', '(uuid "fp-1")\n\t\t(locked yes)'), "R1", "R1 is locked"),
        (BOARD.replace("\t\t(pad", '\t\t(fp_text_box "t" (start 0 0) (end 1 1))\n\t\t(pad', 1), "R1", "fp_text_box"),
        (BOARD.replace("(at 10 20)", "(at 10 x)", 1), "R1", "not a number"),
    ],
)
def test_what_cannot_be_moved_safely_is_refused(board: str, reference: str, message: str) -> None:
    with pytest.raises(PlacementError, match=message):
        move_footprint(board, reference, rotate=90)


def test_a_request_that_moves_nothing_is_refused() -> None:
    with pytest.raises(PlacementError, match="neither a position nor an angle"):
        move_footprint(BOARD, "R1")
    with pytest.raises(PlacementError, match="by its reference"):
        FootprintMove(" ", rotate=90)


def _at(text: str, reference: str) -> str:
    start = text.index(f'"Reference" "{reference}"')
    footprint = text.rindex("(footprint", 0, start)
    return text[text.index("(at ", footprint) : text.index(")", text.index("(at ", footprint)) + 1]


def test_a_group_turns_about_the_first_parts_centre_and_every_member_turns_with_it() -> None:
    """R1's courtyard centre is (11, 20): R2 at (50, 50) goes to (22 - 50, 40 - 50), turned 180 degrees."""
    moved = turn_group(BOARD, "R1", 180, along=("R2",))
    assert moved.pivot == (11.0, 20.0)
    assert _at(moved.text, "R1") == _at(move_footprint(BOARD, "R1", rotate=180).text, "R1")
    assert _at(moved.text, "R2") == "(at -28 -10 180)"


def test_a_quarter_turn_of_a_group_moves_a_member_counter_clockwise_on_screen() -> None:
    """y points down: (50, 50) is 39 right of and 30 below (11, 20); a quarter turn puts it 30 right and 39 above."""
    assert _at(turn_group(BOARD, "R1", 90, along=("R2",)).text, "R2") == "(at 41 -19 90)"


def test_a_group_with_a_member_that_cannot_move_is_refused_whole() -> None:
    locked = BOARD.replace("\t\t(at 50 50)\n", "\t\t(at 50 50)\n\t\t(locked yes)\n", 1)
    with pytest.raises(PlacementError, match="R2 is locked"):
        turn_group(locked, "R1", 180, along=("R2",))
