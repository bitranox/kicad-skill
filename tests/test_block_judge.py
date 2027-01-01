"""What decides whether a routed block may stay: DRC reports, open nets, leaving nets and cut-off ground pads."""

from __future__ import annotations

import pytest
from role_fixtures import board, filled, pad, part

from kicad_skill.domain.check.report import DrcReport, Position, ReportItem, Severity, Violation
from kicad_skill.domain.pcb.block_judge import (
    GroundCopper,
    GroundFault,
    GroundFaultKind,
    NetJoints,
    errors_naming,
    gained_errors,
    ground_faults,
    leaving_nets,
    named_vias,
    net_joints,
    open_nets,
    opened_links,
    renetted_grounds,
    without_ground_faults,
)
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.net_islands import BoardPad
from kicad_skill.domain.pcb.polygon import Point

pytestmark = pytest.mark.os_agnostic


def _found(kind: str, *items: ReportItem, severity: Severity = Severity.ERROR) -> Violation:
    return Violation(type=kind, severity=severity, items=items)


def _at(uuid: str, x: float, y: float = 0.0) -> ReportItem:
    return ReportItem(uuid=uuid, pos=Position(x=x, y=y))


def _open(*descriptions: str) -> DrcReport:
    items = tuple(ReportItem(uuid="u", description=text) for text in descriptions)
    return DrcReport(unconnected_items=(_found("unconnected_items", *items),))


def test_only_errors_naming_a_given_item_count_and_a_warning_never_does() -> None:
    report = DrcReport(
        violations=(
            _found("clearance", _at("edge", 0), _at("mine", 1)),
            _found("clearance", _at("mine", 2)),
            _found("copper_edge_clearance", _at("edge", 0), _at("other", 1)),
            _found("silk_overlap", _at("mine", 1), severity=Severity.WARNING),
        )
    )
    assert errors_naming(report, {"mine"}) == {"clearance": 2}


def test_an_error_that_takes_anothers_place_is_gained_though_the_count_is_the_same() -> None:
    before = DrcReport(violations=(_found("clearance", _at("a", 1)),))
    after = DrcReport(violations=(_found("clearance", _at("a", 9)),))
    assert gained_errors(before, after) == {"clearance": 1}


def test_the_same_error_under_fresh_uuids_and_in_another_item_order_is_not_gained() -> None:
    before = DrcReport(violations=(_found("clearance", _at("a", 1), _at("b", 2)),))
    after = DrcReport(violations=(_found("clearance", _at("x", 2), _at("y", 1)),))
    assert gained_errors(before, after) == {}


def test_a_second_error_at_one_place_and_a_gained_warning_are_told_apart() -> None:
    one = _found("clearance", _at("a", 1))
    warning = _found("silk_overlap", _at("a", 1), severity=Severity.WARNING)
    assert gained_errors(DrcReport(violations=(one,)), DrcReport(violations=(one, one, warning))) == {"clearance": 1}


def test_open_nets_are_read_from_the_brackets_whatever_the_language_and_a_bracket_in_the_name() -> None:
    report = _open("Pad 4 [GNDD] von U2 auf F.Cu", "Pad 1 [D[0]] of U3")
    assert open_nets(report, ["GND", "D[0]", "GNDD", "+5V"]) == ("D[0]", "GNDD")


def test_a_leaving_net_has_a_pad_inside_and_one_outside_and_a_ground_never_leaves() -> None:
    text = board(
        part("R1", 10, 10, pad("1", -1, 0, "IN"), pad("2", 1, 0, "OUT"), pad("3", 0, 0, "GND")),
        part("R2", 20, 10, pad("1", -1, 0, "IN"), pad("2", 1, 0, "SIG"), pad("3", 0, 0, "")),
        part("R3", 30, 10, pad("1", -1, 0, "SIG"), pad("2", 1, 0, "OUT"), pad("3", 0, 0, "GND"), pad("4", 0, 1, "")),
    )
    assert leaving_nets(read_board(text), ["R1", "R2"], ["GND"]) == ("OUT", "SIG")


def _grounded(*pieces: tuple[float, float, float, float]) -> str:
    """RV1 with two ground pads 3, at (10, 10) and (10, 30), and a signal pad, on a ground pour in ``pieces``."""
    pads = (pad("3", 0, 0, "GND"), pad("3", 0, 20, "GND"), pad("1", 5, 0, "SIG"))
    return board(part("RV1", 10, 10, *pads), filled("F.Cu", *pieces))


_TOP, _LOW = BoardPad("RV1", "3", Point(10, 10)), BoardPad("RV1", "3", Point(10, 30))


_GND_OPEN = _open("Pad 3 [GND] of RV1")


def test_a_pad_cut_off_before_does_not_hide_another_of_its_number() -> None:
    before = ground_faults(_GND_OPEN, _grounded((0, 0, 50, 15), (0, 16, 50, 40)), ["GND"])
    after = ground_faults(_GND_OPEN, _grounded((0, 0, 50, 25), (0, 26, 50, 40)), ["GND"])
    assert before == {GroundFault(GroundFaultKind.CUT_OFF, _TOP)}
    assert after - before == {GroundFault(GroundFaultKind.CUT_OFF, _LOW)}
    assert _LOW.name == "RV1.3"


def test_a_pad_outside_the_largest_fill_is_cut_off_only_when_kicad_finds_its_net_open() -> None:
    """A pour no pad needs can be the larger one: it is isolated copper then, and no pad is missing anything."""
    text = _grounded((0, 0, 50, 15), (0, 16, 50, 40))
    assert ground_faults(_open("Pad 1 [SIG] of R1"), text, ["GND"]) == frozenset()
    assert ground_faults(_GND_OPEN, text, ["GND"]) == {GroundFault(GroundFaultKind.CUT_OFF, _TOP)}


def test_a_starved_ground_pad_is_a_ground_fault_and_a_starved_signal_pad_or_warning_is_an_error_as_before() -> None:
    text = _grounded((0, 0, 50, 40))
    ground = _found("starved_thermal", ReportItem(uuid="zone"), _at("pad", 10, 30.004))
    others = (
        _found("starved_thermal", _at("zone", 0), _at("pad", 15, 10)),
        _found("starved_thermal", _at("pad", 10, 10), severity=Severity.WARNING),
        _found("starved_thermal", _at("pad", 10, 30.006)),
        _found("clearance", _at("pad", 10, 10)),
    )
    report = DrcReport(violations=(ground, *others), unconnected_items=(_found("unconnected_items"),))
    assert ground_faults(report, text, ["GND"]) == {GroundFault(GroundFaultKind.STARVED, _LOW)}
    rest = without_ground_faults(report, read_board(text), ["GND"])
    assert (rest.violations, rest.unconnected_items) == (others, report.unconnected_items)


def test_only_the_grounds_named_are_read_for_ground_faults() -> None:
    text = _grounded((0, 0, 50, 15), (0, 16, 50, 40))
    report = DrcReport(violations=(_found("starved_thermal", _at("pad", 10, 10)),))
    assert ground_faults(report, text, []) == frozenset()
    assert without_ground_faults(report, read_board(text), []) == report


def test_a_net_whose_name_ends_in_another_nets_index_does_not_open_that_net() -> None:
    assert open_nets(_open("Pad 1 [D[0]] of R1"), ["0", "D[0]"]) == ("D[0]",)
    assert open_nets(_open("Pad 1 [0] of R1"), ["0", "D[0]"]) == ("0",)


def test_a_net_name_with_a_lone_bracket_is_still_found_open() -> None:
    assert open_nets(_open("Pad 1 [D[0] of R1", "Track [A]B] on F.Cu"), ["D[0", "A]B"]) == ("D[0", "A]B")


# --- connections of poured nets: which pads one board joins and another does not ---

#: Three parts with a pad on ``5V`` each, and the pour under them in one piece, or cut between two of them.
_ON_5V = tuple(part(ref, x, 10, pad("1", 0, 0, "5V")) for ref, x in (("J1", 5), ("J2", 20), ("J3", 35)))
_FIRST_CUT = ((0, 0, 12, 20), (13, 0, 40, 20))
_LAST_CUT = ((0, 0, 27, 20), (28, 0, 40, 20))
_BOTH_CUTS = ((0, 0, 12, 20), (13, 0, 27, 20), (28, 0, 40, 20))


def _joints(*pieces: tuple[float, float, float, float], found_open: bool = True) -> NetJoints:
    text = board(*_ON_5V, filled("F.Cu", *pieces, net="5V", name="pour 5V"))
    report = _open("Pad 1 [5V] of J1") if found_open else DrcReport()
    return net_joints(report, text, ["5V", "GND"])


_WHOLE_5V = _joints((0, 0, 40, 20), found_open=False)


def test_a_pour_cut_in_two_opens_the_link_between_the_pads_of_its_pieces() -> None:
    assert opened_links(_WHOLE_5V, _joints(*_FIRST_CUT)) == {"5V": ("J1.1",)}
    assert opened_links(_WHOLE_5V, _joints(*_BOTH_CUTS)) == {"5V": ("J2.1", "J3.1")}
    assert opened_links(_WHOLE_5V, _WHOLE_5V) == {}


def test_a_link_open_before_is_not_opened_and_a_further_one_of_its_net_is() -> None:
    before = _joints(*_FIRST_CUT)
    assert opened_links(before, _joints(*_FIRST_CUT)) == {}
    assert opened_links(before, _WHOLE_5V) == {}
    assert opened_links(before, _joints(*_BOTH_CUTS)) == {"5V": ("J3.1",)}
    # as many open links as before, another one of them
    assert opened_links(before, _joints(*_LAST_CUT)) == {"5V": ("J3.1",)}


def test_a_link_the_board_without_the_copper_loses_too_is_not_opened_by_it() -> None:
    assert opened_links(_WHOLE_5V, _joints(*_FIRST_CUT), without=_joints(*_FIRST_CUT)) == {}
    assert opened_links(_WHOLE_5V, _joints(*_BOTH_CUTS), without=_joints(*_FIRST_CUT)) == {"5V": ("J3.1",)}
    assert opened_links(_WHOLE_5V, _joints(*_FIRST_CUT), without=_WHOLE_5V) == {"5V": ("J1.1",)}


def test_a_net_only_kicad_finds_open_is_opened_with_no_pad_to_name() -> None:
    """The copper is read as joined where KiCad says it is not: its word counts, unless it says so anyway."""
    touching = _joints((0, 0, 40, 20))
    assert opened_links(_WHOLE_5V, touching) == {"5V": ()}
    assert opened_links(touching, touching) == {}
    assert opened_links(_WHOLE_5V, touching, without=touching) == {}
    assert opened_links(_WHOLE_5V, touching, without=_WHOLE_5V) == {"5V": ()}


def _via(x: float, ident: str, net: str = "GND") -> str:
    named = f' (uuid "{ident}")' if ident else ""
    return f'\t(via (at {x} 5) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "{net}"){named})'


def _item(ident: str, x: float | None = None) -> ReportItem:
    return ReportItem(uuid=ident, pos=None if x is None else Position(x=x, y=5))


@pytest.mark.parametrize("severity", [Severity.ERROR, Severity.WARNING])
def test_a_ground_via_any_finding_names_beside_the_new_copper_is_in_the_way(severity: Severity) -> None:
    text = board(_via(1, "v1"), _via(2, "v2"), _via(3, "v3"), _via(4, "v4"))
    found = (
        _found("clearance", _item("new", 0), _item("v1", 1), severity=severity),
        _found("hole_to_hole", _item("v2"), _item("new"), severity=severity),
        _found("clearance", _item("old", 0), _item("v3", 3), severity=severity),
        _found("via_dangling", _item("v4", 4), severity=severity),
    )
    assert [via.uuid for via in named_vias(text, {"new"}, DrcReport(violations=found))] == ["v1", "v2"]


def test_a_finding_with_an_item_that_has_no_uuid_names_no_via_that_has_none() -> None:
    found = _found("clearance", _item("new", 0), _item("", 9))
    assert named_vias(board(_via(1, "")), {"new"}, DrcReport(violations=(found,))) == ()


def test_a_via_whose_uuid_kicad_replaced_is_known_by_its_place_and_a_track_that_starts_there_is_not_the_via() -> None:
    """KiCad draws a fresh UUID at every load for an item whose own is not valid, or that has none."""
    track = '\t(segment (start 3 5) (end 9 5) (width 0.2) (layer "F.Cu") (net "GND") (uuid "t3"))'
    text = board(_via(1, "bad"), _via(2, ""), _via(3, "v3"), track)
    found = [_found("clearance", _item("new", 0), item) for item in (_item("fresh", 1), _item("f2", 2), _item("t3", 3))]
    assert [via.view.position.x for via in named_vias(text, {"new"}, DrcReport(violations=tuple(found)))] == [1, 2]


def test_ground_copper_kicad_saved_on_another_net_is_named_by_its_net_and_place() -> None:
    lines = (
        '\t(segment (start 1 1) (end 2 1) (width 0.2) (layer "F.Cu") (net "GND") (uuid "s1"))',
        '\t(arc (start 3 1) (mid 4 2) (end 5 1) (width 0.2) (layer "F.Cu") (net "GND") (uuid "a1"))',
        _via(1, "v1"),
        _via(2, "v2"),
        '\t(segment (start 7 1) (end 8 1) (width 0.2) (layer "F.Cu") (net "A") (uuid "s2"))',
    )
    taken = [line.replace('"GND"', '"A"').replace('"v1"', '"fresh"') for line in lines]
    moved_on = taken[4].replace('"A"', '"B"')
    assert renetted_grounds(board(*lines), board(*lines)) == frozenset()
    assert renetted_grounds(board(*lines), board(*taken[:3], lines[3], moved_on)) == {
        GroundCopper("GND", Point(1, 1)),
        GroundCopper("GND", Point(3, 1)),
        GroundCopper("GND", Point(1, 5)),
    }


def test_ground_copper_kicad_did_not_save_is_on_no_other_net() -> None:
    assert renetted_grounds(board(_via(1, "v1"), _via(2, "v2")), board(_via(2, "v2"))) == frozenset()


def test_tracks_on_top_of_each_other_are_told_apart_by_their_layer() -> None:
    front, back = (
        f'\t(segment (start 1 1) (end 2 1) (width 0.2) (layer "{layer}") (net "GND") (uuid "{layer}"))'
        for layer in ("F.Cu", "B.Cu")
    )
    taken = front.replace('"GND"', '"A"')
    assert renetted_grounds(board(front, back), board(taken, back)) == {GroundCopper("GND", Point(1, 1))}
