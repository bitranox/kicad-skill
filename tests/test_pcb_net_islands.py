"""Which pads of a ground net its copper leaves cut off from the net's main copper.

KiCad's DRC names a link between two fill pieces at position (0, 0), so it cannot say which pads an island holds;
the place step needs those pads to make room beside them.
"""

from __future__ import annotations

from role_fixtures import board, filled, pad, part, track, via

from kicad_skill.domain.pcb.net_islands import cut_off_pads

#: The front pour in two pieces, the left one joined by the via at (5, 10) to the back pour under it.
FRONT = filled("F.Cu", (0, 0, 20, 20), (25, 0, 40, 20))
BACK = filled("B.Cu", (0, 0, 20, 20))
JOINED = via(5, 10, "GND")
#: J1's GND pad on the front island.
J1 = part("J1", 32, 10, pad("1", 0, 0, "GND"), pad("2", 3, 0, "SIG"))


def test_a_pad_on_a_piece_nothing_joins_is_cut_off() -> None:
    assert cut_off_pads(board(FRONT, BACK, JOINED, J1), "GND") == (("J1", "1"),)


def test_a_track_of_the_net_from_the_main_piece_joins_it() -> None:
    joined = track("GND", (15, 10), (28, 10))
    assert cut_off_pads(board(FRONT, BACK, JOINED, J1, joined), "GND") == ()


def test_a_track_of_another_net_joins_nothing() -> None:
    other = track("SIG", (15, 10), (28, 10))
    assert cut_off_pads(board(FRONT, BACK, JOINED, J1, other), "GND") == (("J1", "1"),)


def test_a_via_into_a_back_pour_the_main_piece_reaches_joins_it() -> None:
    back = filled("B.Cu", (0, 0, 40, 20))
    assert cut_off_pads(board(FRONT, back, JOINED, J1, via(30, 10, "GND")), "GND") == ()


def test_a_back_pour_under_the_island_joins_nothing_without_a_via() -> None:
    back = filled("B.Cu", (0, 0, 40, 20))
    assert cut_off_pads(board(FRONT, back, JOINED, J1), "GND") == (("J1", "1"),)


def test_a_through_hole_pad_joins_both_layers() -> None:
    back = filled("B.Cu", (0, 0, 40, 20))
    hole = '(pad "1" thru_hole circle (at 0 0) (size 1.6 1.6) (drill 0.8) (layers "*.Cu") (net "GND"))'
    tht = (
        f'\t(footprint "Lib:TH" (layer "F.Cu") (at 30 10) (property "Reference" "J2" (at 0 -2) (layer "F.Fab")) {hole})'
    )
    assert cut_off_pads(board(FRONT, back, JOINED, J1, tht), "GND") == ()


def test_a_pad_no_copper_of_its_net_reaches_is_cut_off() -> None:
    far = part("R9", 45, 30, pad("1", 0, 0, "GND"), pad("2", 2, 0, "SIG"))
    assert cut_off_pads(board(FRONT, BACK, JOINED, far, track("GND", (15, 10), (28, 10)), J1), "GND") == (("R9", "1"),)


def test_a_track_chain_reaches_a_pad_off_the_pour() -> None:
    far = part("R9", 45, 30, pad("1", 0, 0, "GND"), pad("2", 2, 0, "SIG"))
    chain = [track("GND", (15, 10), (45, 10)), track("GND", (45, 10), (45, 30))]
    joined = track("GND", (15, 12), (28, 12))
    assert cut_off_pads(board(FRONT, BACK, JOINED, far, J1, joined, *chain), "GND") == ()


def test_the_pads_of_other_nets_are_not_judged() -> None:
    assert cut_off_pads(board(FRONT, BACK, JOINED, J1), "SIG") == ()


def test_a_net_without_fill_has_nothing_to_judge() -> None:
    assert cut_off_pads(board(J1), "GND") == ()


def test_the_main_copper_is_the_group_with_the_most_fill_even_without_a_pad() -> None:
    # the larger back pour holds no pad; the front island with J1 is the smaller group and is what is cut off
    front = filled("F.Cu", (25, 0, 30, 20))
    back = filled("B.Cu", (0, 0, 20, 40))
    assert cut_off_pads(board(front, back, J1), "GND") == (("J1", "1"),)


def test_copper_of_the_net_on_another_layer_joins_nothing_where_it_only_crosses_under() -> None:
    """A back track from the main pour runs under the island's front pad: no via, so no joint."""
    under = track("GND", (15, 10), (32, 10), layer="B.Cu")
    assert cut_off_pads(board(FRONT, BACK, JOINED, J1, under), "GND") == (("J1", "1"),)


def test_a_pad_whose_centre_sits_in_the_fill_gap_beside_a_piece_is_joined_to_it() -> None:
    """KiCad fills around a pad with a thermal gap, so the pad's centre can lie just outside the piece."""
    beside = part("J2", 21, 10, pad("1", 0, 0, "GND"))
    assert cut_off_pads(board(FRONT, BACK, JOINED, J1, beside), "GND") == (("J1", "1"),)


def test_pieces_of_two_zones_of_the_net_that_meet_edge_to_edge_are_one() -> None:
    left = filled("F.Cu", (0, 0, 25, 20))
    right = filled("F.Cu", (25, 0, 40, 20), name="pour GND 2")
    assert cut_off_pads(board(left, right, J1), "GND") == ()
