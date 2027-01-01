"""The hand-written lists of kicad-skill's MCP tools and board and schematic commands name every one.

SKILL.md's list of command names, the skill's page of MCP tools, the README's MCP quick start and the MCP server's
instructions are written by hand, so a new tool, field or ``board`` or ``schematic`` command is easily left out of
them. Each test reads one list against the server's tools and the CLI's ``board`` and ``schematic`` groups, the places
a tool or command is registered.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

import click
import pytest

from kicad_skill.adapters.cli.root import cli
from kicad_skill.adapters.mcp_server import READ_TOOLS, WRITE_TOOLS
from kicad_skill.adapters.mcp_server.server import INSTRUCTIONS, build_server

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


def _fields(schema: dict[str, Any]) -> set[str]:
    """The arguments of a tool and the fields of the objects it takes, one level down."""
    kinds = schema.get("$defs", {})
    named = set(schema["properties"])
    for value in schema["properties"].values():
        for ref in re.findall(r"#/\$defs/(\w+)", str(value)):
            named |= set(kinds[ref].get("properties", {}))
    return named


def _entry(page: str, tool: str) -> str:
    """The list entry of ``page`` on ``tool`` below its table, or nothing."""
    found = re.search(rf"^- `{tool}`:.*?(?=^- |\Z)", page, re.MULTILINE | re.DOTALL)
    return found.group() if found else ""


@pytest.mark.os_agnostic
def test_the_skills_name_list_names_every_board_and_schematic_command() -> None:
    names = _between(ROOT / "skills/kicad-skill/SKILL.md", "CLI commands:", "The MCP tool of each")
    assert "review-placement" in _commands("board")
    assert "judge-changes" in _commands("schematic")
    assert [name for name in _commands("board") if f"`board {name}`" not in names] == []
    assert [name for name in _commands("schematic") if f"`schematic {name}`" not in names] == []


@pytest.mark.os_agnostic
def test_the_tool_page_names_every_tool_with_every_field_it_takes() -> None:
    page = (ROOT / "skills/kicad-skill/references/mcp-tools.md").read_text(encoding="utf-8")
    rows = {row.split("`")[1]: set(re.findall(r"\w+", row)) for row in page.splitlines() if row.startswith("| `")}
    fields = {tool.name: _fields(tool.input_schema) for tool in asyncio.run(build_server().list_tools())}
    assert set(rows) == set(fields) == set(TOOLS)
    assert "keep_away" in fields["board_steer_routes"]
    in_text = {name: rows[name] | set(re.findall(r"\w+", _entry(page, name))) for name in rows}
    assert {name: found for name in fields if (found := fields[name] - in_text[name])} == {}


@pytest.mark.os_agnostic
def test_the_readme_quick_start_names_every_mcp_tool() -> None:
    quick_start = _between(ROOT / "README.md", "## MCP quick start", "## Python API")
    assert [tool for tool in TOOLS if f"`{tool}`" not in quick_start] == []


@pytest.mark.os_agnostic
def test_the_server_instructions_name_every_board_and_schematic_tool() -> None:
    named = [tool for tool in TOOLS if tool.startswith(("board_", "schematic_"))]
    assert {"board_review_placement", "schematic_apply_review"} <= set(named)
    assert [tool for tool in named if not re.search(rf"\b{tool}\b", INSTRUCTIONS)] == []
