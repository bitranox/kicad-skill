"""JLCPCB's assembly files (BOM and CPL) for one board, from kicad-cli's BOM and position exports."""

from __future__ import annotations

import tempfile
from dataclasses import dataclass
from pathlib import Path

from kicad_skill.adapters.kicad_cli.runner import run_kicad_cli
from kicad_skill.adapters.kicad_files.text_files import read_text
from kicad_skill.domain.fab.jlc import BOM_FIELDS, BOM_LABELS, JlcAssembly, jlc_assembly, jlc_bom_csv, jlc_cpl_csv

__all__ = ["JlcExport", "export_jlc_assembly"]


@dataclass(frozen=True)
class JlcExport:
    """The two files written and what went into them.

    Attributes:
        bom: ``<board>_BOM_JLC.csv``.
        cpl: ``<board>_CPL_JLC.csv``.
        assembly: the lines written and the parts to check by hand.
    """

    bom: Path
    cpl: Path
    assembly: JlcAssembly


def _write(path: Path, text: str) -> Path:
    with path.open("w", newline="", encoding="utf-8") as handle:
        handle.write(text)
    return path


def export_jlc_assembly(
    board: Path, *, schematic: Path | None = None, folder: Path | None = None, lcsc_field: str = "LCSC"
) -> JlcExport:
    """Write JLC's BOM and CPL for the fitted parts of ``board`` into ``folder``.

    Args:
        board: the ``.kicad_pcb``.
        schematic: the root schematic; by default ``<board>.kicad_sch`` beside the board.
        folder: where to write; by default ``fab/`` beside the board.
        lcsc_field: the symbol field holding the LCSC part number.

    Raises:
        KicadCliError: kicad-cli is missing or failed.
        JlcInputError: kicad-cli's BOM or position file lacks a column the conversion reads.
    """
    sch = schematic if schematic is not None else board.with_suffix(".kicad_sch")
    out = folder if folder is not None else board.parent / "fab"
    with tempfile.TemporaryDirectory(prefix="kicad_skill_jlc_") as tmp:
        bom_in, pos_in = Path(tmp) / "bom.csv", Path(tmp) / "pos.csv"
        fields = BOM_FIELDS.format(lcsc=lcsc_field)
        bom_args = ["sch", "export", "bom", "--fields", fields, "--labels", BOM_LABELS, "--group-by", ""]
        run_kicad_cli([*bom_args, "-o", str(bom_in), str(sch)]).checked()
        pos_args = ["pcb", "export", "pos", "--format", "csv", "--units", "mm", "--side", "both"]
        run_kicad_cli([*pos_args, "-o", str(pos_in), str(board)]).checked()
        assembly = jlc_assembly(read_text(bom_in), read_text(pos_in))
    out.mkdir(parents=True, exist_ok=True)
    return JlcExport(
        bom=_write(out / f"{board.stem}_BOM_JLC.csv", jlc_bom_csv(assembly)),
        cpl=_write(out / f"{board.stem}_CPL_JLC.csv", jlc_cpl_csv(assembly)),
        assembly=assembly,
    )
