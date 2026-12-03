"""The ``mcp`` command is loaded lazily: other commands never import the MCP SDK, help still shows it.

The import check runs ``python -X importtime -m kicad_skill`` in a process of its own, because
this test process has usually imported the SDK already (tests/mcp_helpers.py). ``-X importtime``
reports every module the run imported on stderr, so the same instrument shows the SDK absent for
``erc --help`` and present for ``mcp --help``, the liveness control.
"""

from __future__ import annotations

import sys

import click
import pytest
from click.testing import CliRunner
from kicad_fixtures import run_tool

from kicad_skill.adapters.cli.lazy_group import LazyGroup
from kicad_skill.adapters.cli.root import cli
from kicad_skill.composition import build_testing

SDK_MODULES = ("mcp", "kicad_skill.adapters.mcp_server")


def _imported_modules(command: str) -> set[str]:
    """Every module ``kicad-skill <command> --help`` imports, read from ``-X importtime``."""
    completed = run_tool([sys.executable, "-X", "importtime", "-m", "kicad_skill", command, "--help"])
    assert completed.returncode == 0, completed.stderr
    # Each line is "import time: <self us> | <cumulative us> | <indented module name>".
    lines = [line.split("|")[-1].strip() for line in completed.stderr.splitlines() if line.startswith("import time:")]
    return set(lines[1:])


def _sdk(modules: set[str]) -> set[str]:
    return {m for m in modules for root in SDK_MODULES if m == root or m.startswith(f"{root}.")}


@pytest.mark.os_agnostic
def test_another_command_never_imports_the_mcp_sdk() -> None:
    modules = _imported_modules("erc")
    assert "kicad_skill.adapters.cli.commands.kicad_checks" in modules
    assert _sdk(modules) == set()


@pytest.mark.os_agnostic
def test_the_mcp_command_does_import_it() -> None:
    assert {"mcp", "kicad_skill.adapters.mcp_server"} <= _sdk(_imported_modules("mcp"))


@pytest.mark.os_agnostic
def test_root_help_lists_mcp_and_mcp_help_describes_it() -> None:
    root = CliRunner().invoke(cli, ["--help"], obj=build_testing)
    own = CliRunner().invoke(cli, ["mcp", "--help"], obj=build_testing)
    assert root.exit_code == 0
    assert own.exit_code == 0
    assert "mcp" in root.stdout.split()
    assert "Serve the KiCad tools over MCP on stdin/stdout" in own.stdout


@pytest.mark.os_agnostic
def test_listing_a_lazy_command_does_not_import_it() -> None:
    group = LazyGroup(name="g", lazy_subcommands={"later": "kicad_skill_no_such_module:command"})
    assert group.list_commands(click.Context(group)) == ["later"]


@pytest.mark.os_agnostic
def test_a_lazy_entry_that_is_not_a_command_is_refused() -> None:
    group = LazyGroup(name="g", lazy_subcommands={"bad": "kicad_skill.adapters.cli.root:LAZY_COMMANDS"})
    with pytest.raises(TypeError, match="is not a click command"):
        group.get_command(click.Context(group), "bad")
