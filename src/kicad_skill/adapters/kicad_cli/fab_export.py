"""Manufacturing and documentation files for one board, written by kicad-cli.

:func:`export_fab` writes into ``fab/`` beside the board (or a folder you name): Gerbers and
Excellon drill files with drill maps in ``gerbers/``, zipped flat as ``<board>_gerbers.zip`` for
the board house; the BOM ``<board>_bom.csv``; the schematic PDF; optionally the pick-and-place
file ``<board>_pos.csv`` and 3D renders ``render_{top,bottom,iso}.png``. Each step is also its own
function.

The Gerber layer list comes from the board file: every copper layer it declares (inner layers
included), then mask, silkscreen, paste and the outline.
"""

from __future__ import annotations

import glob
import zipfile
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import TYPE_CHECKING

from kicad_skill.adapters.kicad_cli.checks import netlist_equivalence, schematic_netlist
from kicad_skill.adapters.kicad_cli.runner import run_kicad_cli
from kicad_skill.adapters.kicad_files.schematic_files import read_netlist
from kicad_skill.adapters.kicad_files.text_files import read_text
from kicad_skill.domain.board import copper_layers, fab_layers
from kicad_skill.domain.fab.bom import bom_csv, bom_rows

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from kicad_skill.domain.schematic.netlist import Netlist

__all__ = [
    "VIEWS",
    "FabExport",
    "FabExportError",
    "FabOptions",
    "RenderQuality",
    "RenderView",
    "export_fab",
    "export_gerbers",
    "export_positions",
    "export_schematic_pdf",
    "render_views",
    "write_bom",
    "zip_files",
]


class FabExportError(RuntimeError):
    """The fab export was refused; the message says why."""


class RenderQuality(str, Enum):
    """kicad-cli's 3D render quality. ``high`` renders are not bit-reproducible between runs."""

    BASIC = "basic"
    HIGH = "high"


@dataclass(frozen=True)
class RenderView:
    """One 3D view: its name (``render_<name>.png``), the side looked at and extra render arguments."""

    name: str
    side: str
    extra: tuple[str, ...] = ()


VIEWS = (
    RenderView("top", "top"),
    RenderView("bottom", "bottom"),
    RenderView("iso", "top", ("--rotate", "-35,0,25", "--perspective", "--zoom", "0.9")),
)


@dataclass(frozen=True)
class FabOptions:
    """What :func:`export_fab` writes besides Gerbers, drill files, BOM and schematic PDF.

    Attributes:
        positions: the pick-and-place file, through-hole parts left out (they are not placed by machine).
        renders: the 3D views of :data:`VIEWS`.
        render_quality: their quality; ``basic`` is fast, ``high`` ray-traced.
        render_size: their width and height in pixels.
    """

    positions: bool = False
    renders: bool = True
    render_quality: RenderQuality = RenderQuality.HIGH
    render_size: tuple[int, int] = (1600, 1200)


@dataclass(frozen=True)
class FabExport:
    """Every file one :func:`export_fab` run wrote.

    Attributes:
        folder: where everything went.
        gerbers: the Gerber, job, drill and drill map files, as zipped.
        gerber_zip: the zip for the board house.
        bom: the BOM, or ``None`` when the board has neither a netlist nor a schematic.
        bom_rows: how many rows the BOM has.
        schematic_pdf: the schematic PDF, or ``None`` without a schematic beside the board.
        positions: the pick-and-place file, when asked for.
        renders: the 3D renders, when asked for.
    """

    folder: Path
    gerbers: tuple[Path, ...]
    gerber_zip: Path
    bom: Path | None = None
    bom_rows: int = 0
    schematic_pdf: Path | None = None
    positions: Path | None = None
    renders: tuple[Path, ...] = field(default=())


def export_gerbers(board: Path, folder: Path) -> tuple[Path, ...]:
    """Write the board's Gerbers, Gerber job file, Excellon drill files and drill maps into ``folder``.

    Every file kicad-cli writes is named ``<board>-...``; such files a previous export left in
    ``folder`` are removed first, so a layer the board no longer has does not linger. Other files
    in ``folder`` are left alone.

    Returns:
        The files written, sorted.

    Raises:
        KicadCliError: kicad-cli is missing or failed.
        BoardFileError: the board file does not parse whole.
    """
    layers = fab_layers(copper_layers(read_text(board)))
    folder.mkdir(parents=True, exist_ok=True)
    pattern = f"{glob.escape(board.stem)}-*"
    for stale in folder.glob(pattern):
        if stale.is_file():
            stale.unlink()
    target = str(folder)
    run_kicad_cli(
        ["pcb", "export", "gerbers", "--layers", ",".join(layers), "--check-zones", "-o", target, str(board)]
    ).checked()
    drill = ["pcb", "export", "drill", "--format", "excellon", "--excellon-separate-th", "--excellon-units", "mm"]
    run_kicad_cli([*drill, "--generate-map", "--map-format", "gerberx2", "-o", target, str(board)]).checked()
    return tuple(sorted(p for p in folder.glob(pattern) if p.is_file()))


def zip_files(files: Iterable[Path], out: Path) -> Path:
    """Zip ``files`` flat (no folders) into ``out``, replacing it; returns ``out``."""
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            archive.write(path, path.name)
    return out


def write_bom(netlist: Netlist, out: Path) -> int:
    """Write the BOM of ``netlist`` as CSV to ``out``; returns its number of rows."""
    rows = bom_rows(netlist.parts.values())
    with out.open("w", newline="", encoding="utf-8") as handle:
        handle.write(bom_csv(rows))
    return len(rows)


def export_positions(board: Path, out: Path, *, include_through_hole: bool = False) -> Path:
    """Write the pick-and-place file (CSV, mm, both sides) of ``board`` to ``out``.

    Args:
        board: the ``.kicad_pcb``.
        out: the CSV to write.
        include_through_hole: also list footprints with through-hole pads; by default only
            what a placement machine places.

    Raises:
        KicadCliError: kicad-cli is missing or failed.
    """
    args = ["pcb", "export", "pos", "--format", "csv", "--units", "mm", "--side", "both"]
    if not include_through_hole:
        args.append("--exclude-fp-th")
    run_kicad_cli([*args, "-o", str(out), str(board)]).checked()
    return out


def export_schematic_pdf(schematic: Path, out: Path) -> Path:
    """Write every sheet of ``schematic`` into the PDF ``out``.

    Raises:
        KicadCliError: kicad-cli is missing or failed.
    """
    run_kicad_cli(["sch", "export", "pdf", "-o", str(out), str(schematic)]).checked()
    return out


def render_views(board: Path, folder: Path, options: FabOptions | None = None) -> tuple[Path, ...]:
    """Render ``board`` with its 3D models from each of :data:`VIEWS` into ``folder/render_<view>.png``.

    Raises:
        KicadCliError: kicad-cli is missing or failed.
    """
    opts = options if options is not None else FabOptions()
    width, height = opts.render_size
    out: list[Path] = []
    for view in VIEWS:
        png = folder / f"render_{view.name}.png"
        args = ["pcb", "render", "--side", view.side, "--quality", opts.render_quality.value]
        size = ["--width", str(width), "--height", str(height)]
        run_kicad_cli([*args, *size, *view.extra, "-o", str(png), str(board)]).checked()
        out.append(png)
    return tuple(out)


def _bom_source(board: Path, netlist: Path | None) -> Netlist | None:
    schematic = board.with_suffix(".kicad_sch")
    has_schematic = schematic.is_file()
    if netlist is None:
        return schematic_netlist(schematic) if has_schematic else None
    if has_schematic:
        diff = netlist_equivalence(schematic, netlist)
        if not diff.matches:
            raise FabExportError(
                f"{schematic.name} does not match {netlist.name}: {len(diff.only_in_a)} net(s) only in the "
                f"netlist, {len(diff.only_in_b)} only in the schematic"
            )
    return read_netlist(netlist)


def export_fab(
    board: Path, *, folder: Path | None = None, netlist: Path | None = None, options: FabOptions | None = None
) -> FabExport:
    """Write the board house's files and the documentation for ``board``.

    Args:
        board: the ``.kicad_pcb``; ``<board>.kicad_sch`` beside it is used when it exists.
        folder: where to write; by default ``fab/`` beside the board.
        netlist: the netlist the board was built from. The BOM comes from it, and a schematic
            beside the board must join exactly its pins. Without it the BOM comes from the
            schematic's own netlist.
        options: what to write besides Gerbers, drill files, BOM and schematic PDF.

    Raises:
        FabExportError: the schematic does not join the pins ``netlist`` joins; nothing is written.
        KicadCliError: kicad-cli is missing or failed.
        BoardFileError: the board file does not parse whole.
    """
    opts = options if options is not None else FabOptions()
    out = folder if folder is not None else board.parent / "fab"
    parts = _bom_source(board, netlist)
    out.mkdir(parents=True, exist_ok=True)
    gerbers = export_gerbers(board, out / "gerbers")
    result = FabExport(folder=out, gerbers=gerbers, gerber_zip=zip_files(gerbers, out / f"{board.stem}_gerbers.zip"))
    if parts is not None:
        bom = out / f"{board.stem}_bom.csv"
        result = replace(result, bom=bom, bom_rows=write_bom(parts, bom))
    schematic = board.with_suffix(".kicad_sch")
    if schematic.is_file():
        result = replace(result, schematic_pdf=export_schematic_pdf(schematic, out / f"{board.stem}_schematic.pdf"))
    if opts.positions:
        result = replace(result, positions=export_positions(board, out / f"{board.stem}_pos.csv"))
    if opts.renders:
        result = replace(result, renders=render_views(board, out, opts))
    return result
