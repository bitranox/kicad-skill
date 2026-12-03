"""Where Claude Code starts this package's ``mcp`` command from.

Two registrations, one server name:

- the plugin (``.claude-plugin/plugin.json``) pins the released package, ``uvx
  kicad-skill==<version> mcp``, so an installed plugin runs exactly the release it came with;
- the repository's own ``.mcp.json`` runs the checkout (``uv run --project``), for working in this
  repository before a release. Claude Code loads a plugin's root ``.mcp.json`` first and lets a
  server of the same name declared in ``plugin.json`` replace it, so an installed plugin never
  runs the checkout entry; the shared name is what makes that hold.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import click
from toml_files import read_toml

from kicad_skill.adapters.cli.root import cli

ROOT = Path(__file__).resolve().parents[1]
SERVER = "kicad-skill"


def _project() -> dict[str, Any]:
    return read_toml(ROOT / "pyproject.toml")["project"]


def _commands() -> list[str]:
    return cli.list_commands(click.Context(cli))


def test_the_plugin_runs_the_released_package_at_this_version() -> None:
    server = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["mcpServers"][SERVER]
    project = _project()
    assert server["command"] == "uvx"
    spec, command = server["args"]
    assert spec == f"{project['name']}=={project['version']}"
    assert command in _commands()


def test_the_repository_runs_its_checkout_through_uv() -> None:
    server = json.loads((ROOT / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"][SERVER]
    project = _project()
    assert server["command"] == "uv"
    run, project_flag, where, script, command = server["args"]
    assert (run, project_flag) == ("run", "--project")
    # Claude Code sets CLAUDE_PROJECT_DIR in the server's environment, not its own, so the
    # expansion needs a default; the server starts in the project directory, which "." names.
    assert where == "${CLAUDE_PROJECT_DIR:-.}"
    # uv runs the console script named like the package.
    assert script == project["name"]
    assert script in project["scripts"]
    assert command in _commands()
