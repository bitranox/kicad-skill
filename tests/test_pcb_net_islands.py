"""Which pads of a ground net its copper leaves cut off from the net's main copper.

KiCad's DRC names a link between two fill pieces at position (0, 0), so it cannot say which pads an island holds;
the place step needs those pads to make room beside them.
"""

from __future__ import annotations

from role_fixtures import board, filled, pad, part, track, via

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.net_islands import (
    cut_off_pads,
    cut_off_places,
    joined_copper,
    joined_pads,
    parted_places,
    unpoured_places,
)
from kicad_skill.domain.pcb.polygon import Point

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


def test_a_pad_no_fill_reaches_is_unpoured_though_a_track_joins_it() -> None:
    far = part("R9", 45, 30, pad("1", 0, 0, "GND"), pad("2", 2, 0, "SIG"))
    chain = [track("GND", (15, 10), (45, 10)), track("GND", (45, 10), (45, 30))]
    # J1 stands on a piece of its own: the pour reaches it, though that piece is cut off
    found = unpoured_places(board(FRONT, BACK, JOINED, far, J1, *chain), "GND")
    assert [(one.reference, one.number) for one in found] == [("R9", "1")]


def test_a_pad_a_via_joins_to_a_fill_is_not_unpoured() -> None:
    back = filled("B.Cu", (0, 0, 50, 40))
    far = part("R9", 45, 30, pad("1", 0, 0, "GND"))
    assert len(unpoured_places(board(back, far), "GND")) == 1
    assert unpoured_places(board(back, far, via(45, 30, "GND")), "GND") == ()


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


# --- a pour on an inner layer: cut_off_places reads every copper layer, cut_off_pads the outer two ---

PLANE = filled("In1.Cu", (0, 0, 40, 20))


def _span(x: float, y: float, *layers: str) -> str:
    """A via of the net between the two layers given."""
    return via(x, y, "GND").replace('"F.Cu" "B.Cu"', " ".join(f'"{layer}"' for layer in layers))


def _places(*items: str) -> list[str]:
    return [place.name for place in cut_off_places(board(*items), "GND")]


def test_a_pad_with_no_way_down_to_an_inner_plane_is_cut_off() -> None:
    assert _places(PLANE, J1) == ["J1.1"]


def test_a_via_or_a_through_hole_joins_a_pad_to_an_inner_plane() -> None:
    hole = pad("1", 0, 0, "GND").replace("smd rect", "thru_hole rect").replace('"F.Cu"', '"*.Cu"')
    assert _places(PLANE, J1, via(32, 10, "GND")) == []
    assert _places(PLANE, part("J2", 32, 10, hole)) == []


def test_a_track_on_an_inner_layer_joins_two_pieces_of_the_plane() -> None:
    split, over = filled("In1.Cu", (0, 0, 20, 20), (25, 0, 40, 20)), (via(32, 10, "GND"), via(5, 10, "GND"))
    left = part("J3", 5, 10, pad("1", 0, 0, "GND"))
    assert _places(split, J1, left, *over) == ["J1.1"]
    assert _places(split, J1, left, *over, track("GND", (15, 5), (30, 5), layer="In1.Cu")) == []
    assert _places(split, J1, left, *over, track("GND", (15, 5), (30, 5), layer="In2.Cu")) == ["J1.1"]


def test_a_blind_via_joins_the_layers_it_spans_and_no_other() -> None:
    deep = filled("In2.Cu", (0, 0, 40, 20))
    assert _places(PLANE, J1, _span(32, 10, "F.Cu", "In1.Cu")) == []
    assert _places(PLANE, J1, _span(32, 10, "F.Cu", "In2.Cu")) == []
    assert _places(deep, J1, _span(32, 10, "F.Cu", "In1.Cu")) == ["J1.1"]
    assert _places(filled("B.Cu", (0, 0, 40, 20)), J1, _span(32, 10, "In1.Cu", "F.Cu")) == ["J1.1"]
    assert _places(PLANE, J1, _span(32, 10, "In2.Cu", "B.Cu")) == ["J1.1"]


def test_the_placement_commands_keep_reading_the_outer_layers_only() -> None:
    back, blind = filled("B.Cu", (0, 0, 40, 20)), _span(32, 10, "F.Cu", "In1.Cu")
    assert cut_off_pads(board(PLANE, J1), "GND") == ()
    assert cut_off_pads(board(PLANE, back, J1, blind), "GND") == ()
    assert _places(back, J1, blind) == ["J1.1"]


# --- which pads of a net are joined with each other, whichever holds the main copper ---


def _groups(*items: str) -> list[list[str]]:
    """The pads of ``GND`` in their joined groups, from what the board's text says of two nets at once."""
    found = joined_pads(board(*items), ["GND", "OTHER"])
    assert (list(found), found["OTHER"]) == (["GND", "OTHER"], {})
    groups: dict[int, list[str]] = {}
    for one, group in found["GND"].items():
        groups.setdefault(group, []).append(one.name)
    return sorted(groups.values())


def test_pads_are_grouped_by_the_copper_that_joins_them_on_any_layer() -> None:
    left = part("J3", 5, 10, pad("1", 0, 0, "GND"))
    down = (via(32, 10, "GND"), via(5, 10, "GND"))
    assert _groups(PLANE, J1, left) == [["J1.1"], ["J3.1"]]
    assert _groups(PLANE, J1, left, *down) == [["J1.1", "J3.1"]]
    assert _groups(filled("In1.Cu", (0, 0, 20, 20), (25, 0, 40, 20)), J1, left, *down) == [["J1.1"], ["J3.1"]]


def test_pads_on_one_of_several_pieces_are_one_group() -> None:
    split = filled("F.Cu", (0, 0, 20, 20), (25, 0, 40, 20))
    left, beside = (part(ref, x, 10, pad("1", 0, 0, "GND")) for ref, x in (("J3", 5), ("J4", 28)))
    assert _groups(split, J1, left, beside) == [["J1.1", "J4.1"], ["J3.1"]]


def test_each_pad_via_and_track_of_a_net_is_told_the_group_it_is_joined_in() -> None:
    bent, lone_track = (
        (track("GND", (5, 10), (9, 10)), track("GND", (9, 10), (9, 14))),
        track("GND", (50, 10), (55, 10)),
    )
    arc = '(arc (start 9 14) (mid 11 16) (end 13 14) (width 0.25) (layer "F.Cu") (net "GND"))'
    pads = part("J3", 5, 10, pad("1", 0, 0, "GND"), pad("2", 0, 3, "SIG"))
    found = joined_copper(
        read_board(board(J1, pads, *bent, arc, lone_track, via(13, 14, "GND"), via(45, 2, "SIG"), via(60, 2, "GND"))),
        "GND",
    )
    assert len(found.pads) == 2
    lone, mine = found.pads
    assert found.tracks == (mine, mine, mine, found.tracks[3])
    assert found.vias == (mine, found.vias[1])
    assert len({lone, mine, found.tracks[3], found.vias[1]}) == 4


def test_a_track_joins_pads_of_a_net_with_no_fill_at_all() -> None:
    left = part("J3", 5, 10, pad("1", 0, 0, "GND"))
    assert _groups(J1, left) == [["J1.1"], ["J3.1"]]
    assert _groups(J1, left, track("GND", (5, 10), (32, 10))) == [["J1.1", "J3.1"]]


# --- places that have to be one piece


def test_places_on_one_piece_or_joined_by_a_via_are_together() -> None:
    text = board(FRONT, BACK, JOINED)
    assert parted_places(text, "GND", [(("F.Cu", Point(2, 2)), ("F.Cu", Point(18, 18)))]) == (False,)
    assert parted_places(text, "GND", [(("F.Cu", Point(2, 2)), ("B.Cu", Point(18, 18)))]) == (False,)


def test_places_on_two_pieces_are_parted_until_a_track_joins_them() -> None:
    apart = [(("F.Cu", Point(2, 2)), ("F.Cu", Point(32, 10))), (("F.Cu", Point(2, 2)),)]
    assert parted_places(board(FRONT, BACK, JOINED), "GND", apart) == (True, False)
    joined = track("GND", (15, 10), (28, 10))
    assert parted_places(board(FRONT, BACK, JOINED, joined), "GND", apart) == (False, False)


def test_a_pad_off_the_pour_is_a_place_and_one_without_copper_is_none() -> None:
    far = part("R9", 45, 30, pad("1", 0, 0, "GND"), pad("2", 2, 0, "SIG"))
    text = board(FRONT, BACK, JOINED, far)
    on_pour, bare = ("F.Cu", Point(2, 2)), ("F.Cu", Point(60, 60))
    assert parted_places(text, "GND", [(on_pour, ("F.Cu", Point(45, 30))), (on_pour, bare)]) == (True, False)
    # the pad is on the front only: nothing of the net lies there on the back
    assert parted_places(text, "GND", [(on_pour, ("B.Cu", Point(45, 30)))]) == (False,)
