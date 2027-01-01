"""What every operation returns: a yes/no answer, typed data, and what it skipped.

The CLI prints an :class:`Outcome` as its ``--json`` envelope and the MCP server returns the same
envelope, so a caller reads one shape whatever the transport. Paths are written as strings in
the form the operation used (resolved, absolute).
"""

from __future__ import annotations

import time
from enum import Enum
from typing import TYPE_CHECKING

from pydantic import BaseModel, JsonValue, SerializeAsAny

from kicad_skill.domain.check.report import DrcReport, ErcReport, ParityStatus, Severity
from kicad_skill.domain.write_guard import Verdict

if TYPE_CHECKING:
    from kicad_skill.domain.check.connectivity import ConnectivityDiff, PinGroup
    from kicad_skill.domain.write_guard import ChangeSummary, Decision

#: The environment variable naming a file the CLI appends every command's :meth:`Outcome.envelope` to, one per
#: line (:mod:`kicad_skill.adapters.cli.output`); unset or empty, none is written.
JOURNAL_VARIABLE = "KICAD_SKILL_JOURNAL"

__all__ = [
    "JOURNAL_VARIABLE",
    "Answer",
    "BomData",
    "CheckData",
    "DrcData",
    "ErcData",
    "FabData",
    "JlcData",
    "JobsetData",
    "LockData",
    "NetlistExportData",
    "NetlistSameData",
    "Outcome",
    "RefusedData",
    "SchematicCheckData",
    "Skipped",
    "VersionData",
    "WriteData",
    "groups_out",
    "seconds_since",
    "write_data",
]


class Answer(str, Enum):
    """The operation's answer: ``yes`` (clean, same, written) or ``no`` (violations, differs, refused)."""

    YES = "yes"
    NO = "no"


class Skipped(BaseModel, frozen=True):
    """A check that applied but was not run, and why."""

    what: str
    reason: str


class LockData(BaseModel, frozen=True):
    """A KiCad lock that refused a write; owner fields are ``None`` for an unreadable lock."""

    path: str
    hostname: str | None = None
    username: str | None = None


class WriteData(BaseModel, frozen=True):
    """One design-file write: the guard's verdict and, when written, what changed."""

    path: str
    verdict: Verdict
    reason: str
    backup: str | None = None
    locks: tuple[LockData, ...] = ()
    bytes_before: int | None = None
    bytes_after: int | None = None
    lines_added: int | None = None
    lines_removed: int | None = None
    created: bool | None = None

    @property
    def written(self) -> bool:
        """Whether the guard let the file be written; a refused write is reported in the same shape."""
        return self.verdict in (Verdict.ALLOW, Verdict.ALLOW_WITH_BACKUP)


def write_data(decision: Decision, summary: ChangeSummary | None = None) -> WriteData:
    """The guard's ``decision`` and the ``summary`` of the write it allowed, as reported data."""
    locks = tuple(
        LockData(
            path=str(lock.path),
            hostname=lock.owner.hostname if lock.owner else None,
            username=lock.owner.username if lock.owner else None,
        )
        for lock in decision.locks
    )
    base = WriteData(
        path=str(decision.target),
        verdict=decision.verdict,
        reason=decision.reason,
        backup=str(decision.backup) if decision.backup else None,
        locks=locks,
    )
    if summary is None:
        return base
    return base.model_copy(
        update={
            "bytes_before": summary.bytes_before,
            "bytes_after": summary.bytes_after,
            "lines_added": summary.lines_added,
            "lines_removed": summary.lines_removed,
            "created": summary.created,
        }
    )


class RefusedData(BaseModel, frozen=True):
    """A write the guard refused, when there is nothing else to report: before anything ran, or for a quick edit.

    A command that ran the router, KiCad or the placer first keeps its report, the refused write beside it.
    """

    write: WriteData


class Outcome(BaseModel, frozen=True):
    """One finished operation: its answer, its data and what it skipped.

    Attributes:
        command: the operation's name (``erc``, ``fab export`` ...).
        answer: yes or no; an operation that could not run raises instead.
        data: the operation's own result model.
        skipped: applicable checks that were not run, each with its reason.
    """

    command: str
    answer: Answer
    data: SerializeAsAny[BaseModel]
    skipped: tuple[Skipped, ...] = ()

    def envelope(self) -> dict[str, JsonValue]:
        """The JSON envelope ``{ok, command, answer, data, skipped}`` the CLI and MCP print."""
        return {
            "ok": True,
            "command": self.command,
            "answer": self.answer.value,
            "data": self.data.model_dump(mode="json"),
            "skipped": [item.model_dump(mode="json") for item in self.skipped],
        }


class VersionData(BaseModel, frozen=True):
    """The kicad-cli in use and the version it reports."""

    kicad_cli: str
    version: str


class CheckData(BaseModel, frozen=True):
    """What every ERC or DRC result carries: counts per severity and the bar it was judged by."""

    path: str
    counts: dict[Severity, int]
    fail_on: Severity
    failing: int


class ErcData(CheckData, frozen=True):
    """An ERC run: the summary and KiCad's report."""

    report: ErcReport


class DrcData(CheckData, frozen=True):
    """A DRC run: the summary, whether the schematic was compared, KiCad's report and a refill write.

    ``not_written`` says why a refilled board was not saved: what a routed block would have lost. The report is then
    the board's as it is.
    """

    parity: ParityStatus
    report: DrcReport
    refill: WriteData | None = None
    not_written: str = ""


def groups_out(groups: frozenset[PinGroup]) -> list[list[list[str]]]:
    """Pin groups as sorted lists of ``[reference, pin]``, the groups sorted too, for stable JSON."""
    return sorted(sorted([ref, pin] for ref, pin in group) for group in groups)


class NetlistSameData(BaseModel, frozen=True):
    """Whether two netlists join the same pins.

    Attributes:
        a: the first side's path; ``a_kind`` says how it was read (``net``, ``schematic``, ``board``).
        b: the second side's path, and ``b_kind``.
        same: both join exactly the same pins.
        only_in_a: pin groups only the first side joins, each a list of ``[reference, pin]``.
        only_in_b: pin groups only the second side joins.
    """

    a: str
    a_kind: str
    b: str
    b_kind: str
    same: bool
    only_in_a: list[list[list[str]]]
    only_in_b: list[list[list[str]]]

    @classmethod
    def of(cls, *, a: tuple[str, str], b: tuple[str, str], diff: ConnectivityDiff) -> NetlistSameData:
        """The result for sides ``a`` and ``b`` (each ``(path, kind)``) and their ``diff``."""
        return cls(
            a=a[0],
            a_kind=a[1],
            b=b[0],
            b_kind=b[1],
            same=diff.matches,
            only_in_a=groups_out(diff.only_in_a),
            only_in_b=groups_out(diff.only_in_b),
        )


class NetlistExportData(BaseModel, frozen=True):
    """A netlist written from a schematic: how many parts and nets, and the write."""

    schematic: str
    parts: int
    nets: int
    write: WriteData


class SchematicCheckData(BaseModel, frozen=True):
    """Every check that applies to a schematic: ERC, and the netlist and board comparisons."""

    erc: ErcData
    netlist: NetlistSameData | None = None
    board: NetlistSameData | None = None


class BomData(BaseModel, frozen=True):
    """A BOM written from a schematic or netlist: its rows and the write."""

    source: str
    rows: int
    write: WriteData


class FabData(BaseModel, frozen=True):
    """Every file one fab export wrote."""

    folder: str
    gerbers: list[str]
    gerber_zip: str
    bom: str | None
    bom_rows: int
    schematic_pdf: str | None
    positions: str | None
    renders: list[str]


class JlcData(BaseModel, frozen=True):
    """JLC's assembly files and the parts a person must check."""

    bom: str
    cpl: str
    parts: int
    placements: int
    no_lcsc: list[str]
    missing_position: list[str]
    not_assembled: list[str]


class JobsetData(BaseModel, frozen=True):
    """A jobset run: what it does beyond outputs, kicad-cli's exit code and output, a board write."""

    project: str
    jobset: str
    job_types: list[str]
    runs_commands: bool
    returncode: int | None
    log: str
    board_write: WriteData | None = None


def seconds_since(started: float) -> float:
    """Seconds since ``started`` (a :func:`time.monotonic` reading), to a tenth, as every report gives them."""
    return round(time.monotonic() - started, 1)
