"""The footprint move operation: the guard decides, the edit is written whole, the outcome says where the part went."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from test_footprint_move import BOARD

from kicad_skill.adapters.operations.placement import move_board_footprint
from kicad_skill.adapters.operations.results import Answer, RefusedData
from kicad_skill.adapters.operations.routing_results import MoveData
from kicad_skill.domain.placement import FootprintMove, Pivot, PlacementError
from kicad_skill.domain.write_guard import Verdict

if TYPE_CHECKING:
    from pathlib import Path


def _board(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    board = folder / "b.kicad_pcb"
    board.write_text(BOARD, encoding="utf-8")
    return board


def test_a_turn_is_written_through_the_guard_and_reported(tmp_path: Path) -> None:
    board = _board(tmp_path / "p")
    outcome = move_board_footprint(board, move=FootprintMove("R1", rotate=90))
    data = outcome.data
    assert outcome.answer is Answer.YES
    assert isinstance(data, MoveData)
    assert (data.after.x, data.after.y, data.after.angle, data.pivot, data.about) == (
        11,
        21,
        90,
        [11.0, 20.0],
        "centre",
    )
    assert data.write.verdict is Verdict.ALLOW_WITH_BACKUP
    assert "(at 11 21 90)" in board.read_text(encoding="utf-8")
    assert (board.parent / "b.kicad_pcb.bak").read_text(encoding="utf-8") == BOARD


def test_a_board_open_in_kicad_is_refused_and_left_alone(tmp_path: Path) -> None:
    board = _board(tmp_path / "p")
    (board.parent / "~b.kicad_pcb.lck").write_text("{}", encoding="utf-8")
    outcome = move_board_footprint(board, move=FootprintMove("R1", to=(1, 2), about=Pivot.ORIGIN), force=True)
    assert outcome.answer is Answer.NO
    assert isinstance(outcome.data, RefusedData)
    assert outcome.data.write.verdict is Verdict.REFUSE_LOCKED
    assert board.read_text(encoding="utf-8") == BOARD


def test_a_part_that_cannot_be_moved_raises_and_writes_nothing(tmp_path: Path) -> None:
    board = _board(tmp_path / "p")
    with pytest.raises(PlacementError, match="no footprint R7"):
        move_board_footprint(board, move=FootprintMove("R7", rotate=90))
    assert sorted(p.name for p in board.parent.iterdir()) == ["b.kicad_pcb"]
