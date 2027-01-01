"""What the help and the MCP tools say of a roles file and of the ground vias that stay is what the code does."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest
from click.testing import CliRunner

from kicad_skill.adapters.cli.root import cli
from kicad_skill.adapters.mcp_server.server import build_server
from kicad_skill.composition import build_testing
from kicad_skill.domain.pcb.roles import RolesFileError, given_roles_from_toml

pytestmark = pytest.mark.os_agnostic

PAGE = Path(__file__).resolve().parent.parent / "skills/kicad-skill/references/pcb-placement.md"
#: "a roles.toml naming the grounds, ...": up to the end of that clause.
_NAMES_A_GROUND = re.compile(r"roles\.toml[`\s]*(?:naming|names)[^.;:]*\bgrounds?\b")


def _tools() -> dict[str, str]:
    """Everything each tool says of itself and of what it takes, its lines joined."""
    listed = asyncio.run(build_server().list_tools())
    said = {tool.name: f"{tool.description} {json.dumps(tool.input_schema)}" for tool in listed}
    return {name: " ".join(text.replace("\\n", " ").split()) for name, text in said.items()}


def test_no_tool_says_a_roles_file_names_grounds_since_one_that_does_is_refused() -> None:
    with pytest.raises(RolesFileError, match="grounds"):
        given_roles_from_toml('grounds = ["GND"]')
    tools = _tools()
    assert sum("roles.toml" in text for text in tools.values()) >= 6, "the premise: the texts are read"
    assert [name for name, text in tools.items() if _NAMES_A_GROUND.search(text)] == []


def test_the_texts_of_ground_vias_say_which_via_stays_in_a_hole() -> None:
    """The code: ``test_pcb_ground_vias.test_what_is_held_stays_in_a_hole_too``."""
    helped = CliRunner().invoke(cli, ["board", "ground-vias", "--help"], obj=build_testing, terminal_width=200)
    for text in (helped.output, _tools()["board_ground_vias"], PAGE.read_text(encoding="utf-8")):
        flat = re.sub(r"[\s|]+", " ", text)
        assert "none stays in a hole" not in flat
        assert "but none in a hole" not in flat
        assert "Only one kept for its pad gives way" in flat
        assert "counted in" in flat
