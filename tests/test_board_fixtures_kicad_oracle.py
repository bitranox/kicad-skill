"""The test boards are in the form KiCad 10 itself writes, judged by KiCad 10 resaving them.

A board item KiCad 10 drops on a resave is one it no longer writes; a test tool reading the fixture
(KiCadRoutingTools reads pad nets through a KiCad 9 net table if one is there) would then see a
board KiCad never produces.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from board_fixtures import Placed, needs_cli_and_footprints, pad_nets, resaved, ring_board, write_board

from kicad_skill.domain.sexpr import spans

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = needs_cli_and_footprints


def _top_level_kinds(board: Path) -> list[str]:
    return [item.head for item in spans(board.read_text(encoding="utf-8")).items if item.head]


def test_kicad_10_keeps_every_top_level_item_the_small_board_writes(tmp_path: Path) -> None:
    board = write_board(tmp_path / "p.kicad_pcb", [Placed("R1", 10, 10)], inner_layers=2)
    dropped = set(_top_level_kinds(board)) - set(_top_level_kinds(resaved(board)))
    assert dropped == set()


def test_kicad_10_keeps_the_ring_boards_items_and_pad_nets(tmp_path: Path) -> None:
    board = ring_board(tmp_path / "ring.kicad_pcb")
    copy = resaved(board)
    assert set(_top_level_kinds(board)) - set(_top_level_kinds(copy)) == set()
    assert sorted(pad_nets(board)) == sorted(pad_nets(copy)) == sorted(["A", "A", "B", "B", "C", "C", "D", "D"])
