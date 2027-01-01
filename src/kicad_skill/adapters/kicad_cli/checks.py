"""KiCad's own checks run through kicad-cli: ERC, DRC, the schematic's netlist, courtyard overlaps.

Reports are written to a temporary folder and read back, never beside the design. kicad-cli itself
writes a ``<name>.kicad_prl`` (local project settings) beside the file it checks when there is
none yet; that is KiCad's doing and not undone here.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from kicad_skill.adapters.kicad_cli.runner import run_kicad_cli
from kicad_skill.adapters.kicad_files.schematic_files import read_netlist
from kicad_skill.adapters.kicad_files.text_files import read_text
from kicad_skill.domain.board import footprint_references
from kicad_skill.domain.check.connectivity import ConnectivityDiff, connectivity_diff
from kicad_skill.domain.check.courtyard import CourtyardReport, courtyard_report
from kicad_skill.domain.check.report import (
    DrcReport,
    ErcReport,
    ParityStatus,
    parse_drc_report,
    parse_erc_report,
)
from kicad_skill.domain.schematic.netlist import Netlist, parse_netlist

__all__ = ["courtyard_overlaps", "drc", "erc", "netlist_equivalence", "refill_and_check", "schematic_netlist"]


def erc(schematic: Path) -> ErcReport:
    """Run KiCad's electrical rules check on ``schematic`` (the root ``.kicad_sch``), every severity.

    Raises:
        KicadCliError: kicad-cli is missing or could not check the file.
        ReportError: the report is not the JSON shape KiCad 10 writes.
    """
    with tempfile.TemporaryDirectory(prefix="kicad_skill_erc_") as tmp:
        out = Path(tmp) / "erc.json"
        run_kicad_cli(["sch", "erc", "--format", "json", "--severity-all", "-o", str(out), str(schematic)]).checked()
        return parse_erc_report(read_text(out))


def drc(board: Path, *, schematic_parity: bool = True, refill_zones: bool = False) -> DrcReport:
    """Run KiCad's design rules check on ``board``, every severity.

    Args:
        board: the ``.kicad_pcb``.
        schematic_parity: also compare the board with ``<board>.kicad_sch`` beside it. Without
            that file nothing is compared, which :attr:`DrcReport.parity` records as
            ``NO_SCHEMATIC`` (kicad-cli would report the same empty list either way).
        refill_zones: refill the copper zones before checking; the board file is not saved.

    Raises:
        KicadCliError: kicad-cli is missing or could not check the board.
        ReportError: the report is not the JSON shape KiCad 10 writes.
    """
    parity = ParityStatus.NOT_REQUESTED
    if schematic_parity:
        parity = ParityStatus.CHECKED if board.with_suffix(".kicad_sch").is_file() else ParityStatus.NO_SCHEMATIC
    args = ["pcb", "drc", "--format", "json", "--severity-all"]
    if parity is ParityStatus.CHECKED:
        args.append("--schematic-parity")
    if refill_zones:
        args.append("--refill-zones")
    with tempfile.TemporaryDirectory(prefix="kicad_skill_drc_") as tmp:
        out = Path(tmp) / "drc.json"
        run_kicad_cli([*args, "-o", str(out), str(board)]).checked()
        return parse_drc_report(read_text(out), parity=parity)


def refill_and_check(board: Path, *, all_track_errors: bool = False) -> DrcReport:
    """Refill ``board``'s zones with KiCad's filler, save it so, and return the DRC of the filled board.

    Only for a staged copy: the board file is rewritten by kicad-cli.

    Args:
        board: the ``.kicad_pcb``.
        all_track_errors: name everything a track is too close to; KiCad stops at the first one otherwise.

    Raises:
        KicadCliError: kicad-cli is missing or could not check the board.
        ReportError: the report is not the JSON shape KiCad 10 writes.
    """
    args = ["pcb", "drc", "--format", "json", "--severity-all", "--refill-zones", "--save-board"]
    if all_track_errors:
        args.append("--all-track-errors")
    with tempfile.TemporaryDirectory(prefix="kicad_skill_drc_") as tmp:
        out = Path(tmp) / "drc.json"
        run_kicad_cli([*args, "-o", str(out), str(board)]).checked()
        return parse_drc_report(read_text(out), parity=ParityStatus.NOT_REQUESTED)


def schematic_netlist(schematic: Path) -> Netlist:
    """The netlist kicad-cli exports from ``schematic`` across its whole hierarchy.

    Raises:
        KicadCliError: kicad-cli is missing or could not read the schematic.
    """
    with tempfile.TemporaryDirectory(prefix="kicad_skill_net_") as tmp:
        out = Path(tmp) / "schematic.net"
        run_kicad_cli(["sch", "export", "netlist", "--format", "kicadsexpr", "-o", str(out), str(schematic)]).checked()
        return parse_netlist(read_text(out))


def netlist_equivalence(schematic: Path, netlist: Path) -> ConnectivityDiff:
    """Whether ``schematic`` joins exactly the pins the netlist file ``netlist`` joins, net names ignored.

    The schematic's connections come from kicad-cli (KiCad's own reading of the whole hierarchy),
    so a schematic drawn by any tool is checked rather than trusted.

    Raises:
        KicadCliError: kicad-cli is missing or could not read the schematic.
    """
    return connectivity_diff(read_netlist(netlist), schematic_netlist(schematic))


def courtyard_overlaps(board: Path) -> CourtyardReport:
    """Which parts' courtyards collide on ``board``, from KiCad's DRC, named by reference.

    DRC items are matched to footprints by UUID, read from the board file itself; the DRC's
    descriptions are in the user's language and are never parsed.

    Raises:
        KicadCliError: kicad-cli is missing or could not check the board.
        BoardFileError: the board file does not parse whole.
    """
    report = drc(board, schematic_parity=False)
    return courtyard_report(report, footprint_references(read_text(board)))
