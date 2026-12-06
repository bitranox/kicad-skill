"""Every open problem of a routed board as one list: what is wrong, where, and which parts and pads it names.

The list is what an LLM (or a person) reads before proposing moves, and the count the arms test compares, so a
problem appears once: an unconnected item at a ground pad the pour cut off is that pad's problem, not a second one.
DRC items are named by position (a pad's centre), never by KiCad's description text, which is localised.
"""

from __future__ import annotations

from role_fixtures import board, pad, part

from kicad_skill.domain.check.report import DrcReport, Position, ReportItem, Severity, Violation
from kicad_skill.domain.finding import Finding
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.problems import GroundGaps, board_problems

U1 = part("U1", 20, 10, pad("8", -1.5, 0, "VCC"), pad("4", 1.5, 0, "GND"))
J5 = part("J5", 40, 30, pad("3", 0, 0, "ADC_SCK"), pad("1", 2, 0, "GND"))
R1 = part("R1", 10, 30, pad("1", -1, 0, "A"), pad("2", 1, 0, "GND"))
GEO = read_board(board(U1, J5, R1))
NONE = GroundGaps(cut_off=(), outside_pour=())


def _item(x: float, y: float, text: str = "") -> ReportItem:
    return ReportItem(uuid="u", description=text, pos=Position(x=x, y=y))


def _unconnected(*items: ReportItem) -> Violation:
    return Violation(type="unconnected_items", severity=Severity.ERROR, description="Missing connection", items=items)


def test_a_ground_pad_the_pour_cut_off_is_named_with_its_place() -> None:
    found = board_problems(GEO, DrcReport(), findings=(), ground=GroundGaps(cut_off=(("U1", "4"),), outside_pour=()))
    assert [(p.source, p.kind, p.severity, p.at, p.items) for p in found] == [
        ("ground", "cut-off-ground-pad", "error", (21.5, 10.0), ("U1", "U1.4"))
    ]


def test_the_unconnected_item_at_a_cut_off_pad_is_folded_into_that_pad_problem() -> None:
    report = DrcReport(unconnected_items=(_unconnected(_item(21.5, 10, "Pad 4"), _item(25, 25, "Zone")),))
    found = board_problems(GEO, report, findings=(), ground=GroundGaps(cut_off=(("U1", "4"),), outside_pour=()))
    assert [p.kind for p in found] == ["cut-off-ground-pad"]


def test_an_unconnected_signal_pad_is_named_by_its_position_not_its_text() -> None:
    report = DrcReport(unconnected_items=(_unconnected(_item(40, 30, "Pastille 3 de J5"), _item(66.2, 11.6, "Piste")),))
    (found,) = board_problems(GEO, report, findings=(), ground=NONE)
    assert (found.source, found.kind, found.severity, found.at, found.items) == (
        "drc",
        "unconnected",
        "error",
        (40.0, 30.0),
        ("J5", "J5.3"),
    )
    assert "Pastille 3 de J5" in found.message


def test_drc_violations_keep_their_type_and_severity_and_excluded_ones_are_dropped() -> None:
    report = DrcReport(
        violations=(
            Violation(type="clearance", severity=Severity.ERROR, description="Clearance", items=(_item(5, 5),)),
            Violation(type="silk_overlap", severity=Severity.WARNING, items=(_item(41, 30),)),
            Violation(type="clearance", severity=Severity.EXCLUSION, items=(_item(6, 6),)),
        )
    )
    found = board_problems(GEO, report, findings=(), ground=NONE)
    assert [(p.kind, p.severity, p.at, p.items) for p in found] == [
        ("clearance", "error", (5.0, 5.0), ()),
        ("silk_overlap", "warning", (41.0, 30.0), ("J5",)),
    ]


def test_a_part_outside_its_pour_is_a_warning_at_the_part() -> None:
    (found,) = board_problems(GEO, DrcReport(), findings=(), ground=GroundGaps(cut_off=(), outside_pour=("R1",)))
    assert (found.source, found.kind, found.severity, found.at, found.items) == (
        "ground",
        "outside-pour",
        "warning",
        (10.0, 30.0),
        ("R1",),
    )


def test_lint_findings_pass_through_and_the_list_runs_errors_then_warnings_then_info() -> None:
    findings = (
        Finding("decoupling-distance", "info", "C3 far", at=(1.0, 2.0), items=("C3",)),
        Finding("courtyard-overlap", "error", "U1 on J5", at=(3.0, 4.0), items=("U1", "J5")),
    )
    ground = GroundGaps(cut_off=(), outside_pour=("R1",))
    found = board_problems(GEO, DrcReport(), findings=findings, ground=ground)
    assert [(p.source, p.kind, p.severity) for p in found] == [
        ("lint", "courtyard-overlap", "error"),
        ("ground", "outside-pour", "warning"),
        ("lint", "decoupling-distance", "info"),
    ]


def test_a_problem_stands_at_the_item_that_names_a_part_not_at_the_board_outline_corner() -> None:
    """KiCad lists the outline rectangle first, at its start corner; the silk item inside R1's courtyard is the spot."""
    edge = Violation(type="silk_edge_clearance", severity=Severity.WARNING, items=(_item(0, 0), _item(10.5, 30.5)))
    (found,) = board_problems(GEO, DrcReport(violations=(edge,)), findings=(), ground=NONE)
    assert (found.at, found.items) == ((10.5, 30.5), ("R1",))


def test_a_violation_kicad_reports_twice_is_one_problem() -> None:
    twice = Violation(type="silk_overlap", severity=Severity.WARNING, items=(_item(41, 30), _item(40, 30)))
    found = board_problems(GEO, DrcReport(violations=(twice, twice)), findings=(), ground=NONE)
    assert [(p.kind, p.items) for p in found] == [("silk_overlap", ("J5", "J5.3"))]
