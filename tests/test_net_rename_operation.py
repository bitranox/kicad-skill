"""The net rename operation: the guard decides, the renamed board is written whole, the outcome counts the names."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from test_net_rename import BOARD

from kicad_skill.adapters.operations.net_rename import rename_board_net
from kicad_skill.adapters.operations.results import Answer, RefusedData
from kicad_skill.adapters.operations.routing_results import NetRenameData
from kicad_skill.domain.net_rename import NetRenameError
from kicad_skill.domain.write_guard import Verdict

if TYPE_CHECKING:
    from pathlib import Path


def _board(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    board = folder / "b.kicad_pcb"
    board.write_text(BOARD, encoding="utf-8")
    return board


def test_a_rename_is_written_through_the_guard_and_counted(tmp_path: Path) -> None:
    board = _board(tmp_path / "p")
    outcome = rename_board_net(board, old="RESET", new="~{RESET}")
    data = outcome.data
    assert outcome.answer is Answer.YES
    assert isinstance(data, NetRenameData)
    assert (data.old, data.new, data.count) == ("RESET", "~{RESET}", 3)
    assert data.write.verdict is Verdict.ALLOW_WITH_BACKUP
    assert board.read_text(encoding="utf-8") == BOARD.replace('(net "RESET")', '(net "~{RESET}")')
    assert (board.parent / "b.kicad_pcb.bak").read_text(encoding="utf-8") == BOARD


def test_a_board_open_in_kicad_is_refused_and_left_alone(tmp_path: Path) -> None:
    board = _board(tmp_path / "p")
    (board.parent / "~b.kicad_pcb.lck").write_text("{}", encoding="utf-8")
    outcome = rename_board_net(board, old="RESET", new="NRST", force=True)
    assert outcome.answer is Answer.NO
    assert isinstance(outcome.data, RefusedData)
    assert outcome.data.write.verdict is Verdict.REFUSE_LOCKED
    assert board.read_text(encoding="utf-8") == BOARD


def test_a_rename_that_would_join_two_nets_raises_and_writes_nothing(tmp_path: Path) -> None:
    board = _board(tmp_path / "p")
    with pytest.raises(NetRenameError, match="already carries a net GND"):
        rename_board_net(board, old="RESET", new="GND")
    assert sorted(p.name for p in board.parent.iterdir()) == ["b.kicad_pcb"]
