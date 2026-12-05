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


def _outline(*items: str, net: str = "GNDA") -> tuple[Polygon, ...]:
    return ground_outline(read_board(_board(*items)), net)


def test_parts_closer_than_twice_close_share_one_piece() -> None:
    pieces = _outline(_r("R1", 20, 20, "GNDA"), _r("R2", 20 + 3 + 2 * CLOSE - 0.5, 20, "GNDA"))
    assert len(pieces) == 1


def test_parts_far_apart_get_a_piece_each() -> None:
    pieces = _outline(_r("R1", 15, 20, "GNDA"), _r("R2", 60, 20, "GNDA"))
    assert len(pieces) == 2


def test_a_piece_covers_its_parts_grown_by_grow() -> None:
    board = read_board(_board(_r("R1", 40, 20, "GNDA")))
    (piece,) = ground_outline(board, "GNDA")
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
