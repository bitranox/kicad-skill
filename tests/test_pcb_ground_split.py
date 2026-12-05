"""A ground pour's outline traced from the parts on that ground: one piece per cluster, grown, inside the board."""

from __future__ import annotations

import pytest
from role_fixtures import pad, part

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.ground_split import CLOSE, GROW, ground_outline
from kicad_skill.domain.pcb.polygon import Point, Polygon

OUTLINE = '\t(gr_rect (start 0 0) (end 80 40) (layer "Edge.Cuts"))'


def _board(*items: str) -> str:
    return "(kicad_pcb (version 20260206)\n" + "\n".join((OUTLINE, *items)) + "\n)\n"


def _r(ref: str, x: float, y: float, ground: str) -> str:
    return part(ref, x, y, pad("1", -1, 0, f"{ref}_A"), pad("2", 1, 0, ground))


def _outline(*items: str, net: str = "GNDA", others: tuple[str, ...] = ("GNDD",)) -> tuple[Polygon, ...]:
    return ground_outline(read_board(_board(*items)), net, others=others)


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
    (piece,) = ground_outline(board, "GNDA", others=())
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
