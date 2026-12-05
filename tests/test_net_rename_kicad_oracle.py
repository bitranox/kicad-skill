"""A renamed net, judged by KiCad 10: it keeps every pad's new name on a resave, and DRC sees the same connections.

The ring board has no tracks, so DRC reports one missing connection per two-pad net (4). The
control renames one pad of net A only, by hand: DRC then sees two one-pad nets and reports 3,
so the same 4 after the real rename says the whole net moved, not just its name on some pads.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from board_fixtures import needs_cli_and_footprints, pad_nets, resaved, ring_board

from kicad_skill.adapters.operations import run_drc
from kicad_skill.adapters.operations.results import DrcData
from kicad_skill.domain.net_rename import rename_net

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = needs_cli_and_footprints


def _unconnected(board: Path) -> int:
    data = run_drc(board, schematic_parity=False).data
    assert isinstance(data, DrcData)
    return len(data.report.unconnected_items)


def test_kicad_keeps_the_new_name_on_every_pad_and_sees_the_same_connections(tmp_path: Path) -> None:
    board = ring_board(tmp_path / "ring.kicad_pcb")
    renamed = tmp_path / "renamed.kicad_pcb"
    renamed.write_text(rename_net(board.read_text(encoding="utf-8"), "A", "~{A}").text, encoding="utf-8")
    assert sorted(pad_nets(resaved(renamed))) == sorted(["~{A}", "~{A}", "B", "B", "C", "C", "D", "D"])
    assert _unconnected(board) == _unconnected(renamed) == 4


def test_control_a_net_renamed_on_one_pad_only_changes_what_drc_reports(tmp_path: Path) -> None:
    board = ring_board(tmp_path / "ring.kicad_pcb")
    text = board.read_text(encoding="utf-8")
    half = tmp_path / "half.kicad_pcb"
    half.write_text(text.replace('(net "A")', '(net "~{A}")', 1), encoding="utf-8")
    assert (_unconnected(board), _unconnected(half)) == (4, 3)
