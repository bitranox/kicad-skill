"""The repo's .mcp.json starts this package's own ``mcp`` command."""

from __future__ import annotations

import json
from pathlib import Path

import click
from toml_files import read_toml

from kicad_skill.adapters.cli.root import cli

ROOT = Path(__file__).resolve().parents[1]


def test_mcp_json_runs_the_packages_mcp_command_through_uvx() -> None:
    server = json.loads((ROOT / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["kicad-skill"]
    project = read_toml(ROOT / "pyproject.toml")["project"]
    package, command = server["args"]
    assert server["command"] == "uvx"
    # uvx runs the console script named like the package, so both must be this project's name.
    assert package == project["name"]
    assert package in project["scripts"]
    assert command in cli.list_commands(click.Context(cli))
