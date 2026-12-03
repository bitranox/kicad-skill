"""CLI command implementations.

Collects all subcommand functions and re-exports them for registration
with the root CLI group.

Contents:
    * Info commands from :mod:`.info`
    * Config commands from :mod:`.config`
    * KiCad read commands from :mod:`.kicad_checks`, write commands from :mod:`.kicad_writes`
    * :mod:`.mcp` is not imported here: the root group loads it lazily (see ``root.LAZY_COMMANDS``)
"""

from __future__ import annotations

from .config import cli_config, cli_config_deploy, cli_config_generate_examples
from .info import cli_info
from .kicad_checks import cli_drc, cli_erc, cli_netlist, cli_schematic, cli_version
from .kicad_writes import cli_bom, cli_fab, cli_jlc, cli_jobset

__all__ = [
    "cli_bom",
    "cli_config",
    "cli_config_deploy",
    "cli_config_generate_examples",
    "cli_drc",
    "cli_erc",
    "cli_fab",
    "cli_info",
    "cli_jlc",
    "cli_jobset",
    "cli_netlist",
    "cli_schematic",
    "cli_version",
]
