"""Courtyard collisions are named by reference, matched to footprints by UUID only."""

from __future__ import annotations

from kicad_reports import COURTYARD_DRC_JSON

from kicad_skill.check import (
    COURTYARDS_OVERLAP,
    DrcReport,
    RefPair,
    ReportItem,
    Severity,
    Violation,
    courtyard_report,
    parse_drc_report,
)

ONE = "00000000-0000-0000-0000-000000000001"
TWO = "00000000-0000-0000-0000-000000000002"


def _overlap(*uuids: str) -> Violation:
    return Violation(type=COURTYARDS_OVERLAP, severity=Severity.ERROR, items=tuple(ReportItem(uuid=u) for u in uuids))


def test_a_captured_overlap_is_named_by_reference_and_other_violations_ignored() -> None:
    report = courtyard_report(parse_drc_report(COURTYARD_DRC_JSON), {ONE: "R2", TWO: "R1"})
    assert report.pairs == (RefPair("R1", "R2"),)
    assert report.unresolved == ()
    assert not report.clear


def test_each_pair_is_reported_once_and_pairs_are_sorted() -> None:
    found = (_overlap("b", "a"), _overlap("a", "b"), _overlap("c", "a"))
    report = courtyard_report(DrcReport(violations=found), {"a": "R1", "b": "C1", "c": "U1"})
    assert report.pairs == (RefPair("C1", "R1"), RefPair("R1", "U1"))


def test_an_overlap_naming_no_footprint_of_the_board_is_kept_as_unresolved() -> None:
    odd = (_overlap("a", "zone-uuid"), _overlap("a"), _overlap("a", "b", "zone-uuid"))
    report = courtyard_report(DrcReport(violations=odd), {"a": "R1", "b": "R2"})
    assert report.pairs == ()
    assert report.unresolved == odd


def test_no_overlap_is_clear() -> None:
    assert courtyard_report(DrcReport(), {}).clear
