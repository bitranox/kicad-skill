"""The operations the CLI and the MCP server share, one function per command or tool.

Each operation checks the paths it is given, runs KiCad's tools, sends every design-file write
through the write guard and returns an :class:`Outcome`. The CLI renders it as text or as its
``--json`` envelope; the MCP server returns the same envelope. Neither transport has a code path
of its own.
"""

from __future__ import annotations

from .checks import check_netlist_same, check_schematic, kicad_version, run_drc, run_erc
from .inputs import InputError
from .placement import move_board_footprint
from .results import Answer, Outcome, Skipped
from .routing import route_board, route_setup, settings_from_config
from .writes import export_bom, export_fab_files, export_jlc, export_netlist, fab_options, refill_zones, run_jobset

__all__ = [
    "Answer",
    "InputError",
    "Outcome",
    "Skipped",
    "check_netlist_same",
    "check_schematic",
    "export_bom",
    "export_fab_files",
    "export_jlc",
    "export_netlist",
    "fab_options",
    "kicad_version",
    "move_board_footprint",
    "refill_zones",
    "route_board",
    "route_setup",
    "run_drc",
    "run_erc",
    "run_jobset",
    "settings_from_config",
]
