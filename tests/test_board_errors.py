"""Comparing the DRC of two boards: by type, and by the items an error lies between."""

from __future__ import annotations

import pytest
from test_pcb_ground_lattice import drawn, zone
from test_pcb_screw_rings import segment, via

from kicad_skill.adapters.operations.board_errors import CheckedBoard, drc_loss, other_errors
from kicad_skill.adapters.operations.routing_results import DrcSummary
from kicad_skill.domain.check.report import DrcReport, ReportItem, Severity, Violation

FILL = '(filled_polygon (layer "F.Cu") (pts (xy 0 0) (xy 5 0) (xy 5 {})))'
POUR = zone("GND", [(0, 0), (9, 0), (9, 9)]).replace("(zone ", '(zone (uuid "z") ', 1)


def summary(unconnected: int = 0, **errors: int) -> DrcSummary:
    return DrcSummary(unconnected=unconnected, errors=sum(errors.values()), warnings=0, errors_by_type=errors)


def board(*items: str, between: tuple[str, ...] = (), severity: Severity = Severity.ERROR) -> CheckedBoard:
    """A board of ``items``, and one clearance violation between those of these UUIDs."""
    named = tuple(ReportItem(uuid=one, description=f"item {one}") for one in between)
    found = (Violation(type="clearance", severity=severity, items=named),) if between else ()
    return CheckedBoard(drawn(*items), DrcReport(violations=found))


@pytest.mark.parametrize(
    ("after", "says"),
    [
        (
            summary(shorting_items=1),
            "0 unconnected and 1 errors, the board had 0 and 3 (1 shorting_items errors, the board had 0)",
        ),
        (summary(1), "1 unconnected and 0 errors, the board had 0 and 3"),
        (summary(clearance=2), ""),
        (summary(clearance=3), ""),
    ],
    ids=["another-type", "open", "fewer", "as-many"],
)
def test_fewer_errors_of_one_type_make_up_for_none_of_another(after: DrcSummary, says: str) -> None:
    assert drc_loss(summary(clearance=3), after) == says


def test_an_error_of_the_same_type_between_other_items_is_named() -> None:
    old = segment("SIG", (20, 20), (30, 20), "s1")
    new = segment("SIG", (20, 25), (30, 25), "s2")
    free = via((10, 10), "GND", "v")
    before = board(old, free, between=("s1", "v"))
    assert other_errors(before, board(new, free, between=("s2", "v"))) == ["item s2 and item v (clearance)"]


def test_an_error_between_the_same_items_is_not_named_whatever_their_ids() -> None:
    before = board(segment("SIG", (20, 20), (30, 20), "s1"), via((10, 10), "GND", "v"), between=("s1", "v"))
    after = board(segment("SIG", (20, 20), (30, 20), "s9"), via((10, 10), "GND", "w"), between=("w", "s9"))
    assert other_errors(before, after) == []


def test_a_zone_filled_otherwise_is_the_same_zone() -> None:
    before, after = (
        board(POUR[:-1] + FILL.format(corner) + ")", via((10, 10), "GND", "v"), between=("z", "v")) for corner in (5, 6)
    )
    assert other_errors(before, after) == []


def test_a_warning_is_no_error() -> None:
    free = via((10, 10), "GND", "v")
    assert other_errors(board(free), board(free, between=("v",), severity=Severity.WARNING)) == []
