"""A move by a number that is none (``nan``) or without end (``inf``) is refused by one check, whoever asks."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from click.testing import CliRunner
from mcp_helpers import ToolCall, mcp_session
from test_footprint_move import BOARD

from kicad_skill.adapters.cli import cli
from kicad_skill.composition import build_testing
from kicad_skill.domain.pcb.moves import BlockMove, PartMove
from kicad_skill.domain.placement import FootprintMove, PlacementError

if TYPE_CHECKING:
    from pathlib import Path

_NAN, _INF = float("nan"), float("inf")
_WHY = "are not all finite numbers"


@pytest.fixture
def board(tmp_path: Path) -> Path:
    made = tmp_path / "b.kicad_pcb"
    made.write_text(BOARD, encoding="utf-8")
    return made


@pytest.mark.parametrize("number", [_NAN, _INF, -_INF], ids=str)
def test_every_kind_of_move_refuses_it_in_each_place_a_number_stands(number: float) -> None:
    for place in ((number, 1.0), (1.0, number)):
        with pytest.raises(PlacementError, match=_WHY):
            FootprintMove("R1", to=place)
        with pytest.raises(PlacementError, match=_WHY):
            PartMove("R1", shift=place)
        with pytest.raises(PlacementError, match=_WHY):
            BlockMove(block="mcu", shift=place)
    for make in (FootprintMove, PartMove):
        with pytest.raises(PlacementError, match=_WHY):
            make("R1", rotate=number)
    with pytest.raises(PlacementError, match=_WHY):
        BlockMove(parts=("R1", "R2"), rotate=number)


@pytest.mark.parametrize(
    "args",
    [("--x", "nan", "--y", "9"), ("--x", "9", "--y", "1e400"), ("--rotate", "nan"), ("--rotate", "inf")],
    ids=" ".join,
)
def test_board_move_refuses_it_and_leaves_the_board(board: Path, args: tuple[str, ...]) -> None:
    result = CliRunner().invoke(cli, ["board", "move", str(board), "R1", *args], obj=build_testing)
    assert (result.exit_code, board.read_text(encoding="utf-8")) == (2, BOARD), result.output
    assert _WHY in " ".join(result.output.split())


def test_it_is_refused_before_the_board_is_looked_at(tmp_path: Path) -> None:
    args = ["board", "move", str(tmp_path / "missing.kicad_pcb"), "R1", "--rotate", "nan"]
    result = CliRunner().invoke(cli, args, obj=build_testing)
    assert result.exit_code == 2 and _WHY in " ".join(result.output.split()), result.output


def test_a_free_spot_nearest_to_it_is_not_looked_for(tmp_path: Path) -> None:
    args = ["board", "nearest-fit", str(tmp_path / "missing.kicad_pcb"), "R1", "--x", "nan", "--y", "9"]
    result = CliRunner().invoke(cli, args, obj=build_testing)
    assert result.exit_code == 2 and _WHY in " ".join(result.output.split()), result.output


@pytest.mark.parametrize("entry", ['"rotate": NaN', '"shift": [1e400, 0]', '"shift": [0, NaN]'])
def test_a_moves_file_with_one_is_refused_and_the_board_left(board: Path, entry: str) -> None:
    moves = board.with_name("moves.json")
    moves.write_text('[{"reference": "R1", ' + entry + "}]", encoding="utf-8")
    for command in ("apply-moves", "judge-moves"):
        result = CliRunner().invoke(cli, ["board", command, str(board), "--moves", str(moves)], obj=build_testing)
        assert (result.exit_code, board.read_text(encoding="utf-8")) == (2, BOARD), result.output


def test_the_tools_refuse_it(board: Path, tmp_path: Path) -> None:
    """The protocol's JSON has no such number; ``NaN`` as a text is what a client sends for one."""
    wrong: list[dict[str, Any]] = [{"x": "NaN", "y": 9}, {"x": 9, "y": "Infinity"}, {"rotate": "NaN"}]
    calls = [ToolCall("footprint_move", {"board": str(board), "move": {"reference": "R1", **one}}) for one in wrong]
    calls += [
        ToolCall("board_apply_moves", {"board": str(board), "moves": {"moves": [{"reference": "R1", **one}]}})
        for one in ({"shift": ["NaN", 0]}, {"rotate": "NaN"})
    ]
    _, replies = mcp_session(calls, errlog=tmp_path / "server.err")
    assert [reply.is_error for reply in replies] == [True] * len(calls), [json.dumps(r.envelope) for r in replies]
    assert all(_WHY in reply.text for reply in replies[: len(wrong)]), [reply.text for reply in replies]
    assert board.read_text(encoding="utf-8") == BOARD
