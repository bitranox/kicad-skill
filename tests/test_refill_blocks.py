"""``drc --refill-zones --save-board`` on a board with routed blocks: KiCad saves it, and may drop a group member."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from block_fixtures import ident, segment, two_blocks
from board_fixtures import needs_cli_and_footprints
from cli_helpers import cli
from ring_block_fixtures import HELD, held_ring, in_block, ring_track

from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.operations.results import Answer, DrcData
from kicad_skill.adapters.operations.writes import refill_zones
from kicad_skill.domain.pcb.board_groups import BoardGroup, render_group

if TYPE_CHECKING:
    from pathlib import Path


def test_a_block_group_that_names_nothing_is_refused_before_kicad_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KICAD_CLI", str(tmp_path / "no-kicad-cli"))  # another error if it were started
    board = tmp_path / "p.kicad_pcb"
    group = render_group(BoardGroup("block:left", ident("g"), (ident("R1"), ident("a1"), ident("gone"))))
    board.write_text(two_blocks(segment("A", "a1"), group), encoding="utf-8")
    before = board.read_bytes()
    with pytest.raises(InputError, match=r"broken block groups: .*names nothing.* --remove"):
        refill_zones(board)
    assert board.read_bytes() == before


class TestWithKicad:
    pytestmark = needs_cli_and_footprints

    def test_a_whole_block_is_saved_whole_and_what_was_not_checked_is_said(self, tmp_path: Path) -> None:
        board = held_ring(tmp_path / "p.kicad_pcb")
        members = in_block(board)
        outcome = refill_zones(board)
        assert isinstance(outcome.data, DrcData)
        assert outcome.data.refill is not None and outcome.data.not_written == ""
        assert in_block(board) == members
        assert "block groups" in [entry.what for entry in outcome.skipped]

    def test_a_board_kicad_would_save_without_a_blocks_track_is_not_written(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # KiCad gives an item whose id is no UUID a new one, and the group then lists it no longer
        board = held_ring(tmp_path / "p.kicad_pcb", ring_track("not-a-uuid", 47), members=(HELD, "not-a-uuid"))
        before = board.read_bytes()
        outcome = refill_zones(board)
        assert isinstance(outcome.data, DrcData)
        assert outcome.data.not_written.startswith("a routed block would not stay whole: block mcu: ")
        assert (outcome.answer, outcome.data.refill, board.read_bytes()) == (Answer.NO, None, before)
        code, out, _ = cli(capsys, "drc", str(board), "--refill-zones", "--save-board")
        assert code == 1
        assert "a routed block would not stay whole" in out
