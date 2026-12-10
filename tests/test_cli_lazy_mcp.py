"""The lazy commands (``mcp``, ``route``, ``board``) load only when they run or show their own help.

Other commands never import the MCP SDK, and the root ``--help`` lists the lazy commands from the
registry's short help without importing any of them; the listing must read exactly as it would
with the real commands loaded.

The import check runs ``python -X importtime -m kicad_skill`` in a process of its own, because
this test process has usually imported the SDK already (tests/mcp_helpers.py). ``-X importtime``
reports every module the run imported on stderr, so the same instrument shows the SDK absent for
``erc --help`` and present for ``mcp --help``, the liveness control.
"""

from __future__ import annotations

import json
import sys

import click
import pytest
import rich_click
from click.testing import CliRunner
from kicad_fixtures import run_tool

from kicad_skill.adapters.cli.commands.mcp import cli_mcp
from kicad_skill.adapters.cli.lazy_group import LazyCommand, LazyGroup
from kicad_skill.adapters.cli.root import LAZY_COMMANDS, cli
from kicad_skill.composition import build_testing

SDK_MODULES = ("mcp", "kicad_skill.adapters.mcp_server")
LAZY_MODULES = frozenset({*SDK_MODULES, *(entry.target.split(":")[0] for entry in LAZY_COMMANDS.values())})

# Runs the CLI in a fresh interpreter with the arguments after ``-c``, then prints, as the last line
# of stdout, every module the run left in sys.modules: the help itself goes to a discarded buffer.
_MODULES_AFTER_RUN = """
import contextlib, io, json, runpy, sys
sys.argv = ["kicad_skill", *sys.argv[1:]]
with contextlib.redirect_stdout(io.StringIO()):
    try:
        runpy.run_module("kicad_skill", run_name="__main__")
    except SystemExit:
        pass
print(json.dumps(sorted(sys.modules)))
"""


def _imported_modules(command: str) -> set[str]:
    """Every module ``kicad-skill <command> --help`` imports, read from ``-X importtime``."""
    completed = run_tool([sys.executable, "-X", "importtime", "-m", "kicad_skill", command, "--help"])
    assert completed.returncode == 0, completed.stderr
    # Each line is "import time: <self us> | <cumulative us> | <indented module name>".
    lines = [line.split("|")[-1].strip() for line in completed.stderr.splitlines() if line.startswith("import time:")]
    return set(lines[1:])


def _modules_after(arguments: list[str]) -> set[str]:
    """Every module in ``sys.modules`` after ``kicad-skill <arguments>`` ran in a fresh interpreter."""
    completed = run_tool([sys.executable, "-c", _MODULES_AFTER_RUN, *arguments])
    assert completed.returncode == 0, completed.stderr
    return set(json.loads(completed.stdout.splitlines()[-1]))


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
def test_root_help_imports_no_lazy_command() -> None:
    assert _modules_after(["--help"]) & LAZY_MODULES == set()


@pytest.mark.os_agnostic
def test_a_lazy_command_s_own_help_does_import_it() -> None:
    """The liveness control for the check above: the same instrument sees a lazy module arrive."""
    assert "kicad_skill.adapters.cli.commands.routing" in _modules_after(["route", "--help"])


@pytest.mark.os_agnostic
def test_root_help_reads_as_if_every_lazy_command_were_loaded() -> None:
    """The registry's short help cannot drift from the real commands: the listing is the same text."""
    context = click.Context(cli)
    loaded = {name: cli.get_command(context, name) for name in cli.list_commands(context)}
    eager = rich_click.RichGroup(
        name=cli.name,
        help=cli.help,
        params=cli.params,
        commands={name: command for name, command in loaded.items() if command is not None},
        context_settings=cli.context_settings,
        invoke_without_command=True,
    )
    lazy_help = CliRunner().invoke(cli, ["--help"], obj=build_testing)
    eager_help = CliRunner().invoke(eager, ["--help"], obj=build_testing)
    assert lazy_help.exit_code == eager_help.exit_code == 0
    assert set(LAZY_COMMANDS) <= set(lazy_help.stdout.split())
    assert lazy_help.stdout == eager_help.stdout


@pytest.mark.os_agnostic
def test_after_rendering_help_the_group_still_hands_out_the_real_command() -> None:
    context = cli.context_class(cli, info_name="kicad-skill")
    cli.get_help(context)
    assert cli.get_command(context, "mcp") is cli_mcp


@pytest.mark.os_agnostic
def test_listing_a_lazy_command_does_not_import_it() -> None:
    group = LazyGroup(name="g", lazy_subcommands={"later": LazyCommand("kicad_skill_no_such_module:command", "Later.")})
    assert group.list_commands(click.Context(group)) == ["later"]


@pytest.mark.os_agnostic
def test_a_lazy_entry_that_is_not_a_command_is_refused() -> None:
    bad = LazyCommand("kicad_skill.adapters.cli.root:LAZY_COMMANDS", "Bad.")
    group = LazyGroup(name="g", lazy_subcommands={"bad": bad})
    with pytest.raises(TypeError, match="is not a click command"):
        group.get_command(click.Context(group), "bad")
