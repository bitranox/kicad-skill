"""The ``mcp`` command: serve the KiCad tools to an MCP client over stdin/stdout."""

from __future__ import annotations

import rich_click as click

from kicad_skill.adapters.mcp_server import serve
from kicad_skill.adapters.operations.llm_repair import LLM_SECTION

from ..config_load import require_config
from ..constants import CLICK_CONTEXT_SETTINGS
from ..context import get_cli_context
from ..typed_click import get_current_context

__all__ = ["cli_mcp"]


@click.command("mcp", context_settings=CLICK_CONTEXT_SETTINGS)
def cli_mcp() -> None:
    """Serve the KiCad tools over MCP on stdin/stdout (register it as `uvx kicad-skill mcp`).

    The tools are the CLI's commands, returning the same JSON envelope; writes go through the
    write guard. stdout carries only the MCP protocol; logs go to stderr. The routing tools use
    the configuration's [krt] section (the router build) and place-auto's LLM repair its [llm_repair] section,
    both read once at start.
    \f
    Example:
        >>> from click.testing import CliRunner
        >>> from kicad_skill.adapters.cli.root import cli
        >>> from kicad_skill.composition import build_testing
        >>> result = CliRunner().invoke(cli, ["mcp", "--help"], obj=build_testing)
        >>> result.exit_code, "stdin/stdout" in result.stdout
        (0, True)
    """
    ctx = get_current_context()
    config = require_config(ctx, get_cli_context(ctx))
    serve(krt_section=config.get("krt"), llm_section=config.get(LLM_SECTION))
