"""The MCP server: the CLI's KiCad operations as MCP tools over stdin/stdout.

Every tool calls the same operation the CLI command of that name runs
(:mod:`kicad_skill.adapters.operations`) and returns the same envelope the CLI prints under
``--json``: ``{ok, command, answer, data, skipped}``. An operation that could not run (a bad
path, kicad-cli missing or failing) is a tool error whose text names the error's type
(``Error executing tool erc: InputError: ...``; the SDK writes the part before the type).

Writes are on (design decision D4) and go through the write guard: a file open in KiCad is
refused whatever ``force`` says, a tracked file with uncommitted changes is refused unless
``force`` is true, and outside git a ``.bak`` is written first. A refusal is not an error: the
envelope answers ``no`` and its data names the refused write and why.

Built on the official MCP Python SDK; in mcp 2.x its ``FastMCP`` is called ``MCPServer``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from kicad_skill import __init__conf__
from kicad_skill.adapters.operations import (
    check_netlist_same,
    check_schematic,
    export_bom,
    export_fab_files,
    export_jlc,
    export_netlist,
    fab_options,
    kicad_version,
    refill_zones,
    run_drc,
    run_erc,
    run_jobset,
)
from kicad_skill.domain.check.report import Severity

if TYPE_CHECKING:
    from collections.abc import Callable

    from kicad_skill.adapters.operations import Outcome

__all__ = ["READ_TOOLS", "WRITE_TOOLS", "build_server", "serve"]

#: Tools that only read: they never write a file the caller has.
READ_TOOLS = ("version", "erc", "drc", "netlist_same", "schematic_check")

#: Tools that write files, every design-file write through the write guard.
WRITE_TOOLS = ("netlist_export", "bom", "fab_export", "jlc", "jobset_run", "drc_refill")

INSTRUCTIONS = """KiCad 10 tools through kicad-cli: ERC, DRC, netlist comparison, fab files, BOM, JLC files, jobsets.
Every tool returns {ok, command, answer, data, skipped}; answer is "yes" (clean, same, written) or "no"
(violations, differences, a refused write). skipped names checks that applied but could not run.
Writes go through a guard: a file open in KiCad is always refused; a tracked file with uncommitted changes
is refused unless force=true; outside git a .bak is kept. Paths must exist and be the expected KiCad file."""

_READ = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True)
_WRITE_OUTPUTS = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True)
_WRITE_DESIGN = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False)

FailOn = Literal["error", "warning"]


def _envelope(action: Callable[[], Outcome]) -> dict[str, Any]:
    """Run ``action`` and return its envelope; a failure becomes a tool error naming its type."""
    try:
        outcome = action()
    except Exception as error:  # the MCP boundary: any failure is reported to the client as a typed tool error
        raise ToolError(f"{type(error).__name__}: {error}") from error
    return outcome.envelope()


def _register_read_tools(server: MCPServer[Any]) -> None:
    @server.tool(annotations=_READ)
    def version() -> dict[str, Any]:
        """Which kicad-cli runs and the KiCad version it reports."""
        return _envelope(kicad_version)

    @server.tool(annotations=_READ)
    def erc(*, schematic: str, fail_on: FailOn = "error") -> dict[str, Any]:
        """KiCad's electrical rules check on a root .kicad_sch; answer no when violations reach fail_on."""
        return _envelope(lambda: run_erc(schematic, fail_on=Severity(fail_on)))

    @server.tool(annotations=_READ)
    def drc(*, board: str, schematic_parity: bool = True, fail_on: FailOn = "error") -> dict[str, Any]:
        """KiCad's design rules check on a .kicad_pcb, compared with <board>.kicad_sch when present; never writes."""
        return _envelope(lambda: run_drc(board, schematic_parity=schematic_parity, fail_on=Severity(fail_on)))

    @server.tool(annotations=_READ)
    def netlist_same(*, first: str, second: str) -> dict[str, Any]:
        """Whether two of .net/.kicad_sch/.kicad_pcb join the same pins, net names ignored."""
        return _envelope(lambda: check_netlist_same(first, second))

    @server.tool(annotations=_READ)
    def schematic_check(*, schematic: str, netlist: str | None = None, fail_on: FailOn = "error") -> dict[str, Any]:
        """ERC, then the schematic's pins against a netlist (default <name>.net) and <name>.kicad_pcb beside it."""
        return _envelope(lambda: check_schematic(schematic, netlist=netlist, fail_on=Severity(fail_on)))


def _register_output_tools(server: MCPServer[Any]) -> None:
    @server.tool(annotations=_WRITE_OUTPUTS)
    def netlist_export(*, schematic: str, output: str, force: bool = False) -> dict[str, Any]:
        """Write the netlist kicad-cli exports from a schematic (whole hierarchy) to output."""
        return _envelope(lambda: export_netlist(schematic, output=output, force=force))

    @server.tool(annotations=_WRITE_OUTPUTS)
    def bom(*, source: str, output: str | None = None, force: bool = False) -> dict[str, Any]:
        """Write the BOM of a .kicad_sch or .net as CSV (default fab/<name>_bom.csv beside it)."""
        return _envelope(lambda: export_bom(source, output=output, force=force))

    @server.tool(annotations=_WRITE_OUTPUTS)
    def fab_export(
        *,
        board: str,
        folder: str | None = None,
        netlist: str | None = None,
        positions: bool = False,
        render: Literal["none", "basic", "high"] = "high",
    ) -> dict[str, Any]:
        """Write Gerbers, drill files and their zip, the BOM, the schematic PDF, optional positions, and 3D renders.

        render picks the 3D renders: "high" (ray-traced, minutes on a large board), "basic", or "none"."""
        quality = "basic" if render == "none" else render
        options = fab_options(positions=positions, renders=render != "none", render_quality=quality)
        return _envelope(lambda: export_fab_files(board, folder=folder, netlist=netlist, options=options))

    @server.tool(annotations=_WRITE_OUTPUTS)
    def jlc(
        *, board: str, schematic: str | None = None, folder: str | None = None, lcsc_field: str = "LCSC"
    ) -> dict[str, Any]:
        """Write JLCPCB's BOM and CPL; answer no while parts lack an LCSC number or a position."""
        return _envelope(lambda: export_jlc(board, schematic=schematic, folder=folder, lcsc_field=lcsc_field))


def _register_design_tools(server: MCPServer[Any]) -> None:
    @server.tool(annotations=_WRITE_DESIGN)
    def jobset_run(
        *, project: str, jobset: str, output: str | None = None, stop_on_error: bool = False, force: bool = False
    ) -> dict[str, Any]:
        """Run a .kicad_jobset on a .kicad_pro. A DRC job that saves the board goes through the write guard;
        command-line jobs (special_execute) run whatever the jobset says and are reported in runs_commands."""
        return _envelope(
            lambda: run_jobset(project, jobset=jobset, output=output, stop_on_error=stop_on_error, force=force)
        )

    @server.tool(annotations=_WRITE_DESIGN)
    def drc_refill(
        *, board: str, schematic_parity: bool = True, fail_on: FailOn = "error", force: bool = False
    ) -> dict[str, Any]:
        """Refill the board's zones, save it through the write guard, then run the DRC on the saved board."""
        return _envelope(
            lambda: refill_zones(board, schematic_parity=schematic_parity, fail_on=Severity(fail_on), force=force)
        )


def build_server() -> MCPServer[Any]:
    """The MCP server with every KiCad tool registered."""
    server: MCPServer[Any] = MCPServer(name="kicad-skill", instructions=INSTRUCTIONS, version=__init__conf__.version)
    _register_read_tools(server)
    _register_output_tools(server)
    _register_design_tools(server)
    return server


def serve() -> None:
    """Serve the KiCad tools over stdin/stdout until the client closes the connection."""
    build_server().run("stdio")
