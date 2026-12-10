"""Root CLI command group and global option handling.

Defines the top-level Click command group that serves as the entry point for
all subcommands. Handles global flags like --traceback, --profile, and --set.

Contents:
    * :func:`cli` - Root command group with global options.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import rich_click as click

from kicad_skill import __init__conf__

from . import safe_console
from .config_load import load_config, start_logging
from .constants import CLICK_CONTEXT_SETTINGS
from .context import apply_traceback_preferences, store_cli_context
from .lazy_group import LazyCommand, LazyGroup
from .typed_click import option, version_option

if TYPE_CHECKING:
    from collections.abc import Callable

    from kicad_skill.composition import AppServices


#: Commands imported only when they run or show their own help: ``mcp`` imports the MCP SDK, which
#: every other command would otherwise pay for at start-up. The root help lists each by its short
#: help here, which must equal the command's own first help paragraph (tests/test_cli_lazy_mcp.py).
LAZY_COMMANDS: dict[str, LazyCommand] = {
    "mcp": LazyCommand(
        "kicad_skill.adapters.cli.commands.mcp:cli_mcp",
        "Serve the KiCad tools over MCP on stdin/stdout (register it as `uvx kicad-skill mcp`).",
    ),
    "route": LazyCommand(
        "kicad_skill.adapters.cli.commands.routing:cli_route",
        "Route a board with KiCadRoutingTools: all nets, named nets, or a component's nets; undo; re-route.",
    ),
    "board": LazyCommand(
        "kicad_skill.adapters.cli.commands.routing:cli_board",
        "Place, review and edit a board file: place its parts, move or turn them, judge moves, rename a net.",
    ),
}


@click.group(
    cls=LazyGroup,
    lazy_subcommands=LAZY_COMMANDS,
    help=__init__conf__.title,
    context_settings=CLICK_CONTEXT_SETTINGS,
    invoke_without_command=True,
)
@version_option(
    version=__init__conf__.version,
    prog_name=__init__conf__.shell_command,
    message=f"{__init__conf__.shell_command} version {__init__conf__.version}",
)
@option(
    "--traceback/--no-traceback",
    is_flag=True,
    default=False,
    help="Show full Python traceback on errors",
)
@option(
    "--profile",
    type=str,
    default=None,
    help="Load configuration from a named profile (e.g., 'production', 'test')",
)
@option(
    "--set",
    "set_overrides",
    multiple=True,
    default=(),
    metavar="SECTION.KEY=VALUE",
    help="Override a configuration setting (repeatable).",
)
@option(
    "--env-file",
    "env_file",
    type=click.Path(exists=True, file_okay=True, dir_okay=False, readable=True),
    default=None,
    help="Explicit .env file path (skips upward directory search).",
)
@click.pass_context
def cli(
    ctx: click.Context,
    traceback: bool,
    profile: str | None,
    set_overrides: tuple[str, ...],
    env_file: str | None,
) -> None:
    """Root command storing global flags and syncing shared traceback state.

    Loads configuration once with the profile, applies any ``--set`` overrides,
    and stores it in the Click context for all subcommands to access. A load
    failure is stored rather than raised, so a command that does not read the
    configuration still runs. Mirrors
    the traceback flag into ``lib_cli_exit_tools.config`` so downstream helpers
    observe the preference.

    Example:
        ``obj`` is the services factory; a console script passes ``build_production``:

        >>> from click.testing import CliRunner
        >>> from kicad_skill.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["info"], obj=build_testing)
        >>> result.exit_code, result.output.splitlines()[0]
        (0, 'Info for kicad-skill:')
    """
    # First, before anything that can raise: main() reads this flag when it reports an exception,
    # so a crash in the services factory, the config loader or logging setup honours --traceback.
    apply_traceback_preferences(traceback)
    # ctx.obj is always the services factory (production or test). click types it as Any, which
    # callable() would narrow to a callable returning object; declared first, it keeps its type.
    factory: Callable[[], AppServices] | None = ctx.obj
    if not callable(factory):
        raise RuntimeError("Services factory not provided. This is a bug.")
    services = factory()
    # A load failure is recorded, not reported here: see config_load for who reports it.
    config, config_error = load_config(services, profile=profile, env_file=env_file, set_overrides=set_overrides)
    config, config_error = start_logging(services, config, config_error, env_file=env_file)
    store_cli_context(
        ctx,
        traceback=traceback,
        config=config,
        services=services,
        profile=profile,
        set_overrides=set_overrides,
        env_file=env_file,
        config_error=config_error,
    )

    if ctx.invoked_subcommand is None:
        safe_console.echo(ctx.get_help())


# Deferred import required to break a circular dependency: this module defines
# the ``cli`` group, commands register themselves onto it, and those command
# modules import from package ancestors. This is the standard Click pattern.
def _register_commands() -> None:
    from .commands import (  # noqa: PLC0415 - deferred: breaks the root<->commands circular import (see above)
        cli_bom,
        cli_config,
        cli_config_deploy,
        cli_config_generate_examples,
        cli_drc,
        cli_erc,
        cli_fab,
        cli_info,
        cli_jlc,
        cli_jobset,
        cli_netlist,
        cli_schematic,
        cli_version,
    )

    for cmd in (
        cli_info,
        cli_config,
        cli_config_deploy,
        cli_config_generate_examples,
        cli_version,
        cli_erc,
        cli_drc,
        cli_netlist,
        cli_schematic,
        cli_fab,
        cli_bom,
        cli_jlc,
        cli_jobset,
    ):
        cli.add_command(cmd)


_register_commands()


__all__ = ["LAZY_COMMANDS", "cli"]
