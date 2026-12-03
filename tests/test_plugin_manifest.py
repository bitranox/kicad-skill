"""The repository is its own Claude Code marketplace with one plugin: this package's skill and MCP server."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from toml_files import read_toml

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = ROOT / ".claude-plugin"


def _json(name: str) -> dict[str, Any]:
    return json.loads((PLUGIN_DIR / name).read_text(encoding="utf-8"))


def _project() -> dict[str, Any]:
    return read_toml(ROOT / "pyproject.toml")["project"]


@pytest.mark.os_agnostic
def test_the_plugin_version_moves_with_the_package() -> None:
    """Claude Code fetches a plugin again only when its version changes."""
    assert _json("plugin.json")["version"] == _project()["version"]


@pytest.mark.os_agnostic
def test_the_plugin_is_named_after_the_package() -> None:
    assert _json("plugin.json")["name"] == _project()["name"]


@pytest.mark.os_agnostic
def test_the_marketplace_lists_this_repository_as_its_only_plugin() -> None:
    marketplace = _json("marketplace.json")
    assert [(p["name"], p["source"]) for p in marketplace["plugins"]] == [(_project()["name"], ".")]


@pytest.mark.os_agnostic
def test_the_plugin_ships_the_skill() -> None:
    assert (ROOT / "skills" / _project()["name"] / "SKILL.md").is_file()
