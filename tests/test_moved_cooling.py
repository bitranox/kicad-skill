"""A heat part that moves leaves none of its cooling copper behind: zones, keep-out and thermal vias go before."""

from __future__ import annotations

from cooled_board_fixtures import Q1, R1, RULES, cooled_board, overlapping, via_where_the_next_ones_go
from role_fixtures import board

from kicad_skill.adapters.operations.ground_repair import with_cooling_areas
from kicad_skill.domain.pcb.block_moves import move_on_board, unmoved_board
from kicad_skill.domain.pcb.cooling import cooling_layout, keepout_items, via_items
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import PartMove
from kicad_skill.domain.pcb.net_clearances import NetClearances
from kicad_skill.domain.pcb.zones import insert_items


def test_the_cooling_copper_of_a_moved_heat_part_goes_and_the_part_is_named() -> None:
    moved = move_on_board(cooled_board(), [PartMove("Q1", shift=(0, 5))], RULES)
    assert moved.cooled == ("Q1",)
    assert "cooling" not in moved.text
    assert [(via.position.x, via.position.y) for via in read_board(moved.text).vias] == [(45, 5)]


def test_the_cooling_copper_stays_when_another_part_moves() -> None:
    text = cooled_board()
    moved = move_on_board(text, [PartMove("R1", shift=(0, 1))], RULES)
    assert (moved.cooled, len(read_board(moved.text).vias)) == ((), len(read_board(text).vias))


def test_a_heat_part_without_cooling_copper_gets_none_named() -> None:
    assert move_on_board(board(Q1, R1), [PartMove("Q1", shift=(0, 5))], RULES).cooled == ()


def test_no_thermal_via_is_laid_on_a_via_that_stands_where_the_part_went() -> None:
    moved = move_on_board(via_where_the_next_ones_go(), [PartMove("Q1", shift=(0, 9))], RULES)
    geometry = read_board(moved.text)
    every = cooling_layout(geometry, moved.cooled)
    assert overlapping(insert_items(moved.text, [*keepout_items(every), *via_items(every)]))
    laid = with_cooling_areas(moved.text, every, NetClearances())
    assert overlapping(laid) == []
    assert len(read_board(laid).vias) == len(geometry.vias) + len(every[0].vias) - 1


def test_the_unmoved_board_loses_the_thermal_vias_that_the_next_run_lays_again() -> None:
    text = cooled_board()
    moved = move_on_board(text, [PartMove("Q1", shift=(0, 5))], RULES)
    still = unmoved_board(text, moved, RULES.grounds)
    assert read_board(still.text).footprint("Q1").position == read_board(text).footprint("Q1").position
    assert still.cooled == ("Q1",)
    assert [(via.position.x, via.position.y) for via in read_board(still.text).vias] == [(45, 5)]
