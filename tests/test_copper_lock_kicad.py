"""Locked copper through KiCad's own reader: KiCad keeps the lock kicad-skill writes and drops it after an unlock."""

from __future__ import annotations

from typing import TYPE_CHECKING

from board_fixtures import needs_cli_and_footprints, resaved, ring_board

from kicad_skill.domain.pcb.copper_lock import CopperKind, copper_items, delete_copper, lock_copper, unlock_copper
from kicad_skill.domain.pcb.zones import insert_items

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = needs_cli_and_footprints

#: A stub from R1's pad 1 (net D, at 10 10) and a via at its end: copper KiCad keeps on net D when it loads it.
_STUB_IDS = ("5e9e0000-0000-4000-8000-000000000001", "5e9e0000-0000-4000-8000-000000000002")
_STUB = (
    f'\t(segment (start 10 10) (end 10 5) (width 0.25) (layer "F.Cu") (net "D") (uuid "{_STUB_IDS[0]}"))\n',
    f'\t(via (at 10 5) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "D") (uuid "{_STUB_IDS[1]}"))\n',
)


def test_kicad_reads_the_lock_keeps_it_and_drops_it_after_an_unlock(tmp_path: Path) -> None:
    board = ring_board(tmp_path / "ring.kicad_pcb")
    board.write_text(lock_copper(insert_items(board.read_text(encoding="utf-8"), _STUB), _STUB_IDS), encoding="utf-8")
    saved = resaved(board).read_text(encoding="utf-8")
    assert [(i.kind, i.uuid, i.net, i.locked) for i in copper_items(saved)] == [
        (CopperKind.SEGMENT, _STUB_IDS[0], "D", True),
        (CopperKind.VIA, _STUB_IDS[1], "D", True),
    ]
    board.write_text(unlock_copper(saved, _STUB_IDS[:1]), encoding="utf-8")
    again = resaved(board).read_text(encoding="utf-8")
    assert {i.uuid: i.locked for i in copper_items(again)} == {_STUB_IDS[0]: False, _STUB_IDS[1]: True}
    board.write_text(delete_copper(again, _STUB_IDS), encoding="utf-8")
    assert copper_items(resaved(board).read_text(encoding="utf-8")) == ()


def test_kicad_saves_a_board_with_locks_kicad_skill_wrote_byte_for_byte(tmp_path: Path) -> None:
    board = ring_board(tmp_path / "ring.kicad_pcb")
    board.write_text(insert_items(board.read_text(encoding="utf-8"), _STUB), encoding="utf-8")
    board.write_text(lock_copper(resaved(board).read_text(encoding="utf-8"), _STUB_IDS), encoding="utf-8")
    written = board.read_text(encoding="utf-8")
    assert resaved(board).read_text(encoding="utf-8") == written
