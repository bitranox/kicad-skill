"""The write operations the CLI and the MCP server share: netlist, BOM, fab files, JLC, jobsets, zone refill.

A write that can hit a KiCad design file goes through the write guard
(:mod:`kicad_skill.adapters.kicad_files.guarded_write`); a refusal is an answer (``no``, with
the refused write as data), not an error, and nothing runs after it. Generated outputs with
names of their own (Gerbers, renders, JLC files) are written freely, as the guard's rules say.
"""

from __future__ import annotations

import re
import shutil
import tempfile
from pathlib import Path

from kicad_skill.adapters.input_files import existing_file, output_file
from kicad_skill.adapters.kicad_cli.checks import drc, schematic_netlist
from kicad_skill.adapters.kicad_cli.fab_export import FabOptions, RenderQuality, export_fab
from kicad_skill.adapters.kicad_cli.jlc_files import export_jlc_assembly
from kicad_skill.adapters.kicad_cli.runner import run_kicad_cli
from kicad_skill.adapters.kicad_files.board_as_read import BoardAsRead
from kicad_skill.adapters.kicad_files.guarded_write import (
    WriteRefusedError,
    begin_write,
    check_write,
    guarded_write,
)
from kicad_skill.adapters.kicad_files.schematic_files import read_netlist
from kicad_skill.adapters.kicad_files.text_files import decoded_text, read_text
from kicad_skill.adapters.operations.block_guard import blocks_not_whole, require_intact_groups
from kicad_skill.adapters.operations.board_write import write_board
from kicad_skill.adapters.operations.checks import drc_data
from kicad_skill.adapters.operations.results import (
    Answer,
    BomData,
    FabData,
    JlcData,
    JobsetData,
    NetlistExportData,
    Outcome,
    RefusedData,
    write_data,
)
from kicad_skill.domain.check.report import Severity
from kicad_skill.domain.fab.bom import bom_csv, bom_rows
from kicad_skill.domain.jobset import jobset_effects
from kicad_skill.domain.schematic.netlist import parse_netlist

__all__ = [
    "JOBSET_LOG_LINES",
    "export_bom",
    "export_fab_files",
    "export_jlc",
    "export_netlist",
    "fab_options",
    "refill_zones",
    "run_jobset",
]

#: How many of kicad-cli's last output lines a jobset result carries, for people to read.
JOBSET_LOG_LINES = 60


def _refused(command: str, refused: WriteRefusedError) -> Outcome:
    return Outcome(command=command, answer=Answer.NO, data=RefusedData(write=write_data(refused.decision)))


def export_netlist(schematic: str | Path, *, output: str | Path, force: bool = False) -> Outcome:
    """Write the netlist kicad-cli exports from ``schematic`` (whole hierarchy) to ``output``.

    Raises:
        InputError: ``schematic`` is not an existing ``.kicad_sch`` or ``output``'s folder is missing.
        KicadCliError: kicad-cli is missing or could not read the schematic.
    """
    sch = existing_file(schematic, suffixes=(".kicad_sch",), role="schematic")
    out = output_file(output, role="netlist output")
    with tempfile.TemporaryDirectory(prefix="kicad_skill_net_") as tmp:
        written = Path(tmp) / "schematic.net"
        run_kicad_cli(["sch", "export", "netlist", "--format", "kicadsexpr", "-o", str(written), str(sch)]).checked()
        data = written.read_bytes()
    netlist = parse_netlist(data.decode("utf-8"))
    try:
        done = guarded_write(out, data, force=force)
    except WriteRefusedError as refused:
        return _refused("netlist export", refused)
    result = NetlistExportData(
        schematic=str(sch),
        parts=len(netlist.parts),
        nets=len(netlist.nets),
        write=write_data(done.decision, done.summary),
    )
    return Outcome(command="netlist export", answer=Answer.YES, data=result)


def export_bom(source: str | Path, *, output: str | Path | None = None, force: bool = False) -> Outcome:
    """Write the BOM of ``source`` (a schematic, or a ``.net`` file) as CSV.

    Args:
        source: a ``.kicad_sch`` (its netlist comes from kicad-cli) or a ``.net``.
        output: the CSV; by default ``fab/<source>_bom.csv`` beside the source.
        force: overwrite a tracked design file with uncommitted changes, should ``output`` be one.

    Raises:
        InputError: ``source`` is not an existing ``.kicad_sch`` or ``.net``.
        KicadCliError: kicad-cli could not read the schematic.
    """
    src = existing_file(source, suffixes=(".kicad_sch", ".net"), role="BOM source")
    netlist = schematic_netlist(src) if src.suffix == ".kicad_sch" else read_netlist(src)
    if output is None:
        target = src.parent / "fab" / f"{src.stem}_bom.csv"
        target.parent.mkdir(parents=True, exist_ok=True)
    else:
        target = output_file(output, role="BOM output")
    rows = bom_rows(netlist.parts.values())
    try:
        done = guarded_write(target, bom_csv(rows).encode("utf-8"), force=force)
    except WriteRefusedError as refused:
        return _refused("bom", refused)
    data = BomData(source=str(src), rows=len(rows), write=write_data(done.decision, done.summary))
    return Outcome(command="bom", answer=Answer.YES, data=data)


def export_fab_files(
    board: str | Path,
    *,
    folder: str | Path | None = None,
    netlist: str | Path | None = None,
    options: FabOptions | None = None,
) -> Outcome:
    """Write the board house's files and the documentation for ``board`` (see :func:`export_fab`).

    Raises:
        InputError: ``board`` or ``netlist`` is not an existing file of its kind.
        FabExportError: the schematic does not join the pins ``netlist`` joins; nothing is written.
        KicadCliError: kicad-cli is missing or failed.
    """
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    net = existing_file(netlist, suffixes=(".net",), role="netlist") if netlist is not None else None
    out = Path(folder).expanduser().resolve() if folder is not None else None
    done = export_fab(pcb, folder=out, netlist=net, options=options)
    data = FabData(
        folder=str(done.folder),
        gerbers=[str(p) for p in done.gerbers],
        gerber_zip=str(done.gerber_zip),
        bom=str(done.bom) if done.bom else None,
        bom_rows=done.bom_rows,
        schematic_pdf=str(done.schematic_pdf) if done.schematic_pdf else None,
        positions=str(done.positions) if done.positions else None,
        renders=[str(p) for p in done.renders],
    )
    return Outcome(command="fab export", answer=Answer.YES, data=data)


def fab_options(*, positions: bool, renders: bool, render_quality: str) -> FabOptions:
    """The :class:`FabOptions` for the flags a caller passed; ``render_quality`` is ``basic`` or ``high``."""
    return FabOptions(positions=positions, renders=renders, render_quality=RenderQuality(render_quality))


def export_jlc(
    board: str | Path,
    *,
    schematic: str | Path | None = None,
    folder: str | Path | None = None,
    lcsc_field: str = "LCSC",
) -> Outcome:
    """Write JLC's BOM and CPL for ``board``; the answer is ``no`` while parts need a person's check.

    Raises:
        InputError: ``board`` or ``schematic`` is not an existing file of its kind.
        KicadCliError: kicad-cli is missing or failed.
        JlcInputError: kicad-cli's BOM or position file lacks a column the conversion reads.
    """
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    sch = existing_file(schematic, suffixes=(".kicad_sch",), role="schematic") if schematic is not None else None
    if sch is None:
        sch = existing_file(pcb.with_suffix(".kicad_sch"), suffixes=(".kicad_sch",), role="schematic beside the board")
    out = Path(folder).expanduser().resolve() if folder is not None else None
    done = export_jlc_assembly(pcb, schematic=sch, folder=out, lcsc_field=lcsc_field)
    assembly = done.assembly
    data = JlcData(
        bom=str(done.bom),
        cpl=str(done.cpl),
        parts=assembly.parts,
        placements=len(assembly.placements),
        no_lcsc=list(assembly.no_lcsc),
        missing_position=list(assembly.missing_position),
        not_assembled=list(assembly.not_assembled),
    )
    clean = not (assembly.no_lcsc or assembly.missing_position)
    return Outcome(command="jlc", answer=Answer.YES if clean else Answer.NO, data=data)


_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _tail(text: str) -> str:
    """The last lines of kicad-cli's output, its terminal colour codes removed."""
    return "\n".join(_ANSI.sub("", text).splitlines()[-JOBSET_LOG_LINES:])


def run_jobset(
    project: str | Path,
    *,
    jobset: str | Path,
    output: str | None = None,
    stop_on_error: bool = False,
    force: bool = False,
) -> Outcome:
    """Run the KiCad jobset ``jobset`` on ``project``; the answer is ``no`` when a job failed.

    A jobset whose DRC job saves the board writes ``<project>.kicad_pcb``, so the guard is asked
    first (and writes the ``.bak`` it wants); kicad-cli then writes the board itself. A jobset
    that runs command lines (``special_execute`` jobs) is reported in ``runs_commands``: what
    those commands write, nothing here can guard.

    Args:
        project: the ``.kicad_pro``.
        jobset: the ``.kicad_jobset``.
        output: run only the output with this id; by default every output.
        stop_on_error: stop at the first failing job.
        force: let a saving DRC job overwrite a board with uncommitted changes.

    Raises:
        InputError: ``project`` or ``jobset`` is not an existing file of its kind.
        JobsetError: the jobset file is not a KiCad jobset.
        KicadCliError: kicad-cli is missing or could not start.
    """
    pro = existing_file(project, suffixes=(".kicad_pro",), role="project")
    job_file = existing_file(jobset, suffixes=(".kicad_jobset",), role="jobset")
    effects = jobset_effects(read_text(job_file))
    pending = None
    if effects.saves_board:
        try:
            pending = begin_write(pro.with_suffix(".kicad_pcb"), force=force)
        except WriteRefusedError as refused:
            return _refused("jobset run", refused)
    args = ["jobset", "run", "--file", str(job_file)]
    args += ["--output", output] if output else []
    args += ["--stop-on-error"] if stop_on_error else []
    done = run_kicad_cli([*args, str(pro)])
    data = JobsetData(
        project=str(pro),
        jobset=str(job_file),
        job_types=list(effects.job_types),
        runs_commands=effects.runs_commands,
        returncode=done.returncode,
        log=_tail(done.stdout + done.stderr),
        board_write=write_data(pending.decision, pending.finish()) if pending is not None else None,
    )
    return Outcome(command="jobset run", answer=Answer.YES if done.ok else Answer.NO, data=data)


def _refilled_board(read: BoardAsRead) -> bytes:
    """The board after kicad-cli refilled its zones and saved it, run on a copy in a temporary folder."""
    with tempfile.TemporaryDirectory(prefix="kicad_skill_refill_") as tmp:
        folder = Path(tmp)
        for suffix in (".kicad_pro", ".kicad_dru"):
            source = read.path.with_suffix(suffix)
            if source.is_file():
                shutil.copyfile(source, folder / source.name)
        copy = folder / read.path.name
        copy.write_bytes(read.content)
        report = folder / "drc.json"
        args = ["pcb", "drc", "--refill-zones", "--save-board", "--format", "json", "-o", str(report), str(copy)]
        run_kicad_cli(args).checked()
        return copy.read_bytes()


def refill_zones(
    board: str | Path, *, schematic_parity: bool = True, fail_on: Severity = Severity.ERROR, force: bool = False
) -> Outcome:
    """Refill ``board``'s zones, save it through the guard, then run the DRC on the saved board.

    kicad-cli refills and saves a copy of the board (with its project and custom rules) in a
    temporary folder; the result replaces the board atomically, after the guard allowed it. KiCad drops a group
    member that names nothing when it saves, and the group then looks whole, so a broken block group is refused
    first. A refilled board on which a routed block lost something is not written: the answer is ``no``,
    ``data.not_written`` says what it lost, and the DRC is the board's as it is.

    Raises:
        InputError: ``board`` is not an existing ``.kicad_pcb``, a block group of it is broken, or ``fail_on`` is
            not error or warning.
        KicadCliError: kicad-cli is missing or failed.
        ReportError: kicad-cli's DRC report has an unknown shape.
    """
    pcb = existing_file(board, suffixes=(".kicad_pcb",), role="board")
    decision = check_write(pcb, force=force)
    if not decision.allowed:
        return _refused("drc refill", WriteRefusedError(decision))
    read = BoardAsRead(pcb)
    text = read.text
    unchecked = require_intact_groups(text, None)
    refilled = _refilled_board(read)
    if lost := blocks_not_whole(text, decoded_text(refilled)):
        data = drc_data(pcb, drc(pcb, schematic_parity=schematic_parity), fail_on=fail_on)
        data = data.model_copy(update={"not_written": lost})
        return Outcome(command="drc refill", answer=Answer.NO, data=data, skipped=unchecked)
    done = write_board(read, refilled, force=force)
    if not done.written:
        return done.refusal("drc refill", unchecked)
    data = drc_data(pcb, drc(pcb, schematic_parity=schematic_parity), fail_on=fail_on)
    data = data.model_copy(update={"refill": done.data})
    answer = Answer.YES if data.failing == 0 else Answer.NO
    return Outcome(command="drc refill", answer=answer, data=data, skipped=(*unchecked, *done.skipped))
