"""A ground pour's outline traced from the parts on that ground: one piece per cluster, grown, inside the board."""

from __future__ import annotations

import pytest
from role_fixtures import pad, part

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.ground_split import CLOSE, CORRIDOR, GROW, GroundOutline, Joining, ground_outline
from kicad_skill.domain.pcb.polygon import Point, Polygon

OUTLINE = '\t(gr_rect (start 0 0) (end 80 40) (layer "Edge.Cuts"))'


def _board(*items: str) -> str:
    return "(kicad_pcb (version 20260206)\n" + "\n".join((OUTLINE, *items)) + "\n)\n"


def _r(ref: str, x: float, y: float, ground: str) -> str:
    return part(ref, x, y, pad("1", -1, 0, f"{ref}_A"), pad("2", 1, 0, ground))


def _traced(
    *items: str, net: str = "GNDA", others: tuple[str, ...] = ("GNDD",), join: Joining | None = None
) -> GroundOutline:
    return ground_outline(read_board(_board(*items)), net, others=others, join=join)


def _outline(*items: str, net: str = "GNDA", others: tuple[str, ...] = ("GNDD",)) -> tuple[Polygon, ...]:
    return _traced(*items, net=net, others=others).pieces


def _tie(x: float, y: float, *, flip: bool = False) -> str:
    """A net tie with its GNDA pad at x - 0.5 and its GNDD pad at x + 0.5 (swapped when ``flip``), 0.5 mm pads."""
    a, d = (0.5, -0.5) if flip else (-0.5, 0.5)
    return part("NT1", x, y, pad("1", a, 0, "GNDA", w=0.5, h=0.5), pad("2", d, 0, "GNDD", w=0.5, h=0.5))


def _inside(pieces: tuple[Polygon, ...], point: Point) -> bool:
    return any(piece.contains(point) for piece in pieces)


def test_parts_closer_than_twice_close_share_one_piece() -> None:
    pieces = _outline(_r("R1", 20, 20, "GNDA"), _r("R2", 20 + 3 + 2 * CLOSE - 0.5, 20, "GNDA"))
    assert len(pieces) == 1


def test_parts_far_apart_get_a_piece_each() -> None:
    pieces = _outline(_r("R1", 15, 20, "GNDA"), _r("R2", 60, 20, "GNDA"))
    assert len(pieces) == 2


def test_a_piece_covers_its_parts_grown_by_grow() -> None:
    board = read_board(_board(_r("R1", 40, 20, "GNDA")))
    (piece,) = ground_outline(board, "GNDA", others=()).pieces
    box = board.footprints[0].courtyard_box
    assert piece.box.x0 == pytest.approx(box.x0 - GROW, abs=0.3)
    assert piece.box.x1 == pytest.approx(box.x1 + GROW, abs=0.3)
    assert piece.contains(box.centre)


def test_parts_on_another_ground_are_left_out() -> None:
    pieces = _outline(_r("R1", 15, 20, "GNDA"), _r("R2", 60, 20, "GNDD"))
    assert len(pieces) == 1
    assert not pieces[0].contains(Point(60, 20))


def test_a_piece_at_the_edge_stays_inside_the_board() -> None:
    (piece,) = _outline(_r("R1", 1, 1, "GNDA"))
    assert piece.box.x0 >= 0
    assert piece.box.y0 >= 0


def test_a_piece_at_the_far_edge_stays_inside_the_board() -> None:
    (piece,) = _outline(_r("R1", 79, 39, "GNDA"))
    assert piece.box.x1 <= 80
    assert piece.box.y1 <= 40


def test_no_part_on_the_ground_gives_no_piece() -> None:
    assert _outline(_r("R1", 15, 20, "GNDD")) == ()


def test_every_edge_runs_along_an_axis() -> None:
    pieces = _outline(_r("R1", 20, 20, "GNDA"), _r("R2", 24, 23, "GNDA"))
    for piece in pieces:
        for a, b in piece.edges():
            assert a.x == pytest.approx(b.x) or a.y == pytest.approx(b.y)


def test_a_net_tie_at_a_pieces_edge_leaves_its_other_grounds_pad_outside() -> None:
    pieces = _outline(_r("R1", 30, 20, "GNDA"), _tie(35, 20))
    assert len(pieces) == 1
    assert _inside(pieces, Point(34.5, 20))
    assert not _inside(pieces, Point(35.5, 20))


def test_a_net_tie_far_from_its_ground_gets_a_piece_holding_only_its_own_pad() -> None:
    pieces = _outline(_r("R1", 15, 20, "GNDA"), _tie(60, 20, flip=True))
    assert len(pieces) == 2
    assert _inside(pieces, Point(60.5, 20))
    assert not _inside(pieces, Point(59.5, 20))


def test_a_pad_of_another_ground_at_a_pieces_edge_is_cut_out() -> None:
    # R1 and R3 are closer than 2 x CLOSE, so the gap between them is filled; R2's pad sits in it, at the right edge
    other = part("R2", 32.6, 22.25, pad("1", 0, 0, "GNDD"))
    pieces = _outline(_r("R1", 30, 20, "GNDA"), _r("R3", 30, 24.5, "GNDA"), other)
    assert len(pieces) == 1
    assert not _inside(pieces, Point(32.6, 22.25))
    assert _inside(pieces, Point(31, 20))
    assert _inside(pieces, Point(31, 24.5))


def _wall(x: float, first: int = 1) -> list[str]:
    """GNDA parts stacked from the top edge to the bottom edge at ``x``, closer than 2 x CLOSE: one piece.

    The two end parts sit alike, so leaving either out opens a CORRIDOR at its edge."""
    return [_r(f"R{first + k}", x, y, "GNDA") for k, y in enumerate((1, 6, 11, 16, 21, 26, 31, 34, 39))]


def _digital() -> list[str]:
    return [_r("D1", 10, 20, "GNDD"), _r("D2", 70, 20, "GNDD")]


def test_a_piece_without_a_wall_leaves_nothing_out() -> None:
    traced = _traced(_r("R1", 40, 20, "GNDA"), *_digital())
    assert (traced.left_out, traced.split) == ((), False)


def test_a_wall_across_the_board_leaves_out_the_part_at_its_edge_and_stays_one_piece() -> None:
    traced = _traced(*_wall(40), *_digital())
    assert traced.left_out == ("R1",)
    assert traced.split is False
    (piece,) = traced.pieces
    assert piece.box.y0 > 2
    assert not piece.contains(Point(40, 1))


def test_two_walls_no_single_part_opens_are_reported_split() -> None:
    traced = _traced(*_wall(30), *_wall(50, first=20), *_digital())
    assert traced.split is True
    assert traced.left_out == ()
    assert len(traced.pieces) == 2


def test_a_wall_ending_in_an_edge_connector_leaves_out_the_part_at_the_other_end() -> None:
    wall = _wall(40)
    wall[0] = part("J1", 40, 1, pad("1", -1, 0, "SIG"), pad("2", 1, 0, "GNDA"), fp_id="TerminalBlock:TB_1x02")
    traced = _traced(*wall, *_digital())
    assert traced.left_out == ("R9",)
    assert traced.split is False


def test_a_part_in_the_middle_of_a_wall_is_not_left_out_even_when_its_reference_sorts_first() -> None:
    wall = [w.replace('"R5"', '"R0"') for w in _wall(40)]
    traced = _traced(*wall, *_digital())
    assert traced.left_out == ("R1",)
    assert len(traced.pieces) == 1


def test_a_part_nearer_the_board_edge_than_close_plus_grow_closes_the_path_along_that_edge() -> None:
    wall = _wall(40)
    wall[0] = _r("R1", 40, 3.5, "GNDA")  # courtyard 2.5 mm from the top edge: the closing fills the gap
    traced = _traced(*wall, *_digital())
    assert traced.left_out == ("R1",)
    assert traced.split is False


def test_of_two_parts_that_open_the_wall_the_one_with_fewer_ground_pads_is_left_out() -> None:
    wall = _wall(40)
    wall[0] = part("R1", 40, 1, pad("1", -1, 0, "GNDA"), pad("2", 1, 0, "GNDA"))
    traced = _traced(*wall, *_digital())
    assert traced.left_out == ("R9",)


def test_a_channel_filled_by_another_nets_pads_is_no_path_so_the_part_at_the_edge_is_left_out() -> None:
    # Two clusters, top edge to y 17 and y 25 to the bottom edge: the 6 mm channel between their
    # outlines is free of ground copper, but a pin header's pads fill it, and a pour cannot pass
    # through another net's pads, so the clusters still wall the other ground off.
    clusters = [_r(f"R{k + 1}", 40, y, "GNDA") for k, y in enumerate((1, 6, 11, 16, 26, 31, 34, 39))]
    header = part("JP1", 40, 21, *(pad(str(k + 3), 0, 2.54 * k, f"SIG{k}", w=1.7, h=1.7) for k in range(-2, 3)))
    traced = _traced(*clusters, header, *_digital())
    assert traced.left_out == ("R1",)
    assert traced.split is False


def test_paste_only_pads_in_a_channel_leave_it_open() -> None:
    # The same channel as above, but the header's pads are paste windows without copper (a tab's paste
    # openings): nothing there stops a pour, so there is no wall and nothing is left out.
    clusters = [_r(f"R{k + 1}", 40, y, "GNDA") for k, y in enumerate((1, 6, 11, 16, 26, 31, 34, 39))]
    windows = (f'(pad "" smd rect (at 0 {2.54 * k}) (size 1.7 1.7) (layers "F.Paste") (net ""))' for k in range(-2, 3))
    traced = _traced(*clusters, part("JP1", 40, 21, *windows), *_digital())
    assert (traced.left_out, traced.split) == ((), False)


def test_a_ground_pin_its_own_parts_pins_enclose_is_no_wall() -> None:
    # A fine-pitch part whose ground pin sits 0.3 mm from its other pins: the pour reaches that pin by
    # a spoke or the ground pass by a track, whatever this outline does, so it is not walled off by it.
    pins = (
        pad("1", 0, 0, "GNDD", w=0.4, h=0.4),
        *(
            pad(str(k + 2), x, y, f"S{k}", w=0.4, h=0.4)
            for k, (x, y) in enumerate(((0.7, 0), (-0.7, 0), (0, 0.7), (0, -0.7)))
        ),
    )
    traced = _traced(_r("R1", 40, 20, "GNDA"), part("U9", 60, 30, *pins), *_digital())
    assert (traced.left_out, traced.split) == ((), False)


def test_a_lone_ground_pin_inside_the_outline_is_walled_off_and_a_part_is_left_out() -> None:
    # The same enclosed pin, now between two GNDA parts close enough to share one piece: the outline
    # would pour GNDA around it, so one of them is left out and the pin stays outside.
    pins = (
        pad("1", 0, 0, "GNDD", w=0.4, h=0.4),
        *(
            pad(str(k + 2), x, y, f"S{k}", w=0.4, h=0.4)
            for k, (x, y) in enumerate(((0.7, 0), (-0.7, 0), (0, 0.7), (0, -0.7)))
        ),
    )
    traced = _traced(_r("R1", 60, 27, "GNDA"), _r("R2", 60, 32.5, "GNDA"), part("U9", 60, 30, *pins), *_digital())
    assert traced.left_out == ("R1",)
    assert not _inside(traced.pieces, Point(60, 30))


def test_a_long_ground_pin_between_close_pins_still_counts_as_a_pad_the_wall_cuts_off() -> None:
    # Its middle lies within PASS of its neighbours, but it reaches out past them, where the pour takes
    # it: so the header-filled channel between it and D2 still walls it off and has to be opened.
    pins = (
        pad("1", 0, 0, "GNDD", w=0.25, h=2.0),
        pad("2", -0.5, 0, "S1", w=0.25, h=0.8),
        pad("3", 0.5, 0, "S2", w=0.25, h=0.8),
    )
    clusters = [_r(f"R{k + 1}", 40, y, "GNDA") for k, y in enumerate((1, 6, 11, 16, 26, 31, 34, 39))]
    header = part("JP1", 40, 21, *(pad(str(k + 3), 0, 2.54 * k, f"SIG{k}", w=1.7, h=1.7) for k in range(-2, 3)))
    traced = _traced(*clusters, header, part("U8", 10, 20, *pins), _r("D2", 70, 20, "GNDD"))
    assert traced.left_out == ("R1",)
    assert traced.split is False


# --- joining the pieces with corridors ---

ALL = Joining()


def test_two_pieces_are_joined_by_a_corridor_along_the_straight_way() -> None:
    traced = _traced(_r("R1", 15, 20, "GNDA"), _r("R2", 60, 20, "GNDA"), join=ALL)
    (piece,) = traced.pieces
    assert (traced.joined, traced.apart) == (1, ())
    # halfway, the strip is one band CORRIDOR wide (to a grid step either side), within the parts' rows
    across = [y / 20 for y in range(0, 800) if piece.contains(Point(37.5, y / 20))]
    assert across, "no strip halfway"
    assert across[-1] - across[0] == pytest.approx(len(across) / 20 - 0.05, abs=1e-9)
    assert across[-1] - across[0] == pytest.approx(CORRIDOR, abs=0.5)
    assert across[0] >= 16
    assert across[-1] <= 24


def test_without_joining_the_pieces_stay_apart_and_nothing_is_reported() -> None:
    traced = _traced(_r("R1", 15, 20, "GNDA"), _r("R2", 60, 20, "GNDA"))
    assert len(traced.pieces) == 2
    assert (traced.joined, traced.apart) == (0, ())


def test_the_corridor_goes_round_another_nets_pad() -> None:
    blocker = part("R7", 37.5, 20, pad("1", 0, 0, "SIG", w=1.6, h=6))
    traced = _traced(_r("R1", 15, 20, "GNDA"), _r("R2", 60, 20, "GNDA"), blocker, join=ALL)
    (piece,) = traced.pieces
    for y in (17, 20, 23):
        assert not piece.contains(Point(37.5, y))


def test_a_corridor_that_would_cut_the_other_ground_in_two_is_not_made() -> None:
    # top edge to bottom edge at x 40: the corridor would wall D1 off from D2 (R1 and R0 make the larger piece)
    top = (_r("R0", 35, 2, "GNDA"), _r("R1", 40, 2, "GNDA"))
    traced = _traced(*top, _r("R2", 40, 38, "GNDA"), *_digital(), join=ALL)
    assert (traced.joined, traced.apart) == (0, ("R2",))
    # the piece left apart is not poured (rule 6: no pour piece joined only by a track); R2 is reached by a track
    (piece,) = traced.pieces
    assert piece.contains(Point(41, 2))
    assert not piece.contains(Point(41, 38))


def test_a_corridor_longer_than_the_limit_is_not_made() -> None:
    traced = _traced(_r("R1", 15, 20, "GNDA"), _r("R2", 60, 20, "GNDA"), join=Joining(most=10))
    assert (len(traced.pieces), traced.joined, traced.apart) == (1, 0, ("R2",))
    assert not _inside(traced.pieces, Point(61, 20))


def test_the_piece_with_the_edge_connector_is_the_one_the_others_join() -> None:
    connector = part("J1", 60, 20, pad("1", -1, 0, "SIG"), pad("2", 1, 0, "GNDA"), fp_id="TerminalBlock:TB_1x02")
    traced = _traced(_r("R1", 15, 20, "GNDA"), connector, join=Joining(most=10))
    assert traced.apart == ("R1",)


def test_pieces_join_one_after_another_nearest_first() -> None:
    # R2 sits between R1 and R3: two corridors, neither longer than the gap to the nearest piece
    parts = (_r("R1", 10, 20, "GNDA"), _r("R2", 40, 20, "GNDA"), _r("R3", 70, 20, "GNDA"))
    traced = _traced(*parts, join=Joining(most=30))
    assert (len(traced.pieces), traced.joined, traced.apart) == (1, 2, ())


def test_a_far_net_tie_is_joined_without_taking_in_its_other_grounds_pad() -> None:
    traced = _traced(_r("R1", 15, 20, "GNDA"), _tie(60, 20, flip=True), join=ALL)
    (piece,) = traced.pieces
    assert piece.contains(Point(60.5, 20))
    assert not piece.contains(Point(59.5, 20))


def test_a_corridor_joins_a_piece_the_wall_check_left_a_part_out_of() -> None:
    # the wall across the board still loses its edge part; a far part on the ground is joined to the rest
    traced = _traced(*_wall(40), _r("R20", 60, 20, "GNDA"), *_digital(), join=ALL)
    assert traced.left_out == ("R1",)
    assert (len(traced.pieces), traced.joined) == (1, 1)


@pytest.mark.parametrize(("most", "width"), [(0.0, 2.0), (-1.0, 2.0), (10.0, 0.0)])
def test_joining_refuses_a_limit_or_width_that_is_not_positive(most: float, width: float) -> None:
    with pytest.raises(ValueError, match="positive"):
        Joining(most=most, width=width)


def test_a_strip_longer_than_the_limit_is_not_made_though_the_search_reached_it() -> None:
    # 13 mm between the pieces: within the search's reach past the 10 mm limit, but longer than the limit
    traced = _traced(_r("R1", 15, 20, "GNDA"), _r("R2", 34, 20, "GNDA"), join=Joining(most=10))
    assert (traced.joined, traced.apart) == (0, ("R2",))
    joined = _traced(_r("R1", 15, 20, "GNDA"), _r("R2", 34, 20, "GNDA"), join=Joining(most=14))
    assert (joined.joined, joined.apart) == (1, ())


def test_a_strip_between_pieces_off_line_takes_one_turn_not_a_staircase() -> None:
    (piece,) = _outline_joined(_r("R1", 10, 8, "GNDA"), _r("R2", 60, 32, "GNDA"))
    # two rectangles and one L-shaped strip: a staircase on the 0.25 mm grid would add a corner per step
    assert len(piece.points) <= 20


def _outline_joined(*items: str) -> tuple[Polygon, ...]:
    return _traced(*items, join=ALL).pieces


def test_the_limit_is_the_strips_length_to_a_grid_step() -> None:
    # 12.5 mm of free cells between the pieces
    parts = (_r("R1", 15, 20, "GNDA"), _r("R2", 34, 20, "GNDA"))
    assert _traced(*parts, join=Joining(most=12.25)).apart == ("R2",)
    assert _traced(*parts, join=Joining(most=13.0)).joined == 1


def test_a_refused_strip_does_not_stop_the_next_nearest_piece_from_joining() -> None:
    # R2 (32 mm below) is nearest, but its strip would wall D1 off from D2; R3 (33 mm right) still joins
    parts = (_r("R0", 35, 2, "GNDA"), _r("R1", 40, 2, "GNDA"), _r("R2", 40, 38, "GNDA"), _r("R3", 79, 2, "GNDA"))
    traced = _traced(*parts, *_digital(), join=ALL)
    assert (traced.joined, traced.apart) == (1, ("R2",))
