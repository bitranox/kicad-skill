"""``kicad-skill board rename-net``: the shared operation, JSON envelope, exit 0 written / 1 refused / 2 error."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from click.testing import CliRunner
from test_net_rename import BOARD

from kicad_skill.adapters.cli.root import cli
from kicad_skill.composition import build_testing

if TYPE_CHECKING:
    from pathlib import Path


def _invoke(args: list[str]) -> tuple[int, Any]:
    result = CliRunner().invoke(cli, args, obj=build_testing)
    text = result.stdout
    return result.exit_code, json.loads(text) if text.lstrip().startswith("{") else text


def _board(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    board = folder / "b.kicad_pcb"
    board.write_text(BOARD, encoding="utf-8")
    return board


def test_the_board_group_offers_rename_net() -> None:
    code, text = _invoke(["board", "--help"])
    assert code == 0
    assert "rename-net" in text


def test_rename_net_writes_the_board_and_counts_the_names(tmp_path: Path) -> None:
    board = _board(tmp_path / "p")
    code, envelope = _invoke(["board", "rename-net", str(board), "RESET", "~{RESET}", "--json"])
    assert code == 0
    assert (envelope["command"], envelope["answer"]) == ("board rename-net", "yes")
    assert (envelope["data"]["old"], envelope["data"]["new"], envelope["data"]["count"]) == ("RESET", "~{RESET}", 3)
    assert '(net "~{RESET}")' in board.read_text(encoding="utf-8")


def test_rename_net_on_a_board_open_in_kicad_is_refused_with_exit_1(tmp_path: Path) -> None:
    board = _board(tmp_path / "p")
    (board.parent / "~b.kicad_pcb.lck").write_text("{}", encoding="utf-8")
    code, envelope = _invoke(["board", "rename-net", str(board), "RESET", "NRST", "--force", "--json"])
    assert code == 1
    assert envelope["data"]["write"]["verdict"] == "refuse_locked"
    assert board.read_text(encoding="utf-8") == BOARD


def test_rename_net_onto_a_name_in_use_is_an_error_with_exit_2(tmp_path: Path) -> None:
    board = _board(tmp_path / "p")
    code, error = _invoke(["board", "rename-net", str(board), "RESET", "GND", "--json-bare"])
    assert code == 2
    assert error["type"] == "NetRenameError"
    assert board.read_text(encoding="utf-8") == BOARD
