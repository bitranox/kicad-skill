"""New straights cut where a short piece of their net starts on them, and nothing else changed."""

from __future__ import annotations

import pytest
from redraw_fixtures import track
from test_pcb_redraw_problem import board

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.track_joints import cut_at_joints

XY = tuple[float, float]
Line = tuple[XY, XY]

RUN = track("A", (2, 5), (8, 5), width=0.6)


def lines(text: str, net: str = "A") -> set[Line]:
    return {((one.start.x, one.start.y), (one.end.x, one.end.y)) for one in read_board(text).tracks if one.net == net}


def arc(start: XY, mid: XY, end: XY) -> str:
    points = " ".join(f"({name} {at[0]} {at[1]})" for name, at in (("start", start), ("mid", mid), ("end", end)))
    return f'(arc {points} (width 0.6) (layer "F.Cu") (net "A"))'


@pytest.mark.parametrize(
    "piece",
    [
        track("A", (7.9, 5), (7.95, 4.95), width=0.6),
        track("A", (7.95, 4.95), (7.9, 5), width=0.6),
        track("A", (7.9, 5), (7.9, 4.4), width=0.6),
        arc((7.9, 5), (7.9438, 4.8), (8.1, 4.6)),
    ],
    ids=["a short piece", "written the other way", "as far as the copper reaches", "an arc"],
)
def test_a_straight_is_cut_where_a_piece_within_its_copper_starts(piece: str) -> None:
    cut = cut_at_joints(board(RUN, piece), standing=board())
    assert lines(cut) - lines(board(piece)) == {((2, 5), (7.9, 5)), ((7.9, 5), (8, 5))}


@pytest.mark.parametrize(
    "piece",
    [
        track("A", (7.9, 5), (7.9, 4.3), width=0.6),
        track("A", (8, 5), (8.05, 4.95), width=0.6),
        track("A", (2, 5), (2, 4.9), width=0.6),
        track("B", (7.9, 5), (7.95, 4.95), width=0.6),
        track("A", (7.9, 5), (7.95, 4.95), width=0.6, layer="B.Cu"),
    ],
    ids=["a piece that leaves the copper", "at its end", "at its start", "another net", "the other side"],
)
def test_a_straight_that_needs_no_cut_stays_as_it_is(piece: str) -> None:
    text = board(RUN, piece)
    assert cut_at_joints(text, standing=board()) == text


def test_two_joints_make_three_pieces_and_one_joint_of_two_pieces_one_cut() -> None:
    pieces = [((7, 5), (7.05, 4.95)), ((3, 5), (3.05, 5.05)), ((3, 5), (3.05, 4.95))]
    text = cut_at_joints(board(RUN, *(track("A", a, b, width=0.6) for a, b in pieces)), standing=board())
    assert lines(text) - set(pieces) == {((2, 5), (3, 5)), ((3, 5), (7, 5)), ((7, 5), (8, 5))}


def test_a_piece_that_starts_beside_the_middle_line_cuts_it_across_from_there() -> None:
    text = cut_at_joints(board(RUN, track("A", (7, 4.9), (7, 4.8), width=0.6)), standing=board())
    assert lines(text) == {((2, 5), (7, 5)), ((7, 5), (8, 5)), ((7, 4.9), (7, 4.8))}


def test_a_piece_whose_far_end_touches_the_edge_of_the_copper_still_cuts() -> None:
    run, piece = track("A", (2, 5), (8, 5), width=0.5), track("A", (7.5, 5), (7.5, 4.5), width=0.5)
    assert len(lines(cut_at_joints(board(run, piece), standing=board()))) == 3


def test_a_start_a_rounding_step_off_the_line_is_the_joint_itself() -> None:
    """Both halves and the piece meet in one point as the file writes it: a node to whoever reads the tracks."""
    text = cut_at_joints(board(RUN, track("A", (7, 5.0001), (7.05, 4.95), width=0.6)), standing=board())
    assert lines(text) == {((2, 5), (7, 5.0001)), ((7, 5.0001), (8, 5)), ((7, 5.0001), (7.05, 4.95))}


def test_a_track_of_the_standing_board_is_not_cut() -> None:
    piece = track("A", (7.9, 5), (7.95, 4.95), width=0.6)
    text = board(RUN, piece)
    assert cut_at_joints(text, standing=board(RUN)) == text
    assert cut_at_joints(text, standing=board(piece)) != text


def test_both_halves_keep_what_the_straight_had() -> None:
    ident = "00000000-0000-4000-8000-000000000001"
    held = RUN.replace("(segment ", "(segment (locked yes) ")[:-1] + f' (uuid "{ident}"))'
    group = f'(group "mine" (uuid "00000000-0000-4000-8000-000000000009") (members "{ident}"))'
    text = cut_at_joints(board(held, track("A", (7.9, 5), (7.95, 4.95), width=0.6), group), standing=board())
    halves = [line for line in text.splitlines() if "(segment" in line and "4.95" not in line]
    assert len(halves) == 2
    for half in halves:
        assert "(width 0.6)" in half
        assert "(locked yes)" in half
        uuid = half.split('(uuid "')[1].split('"')[0]
        assert text.count(uuid) == 2  # the group lists it
