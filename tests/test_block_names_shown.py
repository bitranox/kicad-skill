"""A block's name is the board file's text: every refusal that names one stands on one line, whatever the name holds.

The two-block board with both blocks routed, the left one named ``sup`` line break ``ply``.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

import pytest
from block_fixtures import BLOCKS, ident
from routed_block_fixtures import LINK, group, outlined_blocks_board

from kicad_skill.adapters.input_files import InputError
from kicad_skill.adapters.operations.block_guard import refuse_nested
from kicad_skill.adapters.operations.block_request import read_block_request
from kicad_skill.adapters.operations.held_nets import undo_plan
from kicad_skill.adapters.operations.place_guard import refuse_block_groups
from kicad_skill.adapters.operations.placement import move_board_footprint
from kicad_skill.adapters.operations.remove_blocks import remove_blocks
from kicad_skill.adapters.operations.routing_inputs import RouteBlocksInput
from kicad_skill.domain.pcb.block_copper import BlockCopperError, with_routed_block, without_blocks
from kicad_skill.domain.pcb.board_groups import (
    GroupFinding,
    GroupFindingKind,
    block_groups,
)
from kicad_skill.domain.pcb.copper_lock import delete_copper
from kicad_skill.domain.pcb.moves import BlockMove, PartMove, apply_moves
from kicad_skill.domain.placement import FootprintMove, PlacementError
from kicad_skill.domain.routing.rules import RouteAction, RouteRequest, RouteScope, ScopeKind

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

NAME = "sup\nply"
SHOWN = "sup\\nply"


def _board() -> str:
    text = outlined_blocks_board().replace('"block:left"', '"block:sup\\nply"')
    assert [block.block for block in block_groups(text, {}).blocks] == [NAME, "right"], "the board holds the line break"
    return text


def _place_auto(text: str, tmp_path: Path) -> None:
    refuse_block_groups(text)


def _board_move(text: str, tmp_path: Path) -> None:
    pcb = tmp_path / "b.kicad_pcb"
    here = f'(uuid "{ident("R2")}") (at'
    assert here in text, "the group names R2, which is then not on the board"
    pcb.write_text(text.replace(here, f'(uuid "{ident("another")}") (at'), encoding="utf-8")
    move_board_footprint(pcb, move=FootprintMove("R1", rotate=90))


def _route_undo(text: str, tmp_path: Path) -> None:
    undo_plan(text, RouteRequest(action=RouteAction.UNDO, scope=RouteScope(kind=ScopeKind.NETS, names=("A",))), ())


def _route_blocks_again(text: str, tmp_path: Path) -> None:
    roles = tmp_path / "roles.toml"
    names = {"left": NAME, "right": "right"}
    lines = [f"{ref} = {json.dumps(names[block])}" for ref, block in BLOCKS.items()]
    roles.write_text("[blocks]\n" + "\n".join(lines) + "\n", encoding="utf-8")
    read_block_request(delete_copper(text, [LINK]), RouteBlocksInput(roles=str(roles), blocks=(NAME,)))


@pytest.mark.parametrize("command", [_board_move, _place_auto, _route_undo, _route_blocks_again])
def test_a_refusal_that_names_a_block_with_a_line_break_is_one_line(
    tmp_path: Path, command: Callable[[str, Path], None]
) -> None:
    with pytest.raises(InputError) as refused:
        command(_board(), tmp_path)
    assert SHOWN in str(refused.value)
    assert str(refused.value).isprintable()


def _no_such_group() -> None:
    without_blocks(_board(), [NAME + "s"])


def _group_there_already() -> None:
    with_routed_block(_board(), block=NAME, references=["R1"], copper=[])


def _no_parts() -> None:
    with_routed_block(_board(), block=NAME, references=[], copper=[])


def _part_in_it() -> None:
    with_routed_block(_board(), block="other", references=["R1"], copper=[])


@pytest.mark.parametrize("asked", [_no_such_group, _group_there_already, _no_parts, _part_in_it])
def test_what_the_groups_of_a_board_cannot_take_is_said_on_one_line(asked: Callable[[], None]) -> None:
    with pytest.raises(BlockCopperError) as refused:
        asked()
    assert SHOWN in str(refused.value)
    assert str(refused.value).isprintable()


def test_a_broken_group_and_a_move_of_a_block_are_named_on_one_line() -> None:
    finding = GroupFinding(GroupFindingKind.GROUP_NAMES_NO_BLOCK, NAME, NAME, "g1")
    assert finding.message == f"group block:{SHOWN} (g1): {SHOWN} is not a block of the roles reading"
    with pytest.raises(PlacementError, match=re.escape(f"the move of block {SHOWN} turns and shifts nothing")):
        BlockMove(block=NAME)


def test_a_block_that_holds_a_group_and_the_group_it_holds_are_named_on_one_line() -> None:
    inner = '(group "in\\nner" (uuid "inner") (members "x"))'
    text = _board().replace(f'"{ident("a")}"', f'"{ident("a")}" "inner"').rstrip().removesuffix(")") + inner + ")"
    with pytest.raises(InputError) as refused:
        refuse_nested(text)
    assert f"group block:{SHOWN} (" in str(refused.value) and "holds group in\\nner (inner)" in str(refused.value)
    assert str(refused.value).isprintable()


def test_copper_two_blocks_hold_is_told_on_one_line_when_one_of_them_goes(tmp_path: Path) -> None:
    pcb = tmp_path / "b.kicad_pcb"
    twin = group("left", ident("a")).replace("block:left", "block:tw\\nin").strip()
    pcb.write_text(_board().rstrip().removesuffix(")") + twin + ")", encoding="utf-8")
    told = [entry for entry in remove_blocks(pcb, (NAME,), command="route-blocks").skipped if "of block" in entry.what]
    assert [(entry.what, "block tw\\nin held" in entry.reason) for entry in told] == [
        (f"1 track of block {SHOWN}", True)
    ]
    assert told[0].reason.isprintable()


def test_a_move_that_names_no_block_or_tears_one_is_refused_on_one_line() -> None:
    with pytest.raises(PlacementError) as unknown:
        apply_moves(_board(), [BlockMove(block="x\ny", shift=(1, 0))], caps={}, blocks={"R1": NAME})
    assert str(unknown.value) == f"the board has no block 'x\\ny'; its blocks are {SHOWN}"
    with pytest.raises(PlacementError) as torn:
        apply_moves(_board(), [PartMove("R1", shift=(1, 0))], caps={})
    assert SHOWN in str(torn.value) and str(torn.value).isprintable()
