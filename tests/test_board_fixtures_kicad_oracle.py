"""The test boards are in the form KiCad 10 itself writes, judged by KiCad 10 resaving them.

A board item KiCad 10 drops on a resave is one it no longer writes; a test tool reading the fixture
(KiCadRoutingTools reads pad nets through a KiCad 9 net table if one is there) would then see a
board KiCad never produces.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from board_fixtures import Placed, needs_cli_and_footprints, ring_board, write_board
from kicad_fixtures import kicad_cli

from kicad_skill.domain.sexpr import spans

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = needs_cli_and_footprints


def _top_level_kinds(board: Path) -> list[str]:
    return [item.head for item in spans(board.read_text(encoding="utf-8")).items if item.head]


def _pad_nets(board: Path) -> list[str]:
    return [
        net.items[1].text
        for footprint in spans(board.read_text(encoding="utf-8")).items
        if footprint.head == "footprint"
        for pad in footprint.items
        if pad.head == "pad"
        for net in pad.items
        if net.head == "net"
    ]


def _resaved(board: Path) -> Path:
    copy = board.with_name(f"resaved-{board.name}")
    copy.write_bytes(board.read_bytes())
    kicad_cli("pcb", "upgrade", "--force", str(copy))
    return copy


def test_kicad_10_keeps_every_top_level_item_the_small_board_writes(tmp_path: Path) -> None:
    board = write_board(tmp_path / "p.kicad_pcb", [Placed("R1", 10, 10)], inner_layers=2)
    dropped = set(_top_level_kinds(board)) - set(_top_level_kinds(_resaved(board)))
    assert dropped == set()


def test_kicad_10_keeps_the_ring_boards_items_and_pad_nets(tmp_path: Path) -> None:
    board = ring_board(tmp_path / "ring.kicad_pcb")
    resaved = _resaved(board)
    assert set(_top_level_kinds(board)) - set(_top_level_kinds(resaved)) == set()
    assert sorted(_pad_nets(board)) == sorted(_pad_nets(resaved)) == sorted(["A", "A", "B", "B", "C", "C", "D", "D"])
