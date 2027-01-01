"""Boards with a heat part whose cooling copper is laid: a small one with Q1 at (20, 20), and the THT fixture."""

from __future__ import annotations

from itertools import combinations
from math import hypot

from board_fixtures import FROZEN_BOARD_DIR
from role_fixtures import board, pad, part

from kicad_skill.domain.pcb.block_moves import MoveRules
from kicad_skill.domain.pcb.cooling import cooling_layout, cooling_zones, keepout_items, via_items
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.polygon import Point
from kicad_skill.domain.pcb.zones import insert_items

Q1 = part("Q1", 20, 20, pad("1", -4, 0, "IN"), pad("2", 2, 0, "GND", w=5, h=5))
R1 = part("R1", 40, 35, pad("1", -1, 0, "A"), pad("2", 1, 0, "B"))
#: A ground via far from the cooling box.
OUTSIDE = '\t(via (at 45 5) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "GND") (uuid "stitch"))'
RULES = MoveRules(caps={}, blocks={}, overhang=(), grounds=("GND",), via_gap=0.2, heat=("Q1",))


def cooled_board() -> str:
    """The board of the module text, with R1 and a stitch via."""
    text = board(Q1, R1, OUTSIDE)
    laid = cooling_layout(read_board(text), ["Q1"])
    assert laid[0].vias
    return insert_items(text, [*keepout_items(laid), *via_items(laid), *cooling_zones(laid)])


def tht_board() -> str:
    """The frozen THT board, routed. It holds no cooling copper."""
    return (FROZEN_BOARD_DIR / "pwm_attiny_tht.kicad_pcb").read_text(encoding="utf-8")


def cooled_tht_board() -> str:
    """:func:`tht_board` with the cooling zones of U1 laid as ``route all`` lays them.

    U1 gets no thermal via: its footprint brings them as pads.
    """
    text = tht_board()
    laid = cooling_layout(read_board(text), ["U1"])
    assert laid[0].vias == ()
    return insert_items(text, cooling_zones(laid))


def via_where_the_next_ones_go() -> str:
    """:func:`cooled_board` with a ground via 0.2 mm from where Q1, moved 9 mm down, gets a thermal via."""
    old = cooling_layout(read_board(board(Q1, R1)), ["Q1"])[0]
    spot = next(at for at in (Point(p.x, p.y + 9) for p in old.vias) if not old.box.contains(at))
    line = f'\t(via (at {spot.x + 0.2:g} {spot.y:g}) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "GND")'
    return insert_items(cooled_board(), [f'{line} (uuid "standing"))\n'])


def overlapping(text: str) -> list[tuple[Point, Point]]:
    """The pairs of vias whose copper overlaps."""
    vias = [(via.position, via.size) for via in read_board(text).vias]
    return [(a, b) for (a, wide), (b, _) in combinations(vias, 2) if hypot(a.x - b.x, a.y - b.y) < wide]
