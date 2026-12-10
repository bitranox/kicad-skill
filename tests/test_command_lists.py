"""The hand-written lists of kicad-skill's MCP tools and board and schematic commands name every one.

SKILL.md's list of command and tool names, the README's MCP quick start and the MCP server's instructions are
written by hand, so a new tool or ``board`` or ``schematic`` command is easily left out of them. Each test reads one
list against the server's tool tuples and the CLI's ``board`` and ``schematic`` groups, the places a tool or command
is registered.
"""

from __future__ import annotations

import re
from pathlib import Path

import click
import pytest

from kicad_skill.adapters.cli.root import cli
from kicad_skill.adapters.mcp_server import READ_TOOLS, WRITE_TOOLS
from kicad_skill.adapters.mcp_server.server import INSTRUCTIONS

ROOT = Path(__file__).resolve().parent.parent
TOOLS = (*READ_TOOLS, *WRITE_TOOLS)


def _between(path: Path, start: str, end: str) -> str:
    """The text of ``path`` from ``start`` up to the first ``end`` after it; both must be there."""
    text = path.read_text(encoding="utf-8")
    first = text.index(start)
    return text[first : text.index(end, first)]


def _commands(group: str) -> list[str]:
    """The subcommands of the CLI's ``group``."""
    context = click.Context(cli)
    found = cli.get_command(context, group)
    assert isinstance(found, click.Group)
    return found.list_commands(context)


@pytest.mark.os_agnostic
def test_the_skills_name_list_names_every_mcp_tool_and_every_board_and_schematic_command() -> None:
    names = _between(ROOT / "skills/kicad-skill/SKILL.md", "CLI command and MCP tool names:", "The MCP `route` tool")
    assert "review-placement" in _commands("board")
    assert "judge-changes" in _commands("schematic")
    assert [tool for tool in TOOLS if f"`{tool}`" not in names] == []
    assert [name for name in _commands("board") if f"`board {name}`" not in names] == []
    assert [name for name in _commands("schematic") if f"`schematic {name}`" not in names] == []


@pytest.mark.os_agnostic
def test_the_readme_quick_start_names_every_mcp_tool() -> None:
    quick_start = _between(ROOT / "README.md", "## MCP quick start", "## Python API")
    assert [tool for tool in TOOLS if f"`{tool}`" not in quick_start] == []


@pytest.mark.os_agnostic
def test_the_server_instructions_name_every_board_and_schematic_tool() -> None:
    named = [tool for tool in TOOLS if tool.startswith(("board_", "schematic_"))]
    assert {"board_review_placement", "schematic_apply_review"} <= set(named)
    assert [tool for tool in named if not re.search(rf"\b{tool}\b", INSTRUCTIONS)] == []
