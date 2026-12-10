"""The read operations the CLI and the MCP server share: version, ERC, DRC, netlist comparison.

Each takes the paths a caller passed, checks them (:mod:`kicad_skill.adapters.input_files`), runs KiCad's own tools and
returns an :class:`~.results.Outcome`. ``fail_on`` decides which violations make the answer
``no``: ``error`` counts errors only, ``warning`` counts errors and warnings; exclusions,
ignored and informational items never do.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kicad_skill.adapters.input_files import InputError, existing_file
from kicad_skill.adapters.kicad_cli.checks import drc, erc, schematic_netlist
from kicad_skill.adapters.kicad_cli.runner import find_kicad_cli, run_kicad_cli
from kicad_skill.adapters.kicad_files.schematic_files import read_netlist
from kicad_skill.adapters.kicad_files.text_files import read_text
from kicad_skill.adapters.operations.results import (
    Answer,
    DrcData,
    ErcData,
    NetlistSameData,
    Outcome,
    SchematicCheckData,
    Skipped,
    VersionData,
)
from kicad_skill.domain.board import board_netlist
from kicad_skill.domain.check.connectivity import connectivity_diff
from kicad_skill.domain.check.report import CheckReport, ParityStatus, Severity

if TYPE_CHECKING:
    from pathlib import Path

    from kicad_skill.domain.check.report import DrcReport
    from kicad_skill.domain.schematic.netlist import Netlist

__all__ = [
    "NETLIST_SUFFIXES",
    "check_netlist_same",
    "check_schematic",
    "drc_data",
    "failing_count",
    "kicad_version",
    "load_netlist",
    "run_drc",
    "run_erc",
]

#: The files a netlist comparison reads, and how each is read.
NETLIST_SUFFIXES = (".net", ".kicad_sch", ".kicad_pcb")

_FAILING = {
    Severity.ERROR: frozenset({Severity.ERROR}),
    Severity.WARNING: frozenset({Severity.ERROR, Severity.WARNING}),
}


def failing_count(report: CheckReport, fail_on: Severity) -> int:
    """How many of ``report``'s violations fail at ``fail_on`` (error: errors; warning: errors and warnings).

    Raises:
        InputError: ``fail_on`` is neither error nor warning.
    """
    if fail_on not in _FAILING:
        raise InputError(f"fail_on must be error or warning, got {fail_on.value}")
    counts = report.counts()
    return sum(counts[severity] for severity in _FAILING[fail_on])


def _answer(*, yes: bool) -> Answer:
    return Answer.YES if yes else Answer.NO


def kicad_version() -> Outcome:
    """Which kicad-cli runs and what version it reports.

    Raises:
        KicadCliError: kicad-cli is missing or failed.
    """
    cli = find_kicad_cli()
    done = run_kicad_cli(["version"], cli=cli).checked()
    return Outcome(command="version", answer=Answer.YES, data=VersionData(kicad_cli=cli, version=done.stdout.strip()))


def _erc_data(schematic: Path, fail_on: Severity) -> ErcData:
    report = erc(schematic)
    failing = failing_count(report, fail_on)
    return ErcData(path=str(schematic), counts=report.counts(), fail_on=fail_on, failing=failing, report=report)


def run_erc(schematic: str | Path, *, fail_on: Severity = Severity.ERROR) -> Outcome:
    """KiCad's electrical rules check on ``schematic``; the answer is ``no`` when violations fail ``fail_on``.

    Raises:
        InputError: ``schematic`` is not an existing ``.kicad_sch``, or ``fail_on`` is not error or warning.
        KicadCliError: kicad-cli is missing or could not check the file.
        ReportError: kicad-cli's report has an unknown shape.
    """
    path = existing_file(schematic, suffixes=(".kicad_sch",), role="schematic")
    data = _erc_data(path, fail_on)
    return Outcome(command="erc", answer=_answer(yes=data.failing == 0), data=data)


def drc_data(board: Path, report: DrcReport, *, fail_on: Severity) -> DrcData:
    """The reported data of one DRC run of ``board``."""
    failing = failing_count(report, fail_on)
    return DrcData(
        path=str(board),
        counts=report.counts(),
        fail_on=fail_on,
        failing=failing,
        parity=report.parity,
        report=report,
    )


def run_drc(
    board: str | Path, *, schematic_parity: bool = True, refill_zones: bool = False, fail_on: Severity = Severity.ERROR
) -> Outcome:
    """KiCad's design rules check on ``board``; the board file is never written.

    Args:
        board: the ``.kicad_pcb``.
        schematic_parity: also compare with ``<board>.kicad_sch`` when it exists.
        refill_zones: refill zones before checking, without saving them.
        fail_on: which violations make the answer ``no``.

    Raises:
        InputError: ``board`` is not an existing ``.kicad_pcb``, or ``fail_on`` is not error or warning.
        KicadCliError: kicad-cli is missing or could not check the board.
        ReportError: kicad-cli's report has an unknown shape.
    """
    path = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    data = drc_data(path, drc(path, schematic_parity=schematic_parity, refill_zones=refill_zones), fail_on=fail_on)
    skipped: tuple[Skipped, ...] = ()
    if schematic_parity and data.parity is ParityStatus.NO_SCHEMATIC:
        missing = path.with_suffix(".kicad_sch").name
        skipped = (Skipped(what="schematic parity", reason=f"no {missing} beside the board"),)
    return Outcome(command="drc", answer=_answer(yes=data.failing == 0), data=data, skipped=skipped)


def load_netlist(path: Path) -> tuple[Netlist, str]:
    """The netlist ``path`` holds and how it was read: ``net`` file, ``schematic`` (kicad-cli) or ``board``.

    Raises:
        KicadCliError: kicad-cli could not read a schematic.
        BoardFileError: a board file does not parse whole.
    """
    if path.suffix == ".kicad_sch":
        return schematic_netlist(path), "schematic"
    if path.suffix == ".kicad_pcb":
        return board_netlist(read_text(path)), "board"
    return read_netlist(path), "net"


def check_netlist_same(a: str | Path, b: str | Path) -> Outcome:
    """Whether ``a`` and ``b`` join the same pins, net names ignored.

    Each side is a netlist file (``.net``), a schematic (its netlist exported by kicad-cli across
    the hierarchy) or a board (the nets its pads are assigned).

    Raises:
        InputError: a side is not an existing ``.net``, ``.kicad_sch`` or ``.kicad_pcb``.
        KicadCliError: kicad-cli could not read a schematic.
        BoardFileError: a board file does not parse whole.
    """
    path_a = existing_file(a, suffixes=NETLIST_SUFFIXES, role="first netlist")
    path_b = existing_file(b, suffixes=NETLIST_SUFFIXES, role="second netlist")
    (net_a, kind_a), (net_b, kind_b) = load_netlist(path_a), load_netlist(path_b)
    data = NetlistSameData.of(a=(str(path_a), kind_a), b=(str(path_b), kind_b), diff=connectivity_diff(net_a, net_b))
    return Outcome(command="netlist same", answer=_answer(yes=data.same), data=data)


def _compare_schematic(schematic: Path, drawn: Netlist, other: Path) -> NetlistSameData:
    reference, kind = load_netlist(other)
    diff = connectivity_diff(reference, drawn)
    return NetlistSameData.of(a=(str(other), kind), b=(str(schematic), "schematic"), diff=diff)


def check_schematic(
    schematic: str | Path, *, netlist: str | Path | None = None, fail_on: Severity = Severity.ERROR
) -> Outcome:
    """Every check that applies to ``schematic``: ERC, then its pins against a netlist and against the board.

    The netlist is ``netlist`` or else ``<schematic>.net`` beside it; the board is
    ``<schematic>.kicad_pcb`` beside it. A comparison without its file is reported as skipped,
    never as passed.

    Raises:
        InputError: ``schematic`` or ``netlist`` is not an existing file of its kind.
        KicadCliError: kicad-cli is missing or could not read the schematic.
        ReportError: kicad-cli's ERC report has an unknown shape.
    """
    path = existing_file(schematic, suffixes=(".kicad_sch",), role="schematic")
    given = existing_file(netlist, suffixes=(".net",), role="netlist") if netlist is not None else None
    reference = given or path.with_suffix(".net")
    board = path.with_suffix(".kicad_pcb")
    erc_data = _erc_data(path, fail_on)
    skipped: list[Skipped] = []
    drawn = schematic_netlist(path) if reference.is_file() or board.is_file() else None
    data = SchematicCheckData(erc=erc_data)
    if drawn is not None and reference.is_file():
        data = data.model_copy(update={"netlist": _compare_schematic(path, drawn, reference)})
    else:
        skipped.append(Skipped(what="netlist", reason=f"no netlist given and no {reference.name} beside the schematic"))
    if drawn is not None and board.is_file():
        data = data.model_copy(update={"board": _compare_schematic(path, drawn, board)})
    else:
        skipped.append(Skipped(what="board", reason=f"no {board.name} beside the schematic"))
    same = all(side.same for side in (data.netlist, data.board) if side is not None)
    return Outcome(
        command="schematic check", answer=_answer(yes=erc_data.failing == 0 and same), data=data, skipped=tuple(skipped)
    )
