"""The cooling copper of a heat part that moves goes with it although no roles name the part.

The names of its zones tell the part: without roles they would stay behind, on copper of a net that lies there no more.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from board_fixtures import needs_cli_and_footprints
from heat_part_moves import COMMANDS, SHIFT, heat_bench, heat_board, layout, move_q1
from moves_bench import is_cut_out

from kicad_skill.adapters.operations.board_judge import judge_board_moves
from kicad_skill.adapters.operations.board_moves import MovesRequest, apply_board_moves, moved_in_one_call
from kicad_skill.adapters.operations.routing_inputs import Keep
from kicad_skill.domain.pcb.cooling import laid_places
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.moves import BlockMove, PartMove
from kicad_skill.domain.pcb.roles import derive_roles
from kicad_skill.domain.pcb.thermal_vias import standing_vias
from kicad_skill.domain.routing.order import OrderRequest

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [
    *needs_cli_and_footprints,
    pytest.mark.os_posix,  # the stand-in router build links this interpreter, which needs a POSIX symlink
]

_CARRIED = BlockMove(parts=("Q1", "R2"), shift=(6, 0))


def _follows(text: str, x: float) -> None:
    """All the cooling copper of Q1 lies where the part stands now, at ``x``, and none at the old place."""
    cooling = layout(text)
    board = read_board(text)
    part = board.footprint("Q1")
    assert part is not None and part.position.x == x
    assert laid_places(text)["Q1"][1] == cooling.box
    assert standing_vias(cooling, board.vias) == len(cooling.vias) > 0
    left = {at for at in layout(heat_board()).vias if at not in cooling.vias}
    assert not left & {via.position for via in board.vias}
    assert text.count('"kicad_skill:cooling Q1"') == 2
    assert text.count('"kicad_skill:cooling-keepout Q1"') == 1


@pytest.mark.parametrize("command", ["apply-moves", "board move"])
def test_it_follows_a_part_that_leaves_its_block(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str) -> None:
    bench = heat_bench(tmp_path, monkeypatch)
    move_q1(bench, command, named=False)
    _follows(bench.written, 20 + SHIFT[0])


@pytest.mark.parametrize("command", ["apply-moves", "judge-moves"])
@pytest.mark.parametrize("move", [_CARRIED, PartMove("Q1", shift=SHIFT)], ids=["whole block", "part"])
def test_it_follows_without_any_roles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str, move: BlockMove | PartMove
) -> None:
    bench = heat_bench(tmp_path, monkeypatch)
    x = 16 + move.shift[0]  # from where the signal pads of Q1 stand then, so that no track lies in its cooling box
    monkeypatch.setenv("FAKE_KRT_TRACKS", json.dumps({"IN": [(11, 20, x, 20)], "OUT": [(x, 23, 11, 35)]}))
    request = MovesRequest(moves=(move,), order=OrderRequest(), keep=Keep.ALWAYS)
    judge = apply_board_moves if command == "apply-moves" else judge_board_moves
    outcome = judge(bench.pcb, request, settings=bench.settings)
    assert not [entry for entry in outcome.skipped if entry.what == "cooling Q1" and "thermal vias" in entry.reason]
    if command == "apply-moves":
        _follows(bench.written, 20 + move.shift[0])


@pytest.mark.parametrize("named", [True, False], ids=["named", "unnamed"])
@pytest.mark.parametrize("command", COMMANDS)
def test_every_command_judges_the_move_the_same_with_and_without_the_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str, *, named: bool
) -> None:
    """What the cut-out of the block is kept clear of is where the part stands now, named or not."""
    bench = heat_bench(tmp_path, monkeypatch)
    move_q1(bench, command, named=named)
    cut = next(bench.given(at) for at in range(len(bench.runs())) if is_cut_out(bench.given(at)))
    assert "Q1" in laid_places(cut)
    assert laid_places(cut)["Q1"][1].x0 == layout(heat_board()).box.x0 + SHIFT[0]


@pytest.mark.parametrize("move", [_CARRIED, PartMove("Q1", shift=SHIFT)], ids=["whole block", "part"])
def test_the_moved_board_names_the_part_as_cooled(move: BlockMove | PartMove) -> None:
    text = heat_board()
    moved = moved_in_one_call(text, [move], derive_roles(read_board(text)), project=None)
    assert moved.cooled == ("Q1",)
    assert "Q1" not in laid_places(moved.text)
