"""Check a design with KiCad's own tools: ERC, DRC, netlist equivalence, courtyard overlaps.

Every check that needs KiCad runs ``kicad-cli`` (found on ``PATH`` or through ``KICAD_CLI``) and
reads its JSON report into typed results. kicad-cli writes descriptions in the user's KiCad
language, so results are matched by KiCad's untranslated ``type`` keys and by UUID only.

Example::

    from pathlib import Path

    from kicad_skill.check import Severity, courtyard_overlaps, drc, erc, netlist_equivalence

    report = drc(Path("board.kicad_pcb"))  # compares with board.kicad_sch when it exists
    print(report.counts()[Severity.ERROR], report.parity.value)
    for violation in report.of_type("clearance"):
        print(violation.severity.value, [item.uuid for item in violation.items])
    print(erc(Path("board.kicad_sch")).errors)
    print(netlist_equivalence(Path("board.kicad_sch"), Path("board.net")).matches)
    print(courtyard_overlaps(Path("board.kicad_pcb")).pairs)
"""

from __future__ import annotations

from kicad_skill.adapters.kicad_cli.checks import courtyard_overlaps, drc, erc, netlist_equivalence, schematic_netlist
from kicad_skill.adapters.kicad_cli.runner import CliResult, KicadCliError, find_kicad_cli, run_kicad_cli
from kicad_skill.domain.board import BoardFileError, copper_layers, footprint_references
from kicad_skill.domain.check.connectivity import ConnectivityDiff, PinGroup, connectivity_diff, pin_groups
from kicad_skill.domain.check.courtyard import COURTYARDS_OVERLAP, CourtyardReport, RefPair, courtyard_report
from kicad_skill.domain.check.report import (
    CheckReport,
    DrcReport,
    ErcReport,
    ErcSheet,
    ParityStatus,
    Position,
    ReportError,
    ReportItem,
    Severity,
    Violation,
    parse_drc_report,
    parse_erc_report,
    severity_counts,
)

__all__ = [
    "COURTYARDS_OVERLAP",
    "BoardFileError",
    "CheckReport",
    "CliResult",
    "ConnectivityDiff",
    "CourtyardReport",
    "DrcReport",
    "ErcReport",
    "ErcSheet",
    "KicadCliError",
    "ParityStatus",
    "PinGroup",
    "Position",
    "RefPair",
    "ReportError",
    "ReportItem",
    "Severity",
    "Violation",
    "connectivity_diff",
    "copper_layers",
    "courtyard_overlaps",
    "courtyard_report",
    "drc",
    "erc",
    "find_kicad_cli",
    "footprint_references",
    "netlist_equivalence",
    "parse_drc_report",
    "parse_erc_report",
    "pin_groups",
    "run_kicad_cli",
    "schematic_netlist",
    "severity_counts",
]
