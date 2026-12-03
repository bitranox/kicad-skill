"""KiCad's ERC and DRC reports (kicad-cli ``--format json``) as typed results.

kicad-cli writes violation descriptions in the user's KiCad language, so nothing here reads
them for meaning: a violation is identified by its ``type`` key (``courtyards_overlap``,
``pin_not_connected``), which KiCad never translates, and an item by its ``uuid``.

The shapes follow KiCad's published schemas (``https://schemas.kicad.org/erc.v1.json`` and
``drc.v1.json``) as KiCad 10 writes them. Fields this package does not use are ignored, so a
later KiCad adding a field still parses; a severity this module does not know is refused rather
than counted under the wrong name.
"""

from __future__ import annotations

from collections import Counter
from enum import Enum
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field, ValidationError

if TYPE_CHECKING:
    from collections.abc import Iterable

__all__ = [
    "CheckReport",
    "DrcReport",
    "ErcReport",
    "ErcSheet",
    "ParityStatus",
    "Position",
    "ReportError",
    "ReportItem",
    "Severity",
    "Violation",
    "parse_drc_report",
    "parse_erc_report",
    "severity_counts",
]


class Severity(str, Enum):
    """How KiCad rates a violation (the JSON ``severity`` value)."""

    ERROR = "error"
    WARNING = "warning"
    INFO = "info"
    EXCLUSION = "exclusion"
    IGNORE = "ignore"
    DEBUG = "debug"


class ParityStatus(str, Enum):
    """Whether a DRC compared the board with its schematic.

    kicad-cli reports no parity problems, and exits 0, both when the board matches its schematic
    and when there was no schematic to compare with, so the caller records which case it was.
    """

    CHECKED = "checked"
    NO_SCHEMATIC = "no_schematic"
    NOT_REQUESTED = "not_requested"


class ReportError(ValueError):
    """kicad-cli's report is not the JSON shape this module reads; the message says where."""


class Position(BaseModel, frozen=True):
    """Where an item sits, in the report's ``coordinate_units`` (mm unless asked otherwise)."""

    x: float
    y: float


class ReportItem(BaseModel, frozen=True):
    """One object a violation names: its KiCad UUID, position and (localised) description."""

    uuid: str
    description: str = ""
    pos: Position | None = None


class Violation(BaseModel, frozen=True):
    """One problem KiCad found.

    Attributes:
        type: KiCad's untranslated key for the check, such as ``clearance``.
        severity: how KiCad rates it.
        description: KiCad's text, in the user's language; for people, not for matching.
        items: the objects involved, each with its UUID.
    """

    type: str
    severity: Severity
    description: str = ""
    items: tuple[ReportItem, ...] = ()


def severity_counts(violations: Iterable[Violation]) -> dict[Severity, int]:
    """How many of ``violations`` there are per severity; every severity is present, zero or not.

    Example:
        >>> found = [Violation(type="clearance", severity=Severity.ERROR)] * 2
        >>> counts = severity_counts(found)
        >>> counts[Severity.ERROR], counts[Severity.WARNING]
        (2, 0)
    """
    counted = Counter(v.severity for v in violations)
    return {severity: counted[severity] for severity in Severity}


class CheckReport(BaseModel, frozen=True):
    """What every kicad-cli check report carries, whatever it checked."""

    source: str = ""
    kicad_version: str = ""
    coordinate_units: str = "mm"

    def all_violations(self) -> tuple[Violation, ...]:
        """Every violation the report holds; the subclasses say where they come from."""
        return ()

    def counts(self) -> dict[Severity, int]:
        """How many violations there are per severity (all of them, every severity present)."""
        return severity_counts(self.all_violations())

    def of_type(self, kind: str) -> tuple[Violation, ...]:
        """The violations whose ``type`` key is ``kind``."""
        return tuple(v for v in self.all_violations() if v.type == kind)

    @property
    def errors(self) -> int:
        """How many violations are rated ``error``."""
        return self.counts()[Severity.ERROR]

    @property
    def warnings(self) -> int:
        """How many violations are rated ``warning``."""
        return self.counts()[Severity.WARNING]


class ErcSheet(BaseModel, frozen=True):
    """The violations KiCad found on one sheet of the hierarchy (``path`` such as ``/power/``)."""

    path: str
    uuid_path: str = ""
    violations: tuple[Violation, ...] = ()


class ErcReport(CheckReport, frozen=True):
    """An ERC report: violations per sheet."""

    sheets: tuple[ErcSheet, ...] = ()

    def all_violations(self) -> tuple[Violation, ...]:
        """The violations of every sheet, in sheet order."""
        return tuple(v for sheet in self.sheets for v in sheet.violations)


class DrcReport(CheckReport, frozen=True):
    """A DRC report: rule violations, unconnected items and schematic parity problems.

    Attributes:
        parity: whether the board was compared with its schematic; set by the caller that ran
            kicad-cli, because the JSON alone cannot tell "no problems" from "not compared".
    """

    violations: tuple[Violation, ...] = ()
    unconnected_items: tuple[Violation, ...] = ()
    schematic_parity: tuple[Violation, ...] = ()
    parity: ParityStatus = Field(default=ParityStatus.NOT_REQUESTED, exclude=True)

    def all_violations(self) -> tuple[Violation, ...]:
        """Rule violations, then unconnected items, then schematic parity problems."""
        return (*self.violations, *self.unconnected_items, *self.schematic_parity)


def _problems(error: ValidationError) -> str:
    return "; ".join(f"{'.'.join(str(p) for p in e['loc']) or '<root>'}: {e['msg']}" for e in error.errors())


def parse_erc_report(text: str) -> ErcReport:
    """The ERC report in ``text`` (``kicad-cli sch erc --format json``).

    Raises:
        ReportError: the text is not an ERC report of the known shape; one line per problem.
    """
    try:
        return ErcReport.model_validate_json(text)
    except ValidationError as error:
        raise ReportError(f"not a KiCad ERC report: {_problems(error)}") from None


def parse_drc_report(text: str, *, parity: ParityStatus = ParityStatus.NOT_REQUESTED) -> DrcReport:
    """The DRC report in ``text`` (``kicad-cli pcb drc --format json``).

    Args:
        text: the JSON kicad-cli wrote.
        parity: whether that run compared the board with its schematic.

    Raises:
        ReportError: the text is not a DRC report of the known shape; one line per problem.
    """
    try:
        report = DrcReport.model_validate_json(text)
    except ValidationError as error:
        raise ReportError(f"not a KiCad DRC report: {_problems(error)}") from None
    return report.model_copy(update={"parity": parity})
