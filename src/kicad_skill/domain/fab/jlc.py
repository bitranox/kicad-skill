# Conversion adapted from kicad-claude-skills jlc_assembly.py (Unlicense), see THIRD_PARTY_NOTICES.md
"""JLCPCB's assembly files from kicad-cli's per-symbol BOM and its position file.

Input:

* the BOM kicad-cli writes with ``sch export bom --group-by ''`` and the fields in
  :data:`BOM_FIELDS` (one row per symbol, labelled as :data:`BOM_LABELS`). kicad-cli already
  leaves out symbols marked "exclude from BOM"; the flag columns are read anyway, so a BOM
  written another way cannot slip such a part in. A flag column holds KiCad's own text in the
  user's language ("DNP" in English, a translation otherwise), so any non-empty value means the
  flag is set.
* the position file of ``pcb export pos --format csv --units mm --side both``.

Output: JLC's BOM (Comment, Designator, Footprint, LCSC Part #, Quantity) and CPL (Designator,
Mid X, Mid Y, Layer, Rotation) for the fitted parts only, references in natural order, and the
parts a person has to look at: no LCSC number, fitted but without a position (not on the board,
or excluded from position files), on the board but not assembled.

Rotations are KiCad's: check JLC's placement preview for pin 1 of QFNs, SOT-23s, diodes and LEDs.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass

from kicad_skill.domain.fab.refs import natural_key

__all__ = [
    "BOM_FIELDS",
    "BOM_LABELS",
    "CPL_HEADER",
    "JLC_BOM_HEADER",
    "JlcAssembly",
    "JlcBomLine",
    "JlcInputError",
    "JlcPlacement",
    "jlc_assembly",
    "jlc_bom_csv",
    "jlc_cpl_csv",
]

#: The fields asked of ``kicad-cli sch export bom --fields`` (``{lcsc}`` is the symbol field holding
#: the LCSC part number), and the column labels given with ``--labels``.
BOM_FIELDS = "Reference,Value,Footprint,{lcsc},${{DNP}},${{EXCLUDE_FROM_BOM}}"
BOM_LABELS = "Ref,Value,Footprint,LCSC,DNP,ExcludeFromBom"

JLC_BOM_HEADER = ("Comment", "Designator", "Footprint", "LCSC Part #", "Quantity")
CPL_HEADER = ("Designator", "Mid X", "Mid Y", "Layer", "Rotation")

_BOM_COLUMNS = tuple(BOM_LABELS.split(","))
_POS_COLUMNS = ("Ref", "PosX", "PosY", "Rot", "Side")
_BYTE_ORDER_MARK = chr(0xFEFF)  # a CSV saved by a spreadsheet may start with one


class JlcInputError(ValueError):
    """A BOM or position file lacks a column the conversion needs; the message names them."""


@dataclass(frozen=True)
class JlcBomLine:
    """One line of JLC's BOM: identical fitted parts with one LCSC number."""

    comment: str
    designators: tuple[str, ...]
    footprint: str
    lcsc: str

    @property
    def quantity(self) -> int:
        """How many parts the line stands for."""
        return len(self.designators)


@dataclass(frozen=True)
class JlcPlacement:
    """One line of JLC's CPL: where a fitted part sits, numbers as KiCad wrote them (mm)."""

    designator: str
    mid_x: str
    mid_y: str
    layer: str
    rotation: str


@dataclass(frozen=True)
class JlcAssembly:
    """The JLC BOM and CPL for the fitted parts, and the parts to check by hand.

    Attributes:
        bom: one line per value, footprint and LCSC number.
        placements: one line per fitted part that has a position, in natural order.
        no_lcsc: fitted parts without an LCSC number; JLC cannot source them.
        missing_position: fitted parts with no line in the position file: not on the board, or
            excluded from position files (mounting holes usually are); JLC cannot place them.
        not_assembled: parts on the board that are not fitted (DNP, excluded from the BOM, or
            with no symbol).
    """

    bom: tuple[JlcBomLine, ...]
    placements: tuple[JlcPlacement, ...]
    no_lcsc: tuple[str, ...]
    missing_position: tuple[str, ...]
    not_assembled: tuple[str, ...]

    @property
    def parts(self) -> int:
        """How many fitted parts the BOM holds."""
        return sum(line.quantity for line in self.bom)


@dataclass(frozen=True)
class _Fitted:
    ref: str
    value: str
    footprint: str
    lcsc: str


def _rows(text: str, needed: tuple[str, ...], what: str) -> list[dict[str, str]]:
    reader = csv.DictReader(io.StringIO(text.removeprefix(_BYTE_ORDER_MARK)))
    missing = [column for column in needed if column not in (reader.fieldnames or ())]
    if missing:
        raise JlcInputError(f"the {what} has no column {', '.join(missing)} (found: {reader.fieldnames})")
    return list(reader)


def _fitted(bom_text: str) -> list[_Fitted]:
    seen: set[str] = set()
    fitted: list[_Fitted] = []
    for row in _rows(bom_text, _BOM_COLUMNS, "BOM"):
        ref = row["Ref"]
        if row["DNP"] or row["ExcludeFromBom"] or ref in seen:
            continue
        seen.add(ref)
        footprint = row["Footprint"].split(":")[-1]
        fitted.append(_Fitted(ref=ref, value=row["Value"], footprint=footprint, lcsc=row["LCSC"].strip()))
    return sorted(fitted, key=lambda part: natural_key(part.ref))


def _bom_lines(fitted: list[_Fitted]) -> tuple[JlcBomLine, ...]:
    groups: dict[tuple[str, str, str], list[str]] = {}
    for part in fitted:
        groups.setdefault((part.value, part.footprint, part.lcsc), []).append(part.ref)
    return tuple(
        JlcBomLine(comment=value, designators=tuple(refs), footprint=footprint, lcsc=lcsc)
        for (value, footprint, lcsc), refs in groups.items()
    )


def _placement(ref: str, row: dict[str, str]) -> JlcPlacement:
    return JlcPlacement(
        designator=ref,
        mid_x=f"{row['PosX']}mm",
        mid_y=f"{row['PosY']}mm",
        layer=row["Side"].capitalize(),
        rotation=row["Rot"],
    )


def jlc_assembly(bom_text: str, pos_text: str) -> JlcAssembly:
    """JLC's BOM and CPL from kicad-cli's per-symbol BOM text and position file text.

    Raises:
        JlcInputError: a column the conversion reads is missing from either file.
    """
    fitted = _fitted(bom_text)
    positions = {row["Ref"]: row for row in _rows(pos_text, _POS_COLUMNS, "position file")}
    fitted_refs = {part.ref for part in fitted}
    return JlcAssembly(
        bom=_bom_lines(fitted),
        placements=tuple(_placement(p.ref, positions[p.ref]) for p in fitted if p.ref in positions),
        no_lcsc=tuple(p.ref for p in fitted if not p.lcsc),
        missing_position=tuple(p.ref for p in fitted if p.ref not in positions),
        not_assembled=tuple(sorted((ref for ref in positions if ref not in fitted_refs), key=natural_key)),
    )


def _csv(header: tuple[str, ...], rows: list[list[str]]) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(header)
    writer.writerows(rows)
    return out.getvalue()


def jlc_bom_csv(assembly: JlcAssembly) -> str:
    """JLC's BOM file as CSV text (CRLF line ends; write it with ``newline=""``)."""
    rows = [[b.comment, ",".join(b.designators), b.footprint, b.lcsc, str(b.quantity)] for b in assembly.bom]
    return _csv(JLC_BOM_HEADER, rows)


def jlc_cpl_csv(assembly: JlcAssembly) -> str:
    """JLC's CPL (placement) file as CSV text (CRLF line ends; write it with ``newline=""``)."""
    rows = [[p.designator, p.mid_x, p.mid_y, p.layer, p.rotation] for p in assembly.placements]
    return _csv(CPL_HEADER, rows)
