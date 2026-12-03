"""Which parts' courtyards collide, read from KiCad's own DRC.

The DRC report describes its items in the user's KiCad language, so items are matched to
footprints by UUID (the map :func:`kicad_skill.domain.board.footprint_references` builds),
never by their description text.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

    from kicad_skill.domain.check.report import DrcReport, Violation

__all__ = ["COURTYARDS_OVERLAP", "CourtyardReport", "RefPair", "courtyard_report"]

#: KiCad's untranslated DRC key for two courtyards overlapping.
COURTYARDS_OVERLAP = "courtyards_overlap"

_PAIR = 2  # an overlap names exactly the two footprints involved


@dataclass(frozen=True, order=True)
class RefPair:
    """Two parts whose courtyards overlap, ``first`` before ``second`` alphabetically."""

    first: str
    second: str


@dataclass(frozen=True)
class CourtyardReport:
    """The colliding pairs, and every overlap whose items could not both be named.

    Attributes:
        pairs: each pair once, sorted.
        unresolved: overlap violations naming an item that is no footprint of the board (or not
            exactly two footprints); kept so that nothing the DRC found goes unreported.
    """

    pairs: tuple[RefPair, ...]
    unresolved: tuple[Violation, ...]

    @property
    def clear(self) -> bool:
        """True when no courtyards overlap at all."""
        return not (self.pairs or self.unresolved)


def _pair(violation: Violation, refs: Mapping[str, str]) -> RefPair | None:
    named = sorted(refs[item.uuid] for item in violation.items if item.uuid in refs)
    if len(named) != len(violation.items) or len(named) != _PAIR:
        return None
    return RefPair(named[0], named[1])


def courtyard_report(report: DrcReport, refs: Mapping[str, str]) -> CourtyardReport:
    """The courtyard collisions in ``report``, named by reference through ``refs`` (UUID -> reference).

    Example:
        >>> from kicad_skill.domain.check.report import DrcReport, ReportItem, Severity, Violation
        >>> hit = Violation(type="courtyards_overlap", severity=Severity.ERROR,
        ...                 items=(ReportItem(uuid="b"), ReportItem(uuid="a")))
        >>> courtyard_report(DrcReport(violations=(hit,)), {"a": "R1", "b": "R2"}).pairs
        (RefPair(first='R1', second='R2'),)
    """
    pairs: set[RefPair] = set()
    unresolved: list[Violation] = []
    for violation in report.of_type(COURTYARDS_OVERLAP):
        pair = _pair(violation, refs)
        if pair is None:
            unresolved.append(violation)
        else:
            pairs.add(pair)
    return CourtyardReport(pairs=tuple(sorted(pairs)), unresolved=tuple(unresolved))
