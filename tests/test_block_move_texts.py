"""What the command line help and the MCP tools say of a move on a board with routed blocks: the two say the same."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from click.testing import CliRunner
from mcp_helpers import mcp_session

from kicad_skill.adapters.cli.root import cli
from kicad_skill.composition import build_testing

if TYPE_CHECKING:
    from collections.abc import Mapping

_CARRIED = (
    "A move that takes every part of a routed block (the KiCad group block:NAME) takes its tracks and vias along."
)
_AGAIN = "One that takes some of its parts has the whole block routed again"
_NEVER = "nor is one on which a block could not be routed again or would lose something"

_STANDING = (
    "with moved copper on a thermal via of a heat part that stays, or a moved pad on a locked ground via, or nearer to "
    "one than the clearance of the two nets"
)

_SAID: Mapping[tuple[str, str], tuple[str, ...]] = {
    ("move", "footprint_move"): (
        "the whole block is routed again, then the nets that leave it, and the board is written only when it came out "
        "better",
        "A part in no routed block goes there at once",
        "they have no effect, and skipped says so",
        "when its decoupling caps ought to go along",
    ),
    ("apply-moves", "board_apply_moves"): (_CARRIED, _AGAIN, _NEVER, _STANDING),
    ("judge-moves", ""): (_CARRIED, _AGAIN, _NEVER, _STANDING),
    ("apply-review", "board_apply_review"): (
        "A board on which a routed block would lose something or could not be routed again",
        "A list that leaves a block with a fault, or its copper on other copper",
        _STANDING,
    ),
}


@pytest.fixture(scope="module")
def tools(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    """Each MCP tool's text on one line."""
    listed, _ = mcp_session([], errlog=tmp_path_factory.mktemp("mcp") / "server.err")
    return {tool.name: " ".join((tool.description or "").split()) for tool in listed}


def _help(command: str) -> str:
    result = CliRunner().invoke(cli, ["board", command, "--help"], obj=build_testing, terminal_width=200)
    assert result.exit_code == 0
    return " ".join(result.stdout.replace("\u2502", " ").split())


@pytest.mark.parametrize(("command", "tool"), list(_SAID))
def test_the_help_and_the_tool_text_say_what_becomes_of_a_block(tools: dict[str, str], command: str, tool: str) -> None:
    for text in (_help(command), *([tools[tool]] if tool else [])):
        for sentence in _SAID[command, tool]:
            assert sentence in text


def test_apply_moves_says_what_a_move_has_to_beat(tools: dict[str, str]) -> None:
    for text in (_help("apply-moves"), tools["board_apply_moves"]):
        assert "The board without the moves is routed again the same way too" in text
        assert "a board with open nets" not in text
        assert "written only when they beat that board as well" in text
        assert "nearly always counts as better" not in text


def test_the_other_two_say_that_a_board_is_judged_the_same(tools: dict[str, str]) -> None:
    assert "routed again and compared with the unmoved COPY routed the same way too" in _help("judge-moves")
    for text in (_help("apply-review"), tools["board_apply_review"]):
        assert "is routed once, and is judged beside the unmoved board too" in text


def test_no_text_says_that_the_blocks_keep_their_parts_in_place(tools: dict[str, str]) -> None:
    for text in (_help("review-placement"), tools["board_review_placement"], _help("judge-moves")):
        assert "keep in place" not in text and "bind it as" not in text
