"""Steering the router: the run arguments, the keep-out margin and layer, and copper found inside a keep-out."""

from __future__ import annotations

import json

import pytest

from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.zones import insert_items
from kicad_skill.domain.routing.rules import RouteRules
from kicad_skill.domain.routing.steer import (
    KeepAway,
    KeepOut,
    NetSizes,
    SteerError,
    SteerPass,
    default_class_width,
    entered_nets,
    free_user_layer,
    keep_away_arg,
    keepout_items,
    keepout_margin,
    net_class_sizes,
    steer_runs,
    without_layer_graphics,
)

BOARD = (
    "(kicad_pcb\n"
    '\t(layers (0 "F.Cu" signal) (2 "B.Cu" signal) (39 "User.1" user) (41 "User.2" user) (43 "User.3" user))\n'
    '\t(gr_line (start 0 0) (end 1 0) (stroke (width 0.1) (type solid)) (layer "F.SilkS"))\n'
    ")\n"
)


def _project(*classes: dict[str, object]) -> str:
    return json.dumps({"net_settings": {"classes": list(classes)}})


def test_passes_run_in_order_each_undoing_only_its_nets_that_have_copper() -> None:
    passes = [SteerPass(("A", "B")), SteerPass(("C",))]
    runs = steer_runs(passes, rules=RouteRules(), copper={"B", "C"})
    assert [run[:4] for run in runs] == [
        ("--nets", "B", "--undo"),
        ("--nets", "A", "B", "--max-ripup"),
        ("--nets", "C", "--undo"),
        ("--nets", "C", "--max-ripup", "0"),
    ]


def test_a_pass_that_does_not_reroute_undoes_nothing() -> None:
    runs = steer_runs([SteerPass(("A",), reroute=False)], rules=RouteRules(), copper={"A"})
    assert len(runs) == 1
    assert "--undo" not in runs[0]


def test_a_pass_width_and_layers_reach_only_its_own_run() -> None:
    passes = [SteerPass(("A",), layers=("B.Cu",), width=0.8), SteerPass(("C",))]
    first, second = steer_runs(passes, rules=RouteRules(track_width=0.3), copper=set())
    assert first[:4] == ("--nets", "A", "--layers", "B.Cu")
    assert first[first.index("--track-width") + 1] == "0.8"
    assert "--layers" not in second
    assert second[second.index("--track-width") + 1] == "0.3"


def test_keepouts_and_keep_away_ride_on_every_routing_run_never_on_an_undo() -> None:
    runs = steer_runs(
        [SteerPass(("A",)), SteerPass(("C",))],
        rules=RouteRules(),
        copper={"A"},
        keepout_layer="User.3",
        keep_away=(KeepAway(first=("A",), second=("C",), gap=0.5),),
    )
    undo, routed = runs[0], runs[1:]
    assert "--keepout" not in undo
    assert "--keep-away" not in undo
    for run in routed:
        at = run.index("--keepout-layer")
        assert run[at + 1] == "User.3"
        assert run[run.index("--keep-away") + 1] == "A:C:0.5"


def test_a_net_name_starting_with_a_dash_is_written_so_krt_does_not_read_a_flag() -> None:
    runs = steer_runs([SteerPass(("-5V",))], rules=RouteRules(), copper={"-5V"})
    assert runs[0][:2] == ("--nets", "[-]5V")
    assert runs[1][:2] == ("--nets", "[-]5V")


def test_keep_away_writes_spaces_as_question_marks_and_refuses_its_separators() -> None:
    assert keep_away_arg(KeepAway(first=("AIN 1", "-5V"), second=("CLK",), gap=1)) == "AIN?1,[-]5V:CLK:1.0"
    for name in ("A,B", "A:B"):
        with pytest.raises(SteerError, match="cannot name"):
            keep_away_arg(KeepAway(first=(name,), second=("CLK",), gap=1))


def test_the_margin_is_half_the_widest_track_plus_the_widest_clearance() -> None:
    project = _project(
        {"name": "Default", "track_width": 0.4, "clearance": 0.2},
        {"name": "Power", "track_width": 1.0, "clearance": 0.3},
    )
    assert keepout_margin(project, [SteerPass(("S",))], RouteRules()) == pytest.approx(0.8)
    assert keepout_margin(project, [SteerPass(("S",), width=2.0)], RouteRules()) == pytest.approx(1.3)
    assert keepout_margin(project, [], RouteRules(track_width=1.4, clearance=0.5)) == pytest.approx(1.2)


@pytest.mark.parametrize(
    "project",
    [None, "not json", "[]", json.dumps({"net_settings": []}), _project({"track_width": True, "clearance": "x"})],
    ids=["none", "unreadable", "array", "no-classes", "no-numbers"],
)
def test_without_sizes_the_margin_is_the_routers_own_fallback(project: str | None) -> None:
    assert keepout_margin(project, [], RouteRules()) == pytest.approx(0.35)


def test_a_keepout_is_drawn_grown_on_the_free_layer_and_taken_off_again() -> None:
    layer = free_user_layer(BOARD)
    assert layer == "User.1"
    items = keepout_items([KeepOut(5, 4, 1, 2)], layer, 0.5)
    assert "(pts (xy 0.5 1.5) (xy 5.5 1.5) (xy 5.5 4.5) (xy 0.5 4.5))" in items[0]
    drawn = insert_items(BOARD, items)
    assert free_user_layer(drawn) == "User.2"
    assert without_layer_graphics(drawn, layer) == BOARD


def test_a_user_layer_anything_sits_on_is_not_free() -> None:
    used = BOARD.replace('"F.SilkS"', '"User.1"')
    used = insert_items(used, ['\t(footprint "R" (fp_line (layer "User.2")))\n'])
    assert free_user_layer(used) == "User.3"
    assert free_user_layer(insert_items(used, ['\t(zone (layers "User.3"))\n'])) == "User.4"


def test_a_user_layer_the_board_does_not_declare_is_free_when_nothing_uses_it() -> None:
    assert free_user_layer('(kicad_pcb (layers (0 "F.Cu" signal)))') == "User.1"
    used = "".join(f'(gr_line (layer "User.{n}"))' for n in range(1, 10))
    assert free_user_layer(f'(kicad_pcb (layers (0 "F.Cu" signal)) {used})') is None


def _segment_board(*items: str) -> str:
    return "(kicad_pcb\n" + "".join(f"\t{item}\n" for item in items) + ")\n"


def test_a_track_whose_copper_reaches_into_a_keepout_is_found_one_beside_it_is_not() -> None:
    board = read_board(
        _segment_board(
            '(segment (start 0 0) (end 10 0) (width 0.4) (layer "F.Cu") (net "NEAR"))',
            '(segment (start 0 -1) (end 10 -1) (width 0.4) (layer "F.Cu") (net "FAR"))',
            '(segment (start 3 5) (end 3 9) (width 0.2) (layer "B.Cu") (net "IN"))',
        )
    )
    area = KeepOut(2, 0.1, 4, 6)
    assert entered_nets(board, area, {"NEAR", "FAR", "IN"}) == ["IN", "NEAR"]
    assert entered_nets(board, area, {"FAR"}) == []


def test_a_track_crossing_a_keepout_with_both_ends_outside_is_found() -> None:
    board = read_board(_segment_board('(segment (start 0 3) (end 10 3) (width 0.2) (layer "F.Cu") (net "X"))'))
    assert entered_nets(board, KeepOut(2, 1, 4, 5), {"X"}) == ["X"]


def test_copper_touching_the_edge_is_not_inside_but_a_via_reaching_in_is() -> None:
    board = read_board(
        _segment_board(
            '(segment (start 0 0) (end 10 0) (width 0.4) (layer "F.Cu") (net "EDGE"))',
            '(via (at 5 -0.4) (size 0.9) (drill 0.4) (layers "F.Cu" "B.Cu") (net "VIA"))',
        )
    )
    area = KeepOut(2, 0.2, 8, 6)
    assert entered_nets(board, area, {"EDGE"}) == []
    assert entered_nets(board, area, {"VIA"}) == []
    assert entered_nets(board, KeepOut(2, 0.0, 8, 6), {"VIA"}) == ["VIA"]


def test_only_the_named_nets_are_judged() -> None:
    board = read_board(_segment_board('(segment (start 0 3) (end 10 3) (width 0.2) (layer "F.Cu") (net "X"))'))
    assert entered_nets(board, KeepOut(2, 1, 4, 5), {"Y"}) == []


def test_the_default_class_width_is_read_from_the_class_of_that_name_only() -> None:
    project = _project({"name": "Power", "track_width": 1.0}, {"name": "Default", "track_width": 0.4})
    assert default_class_width(project) == 0.4


@pytest.mark.parametrize(
    "project",
    [
        None,
        "not json",
        "[]",
        _project({"name": "Power", "track_width": 1.0}),
        _project({"name": "Default"}),
        _project({"name": "Default", "track_width": True}),
    ],
    ids=["no project", "no JSON", "no object", "no Default class", "no width", "a width that is no number"],
)
def test_no_default_class_width_is_read_where_the_project_sets_none(project: str | None) -> None:
    assert default_class_width(project) is None


def _classed(patterns: dict[str, str], assigned: dict[str, object] | None = None) -> str:
    """A project with the classes the net class tests use, a lower priority number going first."""
    classes = [
        {"name": "Default", "priority": 2147483647, "track_width": 0.2, "via_diameter": 0.6, "via_drill": 0.3},
        {"name": "Low", "priority": 9, "track_width": 11.0, "via_diameter": 1.1},
        {"name": "High", "priority": 1, "track_width": 9.0},
    ]
    named = [{"netclass": name, "pattern": pattern} for pattern, name in patterns.items()]
    settings = {"classes": classes, "netclass_patterns": named, "netclass_assignments": assigned}
    return json.dumps({"net_settings": settings})


@pytest.mark.parametrize(
    ("pattern", "net", "matches"),
    [
        ("VIN*", "VIN_RAW", True),
        ("M?", "M1", True),
        ("A[12]", "A2", True),
        ("[Q]", "[Q]", True),
        ("N$1", "N$1", True),
        ("+5V", "+5V", True),
        ("+5V", "VIN", False),
        ("A.B", "AXB", True),
        ("CLK", "/x/CLK", False),
        ("a1", "A1", False),
        ("VIN", "VIN2", False),
    ],
)
def test_a_net_class_pattern_is_a_wildcard_or_a_regular_expression_for_the_whole_name(
    pattern: str, net: str, matches: bool
) -> None:
    # as KiCad 10.0.8 answers through NETINFO_ITEM.GetNetClassSlow()
    assert (net_class_sizes(_classed({pattern: "High"}), net).track == 9.0) is matches


def test_each_size_comes_from_the_first_class_of_the_net_that_sets_it() -> None:
    project = _classed({"M*": "Low"}, {"M1": ["High"]})
    assert net_class_sizes(project, "M1") == NetSizes(track=9.0, via=1.1, drill=0.3)
    assert net_class_sizes(project, "M2") == NetSizes(track=11.0, via=1.1, drill=0.3)
    assert net_class_sizes(project, "X") == NetSizes(track=0.2, via=0.6, drill=0.3)


@pytest.mark.parametrize(
    "project", [None, "not json", "[]", '{"net_settings": {"classes": [{"name": "Default", "track_width": 0}]}}']
)
def test_a_project_that_sets_no_size_gives_none(project: str | None) -> None:
    assert net_class_sizes(project, "A") == NetSizes()
