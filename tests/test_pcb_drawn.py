"""Tracks drawn by hand (by an LLM or a person): straight pieces joined by tangent arcs, a via where the layer changes.

Every bend is an arc, never a 45 or 90 degree corner. The arc's radius is the route's (3 x the width by default),
shrunk where the legs are too short to hold it, never below half the width: a corner tighter than that is refused,
not drawn angular.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

import pytest
from role_fixtures import board

from kicad_skill.domain.pcb.drawn import DrawError, DrawnRoute, Leg, Piece, leg_pieces, route_items
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.zones import insert_items

if TYPE_CHECKING:
    from collections.abc import Sequence

XY = tuple[float, float]
H = 0.75 / math.sqrt(2)


def _flat(pieces: Sequence[Piece]) -> list[tuple[XY, XY | None, XY]]:
    return [(p.start, p.mid, p.end) for p in pieces]


def test_a_straight_leg_is_one_segment() -> None:
    assert _flat(leg_pieces(((0, 0), (10, 0)), width=0.25)) == [((0.0, 0.0), None, (10.0, 0.0))]


def test_a_corner_becomes_a_tangent_arc_of_three_widths() -> None:
    pieces = leg_pieces(((0, 0), (10, 0), (10, 10)), width=0.25)
    assert _flat(pieces) == [
        ((0.0, 0.0), None, (9.25, 0.0)),
        ((9.25, 0.0), (round(9.25 + H, 4), round(0.75 - H, 4)), (10.0, 0.75)),
        ((10.0, 0.75), None, (10.0, 10.0)),
    ]


def test_short_legs_shrink_the_arc_to_what_they_hold_and_keep_a_straight_start() -> None:
    pieces = leg_pieces(((0, 0), (1, 0), (1, 1)), width=0.25)
    assert [(p.start, p.end) for p in pieces] == [
        ((0.0, 0.0), (0.5, 0.0)),
        ((0.5, 0.0), (1.0, 0.5)),
        ((1.0, 0.5), (1.0, 1.0)),
    ]


def test_a_corner_too_tight_for_half_a_width_is_refused_not_drawn_angular() -> None:
    with pytest.raises(DrawError, match=r"\(1, 0\) is too tight"):
        leg_pieces(((0, 0), (1, 0), (1, 1)), width=2.0)


def test_a_point_on_a_straight_line_adds_no_arc() -> None:
    assert _flat(leg_pieces(((0, 0), (5, 0), (10, 0)), width=0.25)) == [((0.0, 0.0), None, (10.0, 0.0))]


def test_a_leg_that_turns_back_on_itself_is_refused() -> None:
    with pytest.raises(DrawError, match="turns back"):
        leg_pieces(((0, 0), (5, 0), (1, 0)), width=0.25)


def test_a_layer_change_puts_a_via_where_the_legs_meet_and_kicad_reads_it_all_back() -> None:
    route = DrawnRoute(
        net="S",
        width=0.3,
        legs=(Leg("F.Cu", ((0, 0), (10, 0), (10, 5))), Leg("B.Cu", ((10, 5), (20, 5)))),
    )
    geo = read_board(insert_items(board(), route_items(route)))
    assert [(v.position.x, v.position.y, v.net) for v in geo.vias] == [(10.0, 5.0, "S")]
    assert [(t.layer, t.mid is not None, t.net, t.width) for t in geo.tracks] == [
        ("F.Cu", False, "S", 0.3),
        ("F.Cu", True, "S", 0.3),
        ("F.Cu", False, "S", 0.3),
        ("B.Cu", False, "S", 0.3),
    ]


@pytest.mark.parametrize(
    ("legs", "problem"),
    [
        ((Leg("F.Cu", ((0, 0), (5, 0))), Leg("B.Cu", ((6, 0), (9, 0)))), "do not meet"),
        ((Leg("F.Cu", ((0, 0), (5, 0))), Leg("F.Cu", ((5, 0), (9, 5)))), "same layer"),
        ((Leg("F.Cu", ((0, 0),)),), "two points"),
    ],
)
def test_legs_that_do_not_chain_are_refused(legs: tuple[Leg, ...], problem: str) -> None:
    with pytest.raises(DrawError, match=problem):
        route_items(DrawnRoute(net="S", width=0.25, legs=legs))


def test_a_right_turn_bends_the_other_way() -> None:
    pieces = leg_pieces(((0, 0), (10, 0), (10, -10)), width=0.25)
    assert _flat(pieces)[1] == ((9.25, 0.0), (round(9.25 + H, 4), round(-0.75 + H, 4)), (10.0, -0.75))
