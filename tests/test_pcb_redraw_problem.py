"""A board as a drawing problem, and the engine's answer on the board: small boards written by hand.

What bars what is measured on the engine's own rows, the way the engine reads them: a shape bars the middle line of a
track, or the middle of a via, that comes nearer to its lines than ``off``, the gap and half the width. The gap to
copper is the larger of its own net's clearance and that of the net that is drawn.
"""

from __future__ import annotations

import json
import math
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest
from kicad_fixtures import HAVE_KICAD_CLI
from krt_fixtures import cargo_missing
from test_krt_calm_draw import call

from kicad_skill.adapters.kicad_cli.checks import drc
from kicad_skill.adapters.krt.provision import provision
from kicad_skill.domain.board import BoardFileError
from kicad_skill.domain.pcb.copper_lock import item_id, lock_copper
from kicad_skill.domain.pcb.geometry import read_board
from kicad_skill.domain.pcb.ground_lattice import ViaSize
from kicad_skill.domain.pcb.net_islands import BoardPad
from kicad_skill.domain.pcb.polygon import Point, Polygon, point_segment_distance
from kicad_skill.domain.pcb.redraw_error import RedrawError, RedrawReason
from kicad_skill.domain.pcb.redraw_problem import (
    EngineInput,
    RedrawProblem,
    RedrawRequest,
    RedrawRules,
    Way,
    redraw_problem,
    with_ways,
)
from kicad_skill.domain.pcb.zones import insert_items
from kicad_skill.domain.sexpr import spans

if TYPE_CHECKING:
    from kicad_skill.adapters.krt.settings import KrtSettings

XY = tuple[float, float]
FRONT, BACK = 0, 1
LAYERS = '\t(layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user))'
RULES = RedrawRules()
GAP, HOLE, EDGE, HOLES = 0.2, 0.25, 0.5, 0.25
#: An edge line may be a flattened curve, so it is kept off that much more.
SLACK = 0.05


def edge(x0: float = 0, y0: float = 0, x1: float = 20, y1: float = 10) -> str:
    return f'\t(gr_rect (start {x0} {y0}) (end {x1} {y1}) (layer "Edge.Cuts"))'


def board(*items: str, outline: str | None = None, layers: str = LAYERS) -> str:
    """A 20 x 10 mm board with its corner at (0, 0), unless ``outline`` is another."""
    return (
        "\n".join(("(kicad_pcb (version 20260206)", layers, edge() if outline is None else outline, *items, ")")) + "\n"
    )


def smd(net: str, x: float, y: float, *, angle: float = 0, size: XY = (1, 1), layer: str = "F.Cu") -> str:
    """A part with one SMD pad."""
    return (
        f'\t(footprint "L:P" (layer "F.Cu") (at {x} {y} {angle}) (property "Reference" "R{x}_{y}" (at 0 0))'
        f' (pad "1" smd rect (at 0 0 {angle}) (size {size[0]} {size[1]}) (layers "{layer}") (net "{net}")))'
    )


def tht(
    net: str, x: float, y: float, *, drill: str = "0.8", size: XY = (1.6, 1.6), angle: float = 0, at: str = "0 0"
) -> str:
    """A part with one plated pad on both sides."""
    return (
        f'\t(footprint "L:T" (layer "F.Cu") (at {x} {y} {angle}) (property "Reference" "J1" (at 0 0) (layer "F.Fab"))'
        f' (pad "1" thru_hole oval (at {at} {angle}) (size {size[0]} {size[1]}) (drill {drill})'
        f' (layers "*.Cu") (net "{net}")))'
    )


def screw(x: float, y: float) -> str:
    return (
        f'\t(footprint "L:H" (layer "F.Cu") (at {x} {y}) (property "Reference" "H1" (at 0 0) (layer "F.Fab"))'
        ' (pad "" np_thru_hole circle (at 0 0) (size 3.2 3.2) (drill 3.2) (layers "*.Cu" "*.Mask")))'
    )


def track(net: str, start: XY, end: XY, *, width: float = 0.25, layer: str = "F.Cu") -> str:
    ends = f"(start {start[0]} {start[1]}) (end {end[0]} {end[1]})"
    return f'\t(segment {ends} (width {width}) (layer "{layer}") (net "{net}"))'


def via(net: str, x: float, y: float, *, size: float = 0.6, drill: float = 0.3) -> str:
    return f'\t(via (at {x} {y}) (size {size}) (drill {drill}) (layers "F.Cu" "B.Cu") (net "{net}"))'


def corners(x0: float, y0: float, x1: float, y1: float) -> str:
    return f"(polygon (pts (xy {x0} {y0}) (xy {x1} {y0}) (xy {x1} {y1}) (xy {x0} {y1})))"


def pour(net: str, *, layer: str = "F.Cu", extra: str = "") -> str:
    return f'\t(zone (net "{net}") (layer "{layer}"){extra} {corners(0, 0, 20, 10)})'


def keepout(*words: str, layers: str = '"F.Cu" "B.Cu"', box: tuple[float, float, float, float] = (9, 4, 11, 6)) -> str:
    named = " ".join(
        f"({word} {'not_allowed' if word in words else 'allowed'})"
        for word in ("tracks", "vias", "pads", "copperpour", "footprints")
    )
    return f'(zone (net "") (layers {layers}) (keepout {named}) {corners(*box)})'


def project(
    *classes: dict[str, object], rules: dict[str, float] | None = None, patterns: dict[str, str] | None = None
) -> str:
    named = [{"netclass": name, "pattern": pattern} for pattern, name in (patterns or {}).items()]
    settings = {"classes": list(classes), "netclass_patterns": named}
    return json.dumps({"net_settings": settings, "board": {"design_settings": {"rules": rules or {}}}})


#: Two pads of net A at the ends of the board, 16 mm apart.
A = (smd("A", 2, 5), smd("A", 18, 5))


def problem(*items: str, pro: str | None = None, rules: RedrawRules = RULES, **widths: float) -> RedrawProblem:
    return redraw_problem(board(*items), pro, rules, RedrawRequest(widths=widths))


def distance(row: tuple[object, ...], at: XY) -> float:
    """From ``at`` to a row's lines, 0 inside its corners."""
    lines, solid = cast("tuple[list[tuple[float, ...]], list[XY]]", row[-2:])
    point = Point(*at)
    if solid and Polygon(tuple(Point(*corner) for corner in solid)).contains(point):
        return 0.0
    return min(point_segment_distance(point, Point(a, b), Point(c, d)) for a, b, c, d in lines)


def off(given: EngineInput, row: tuple[object, ...], net: int) -> float:
    """What the net number ``net`` keeps to the lines of a row, less half its own width."""
    half, gap, beyond = cast("tuple[float, float, float | None]", row[3:6])
    own = cast("float", given.nets[net][4])
    if row[2] == "holes":
        # a via is taken by its copper, or by its hole and half of what two holes ask of each other
        copper, holes = (given.options[name] for name in ("hole_gap", "hole_to_hole"))
        return half + own + max(copper - own, (holes - own) / 2)
    return half + (gap if beyond is None else max(gap, own + beyond))


def track_room(given: EngineInput, at: XY, layer: int, net: int = 0) -> float:
    """The widest half track of ``net`` the rows leave at ``at``; negative where nothing may be."""
    rows = [r for r in given.shapes if r[0] != net and r[1] == layer and r[2] in ("tracks", "both")]
    return min(distance(row, at) - off(given, row, net) for row in rows)


def via_room(given: EngineInput, at: XY, net: int = 0) -> float:
    """The largest via radius the rows leave there; a row that bars vias bars them whatever its layer."""
    rows = [r for r in given.shapes if r[0] != net and r[2] in ("vias", "both", "holes")]
    return min(distance(row, at) - off(given, row, net) for row in rows)


def refused(reason: RedrawReason, *items: str, **widths: float) -> str:
    with pytest.raises(RedrawError) as error:
        redraw_problem(board(*items), None, RULES, RedrawRequest(widths=widths))
    assert error.value.reason is reason
    return str(error.value)


# --- which nets are drawn


def test_nets_with_two_pads_and_no_pour_are_drawn_and_a_ground_without_a_pour_too() -> None:
    more = (smd("ONE", 5, 2), smd("GND", 5, 8), smd("GND", 8, 8), smd("VCC", 11, 8), smd("VCC", 14, 8), smd("", 3, 8))
    drawn = problem(more[1], more[2], *A, more[0], more[5], more[3], more[4], pour("VCC"))
    assert [net.name for net in drawn.nets] == ["A", "GND"]


def test_a_ground_with_a_pour_is_not_drawn() -> None:
    drawn = problem(*A, smd("GND", 5, 8), smd("GND", 8, 8), pour("GND", layer="B.Cu"))
    assert [net.name for net in drawn.nets] == ["A"]


def test_a_teardrop_is_no_pour() -> None:
    drawn = problem(*A, pour("A", extra=" (attr (teardrop (type padvia)))"))
    assert [net.name for net in drawn.nets] == ["A"]


def test_a_hole_without_copper_is_no_pad_to_join() -> None:
    bare = screw(10, 5).replace('(layers "*.Cu" "*.Mask")', '(layers "*.Cu" "*.Mask") (net "B")')
    assert [net.name for net in problem(*A, smd("B", 5, 2), bare).nets] == ["A"]


def test_the_copper_of_a_net_that_is_not_drawn_stands() -> None:
    ground = (smd("GND", 5, 8), pour("GND"), track("GND", (8, 5), (12, 5), width=0.5), via("GND", 15, 5))
    given = problem(*A, *ground).engine_input
    assert track_room(given, (10, 5.6), FRONT) == pytest.approx(0.6 - 0.25 - GAP)
    assert track_room(given, (10, 5.6), BACK) > 1
    for layer in (FRONT, BACK):
        assert track_room(given, (15, 5.7), layer) == pytest.approx(0.7 - 0.3 - GAP)


def test_the_old_copper_of_a_drawn_net_is_no_obstacle_to_another() -> None:
    old = (track("B", (8, 5), (12, 5)), via("B", 10, 5))
    given = problem(*A, smd("B", 5, 9), smd("B", 15, 9), *old).engine_input
    assert track_room(given, (10, 5), FRONT) > 2 and via_room(given, (10, 5)) > 2


# --- what bars


def test_a_turned_pad_is_barred_by_its_true_outline() -> None:
    given = problem(*A, smd("B", 10, 5, angle=90, size=(4, 1))).engine_input
    assert track_room(given, (10, 7.5), FRONT) == pytest.approx(0.5 - GAP)
    assert track_room(given, (12, 5), FRONT) == pytest.approx(1.5 - GAP)
    assert track_room(given, (10, 5), BACK) > 2
    # turned by 45 degrees it leaves two corners of the box round it free
    slanted = problem(*A, smd("B", 10, 5, angle=45, size=(4, 1))).engine_input
    assert track_room(slanted, (11.5, 6.5), FRONT) == pytest.approx(1.5 * math.sqrt(2) - 0.5 - GAP)
    assert track_room(slanted, (11.4, 3.6), FRONT) < 0


def test_a_round_pad_bars_as_far_as_its_curve_reaches_past_the_flat_sides_of_its_outline() -> None:
    round_pad = smd("B", 10, 5).replace("smd rect", "smd circle").replace("(size 1 1)", "(size 3 3)")
    (a, b), *_ = read_board(board(round_pad)).footprints[0].pads[0].outline.edges()
    middle = Point((a.x + b.x) / 2, (a.y + b.y) / 2)
    reach = math.dist((middle.x, middle.y), (10, 5))
    assert reach < 1.5 - 1e-3
    way = (10 + (middle.x - 10) / reach * 2.5, 5 + (middle.y - 5) / reach * 2.5)
    assert track_room(problem(*A, round_pad).engine_input, way, FRONT) == pytest.approx(1 - GAP)


def test_a_slot_bars_by_its_true_shape_where_its_pad_lies_beside_it() -> None:
    pro = project(rules={"min_hole_clearance": 0.6})
    given = problem(*A, tht("B", 10, 5, drill="oval 3 1", size=(3.2, 1.2), angle=90), pro=pro).engine_input
    assert track_room(given, (11, 5), FRONT) == pytest.approx(0.5 - 0.6)
    assert track_room(given, (10, 7), BACK) == pytest.approx(0.5 - 0.6)


def test_a_hole_bars_a_via_by_the_gap_between_two_holes_on_its_own_net_too() -> None:
    pro = project(rules={"min_hole_to_hole": 0.9})
    given = problem(tht("A", 2, 5), tht("A", 18, 5), pro=pro).engine_input
    # the engine takes a via of 0.6 / 0.3 for one of this radius
    radius = 0.15 + (0.9 - GAP) / 2
    at = 2 + 0.4 + 0.9 + 0.15
    assert via_room(given, (at, 5)) == pytest.approx(radius)
    assert track_room(given, (2, 5), FRONT) > 0


def test_a_standing_via_keeps_a_new_hole_away_from_its_hole() -> None:
    pro = project(rules={"min_hole_to_hole": 0.9})
    given = problem(*A, via("GND", 10, 5), pro=pro).engine_input
    assert via_room(given, (10 + 0.15 + 0.9 + 0.15, 5)) == pytest.approx(0.15 + (0.9 - GAP) / 2)


def test_the_edge_and_a_cutout_bar_from_both_sides() -> None:
    cutout = edge(9, 4, 11, 6)
    given = problem(*A, cutout, pro=project(rules={"min_copper_edge_clearance": 0.3})).engine_input
    for layer in (FRONT, BACK):
        assert track_room(given, (5, 1), layer) == pytest.approx(1 - 0.3 - SLACK)
        assert track_room(given, (12, 5), layer) == pytest.approx(1 - 0.3 - SLACK)
    assert via_room(given, (5, 1)) == pytest.approx(1 - 0.3 - SLACK)


@pytest.mark.parametrize("own", [False, True], ids=["of the board", "of a footprint"])
@pytest.mark.parametrize(
    ("words", "bars_tracks", "bars_vias"),
    [
        (("tracks",), True, False),
        (("vias",), False, True),
        (("tracks", "vias"), True, True),
        (("copperpour", "pads"), False, False),
    ],
)
def test_a_keepout_bars_what_it_names_and_no_more(
    words: tuple[str, ...], bars_tracks: bool, bars_vias: bool, own: bool
) -> None:
    zone = keepout(*words, layers='"B.Cu"')
    given = problem(*A, f'(footprint "L:K" (layer "F.Cu") (at 0 0) {zone})' if own else zone).engine_input
    at = (12, 5)
    assert track_room(given, at, BACK) == (pytest.approx(1 - 0.01) if bars_tracks else pytest.approx(5 - EDGE - SLACK))
    assert track_room(given, at, FRONT) == pytest.approx(5 - EDGE - SLACK)
    # a via goes through both layers, so one side's keep-out is enough
    assert via_room(given, at) == (pytest.approx(1 - 0.01) if bars_vias else pytest.approx(5 - EDGE - SLACK))


def test_a_screw_hole_bars_the_opening_round_it_and_the_clearance_on_both_sides() -> None:
    given = problem(*A, screw(10, 5)).engine_input
    for layer in (FRONT, BACK):
        assert track_room(given, (14, 5), layer) == pytest.approx(4 - 1.6 - 1.6 - GAP)
    assert via_room(given, (14, 5)) == pytest.approx(4 - 1.6 - 1.6 - GAP)


def test_a_foreign_pad_near_a_screw_hole_does_not_open_it() -> None:
    given = problem(*A, screw(10, 5), smd("B", 13, 5), smd("B", 13, 9)).engine_input
    assert track_room(given, (10, 7), FRONT, net=1) < 0


# --- widths and vias


def test_a_net_is_as_wide_as_most_of_its_length_is_today() -> None:
    old = (
        track("A", (2, 5), (3, 5), width=1),
        track("A", (3, 5), (4, 5), width=1),
        track("A", (4, 5), (9, 5), width=0.3),
    )
    assert problem(*A, *old).nets[0].width == 0.3


def test_an_arc_counts_by_its_length() -> None:
    arc = '\t(arc (start 5 5) (mid 8 2) (end 11 5) (width 0.5) (layer "F.Cu") (net "A"))'
    assert problem(*A, arc, track("A", (5, 5), (12, 5), width=0.3)).nets[0].width == 0.5


def test_of_two_widths_of_one_length_the_wider_counts() -> None:
    old = (track("A", (2, 5), (4, 5), width=0.6), track("A", (4, 5), (6, 5), width=0.3))
    assert problem(*A, *old).nets[0].width == 0.6


def test_nets_without_tracks_have_the_sizes_of_their_own_classes_and_the_clearance_of_its_own_each() -> None:
    plain: dict[str, object] = {
        "name": "Default",
        "track_width": 0.4,
        "clearance": 0.2,
        "via_diameter": 0.8,
        "via_drill": 0.4,
    }
    power: dict[str, object] = {
        "name": "Power",
        "track_width": 1.0,
        "clearance": 0.35,
        "via_diameter": 1.2,
        "via_drill": 0.6,
    }
    pro = project(plain, power, patterns={"V*": "Power"})
    drawn = problem(*A, smd("VIN", 5, 9), smd("VIN", 9, 9), pro=pro)
    sizes = [(net.name, net.width, net.via.diameter, net.via.drill) for net in drawn.nets]
    assert sizes == [("A", 0.4, 0.8, 0.4), ("VIN", 1.0, 1.2, 0.6)]
    assert [net[4] for net in drawn.engine_input.nets] == [0.2, 0.35]
    assert "gap" not in drawn.engine_input.options


def test_without_a_project_the_usual_sizes_and_clearances_hold() -> None:
    drawn = problem(*A)
    net, options = drawn.nets[0], drawn.engine_input.options
    assert (net.width, net.via.diameter, net.via.drill) == (0.3, 0.6, 0.3)
    assert (drawn.engine_input.nets[0][4], options["hole_gap"], options["hole_to_hole"]) == (GAP, HOLE, HOLES)


def test_a_net_keeps_its_largest_via() -> None:
    drawn = problem(*A, via("A", 5, 5), via("A", 6, 5, size=0.9, drill=0.5), via("A", 7, 5, size=0.9, drill=0.4))
    assert (drawn.nets[0].via.diameter, drawn.nets[0].via.drill) == (0.9, 0.5)


def test_a_width_that_is_given_wins() -> None:
    assert problem(*A, track("A", (2, 5), (9, 5)), A=0.7).nets[0].width == 0.7


#: The least track width of a board, mm, and a class whose tracks are narrower.
LEAST = {"min_track_width": 0.35}
THIN: dict[str, object] = {"name": "Default", "track_width": 0.2}


@pytest.mark.parametrize(
    ("items", "pro", "widths", "width"),
    [
        ((), project(rules=LEAST), {"A": 0.15}, 0.35),
        ((track("A", (2, 5), (9, 5), width=0.2),), project(rules=LEAST), {}, 0.35),
        ((), project(THIN, rules=LEAST), {}, 0.35),
        ((), project(rules=LEAST), {}, 0.35),
        ((), project(rules=LEAST), {"A": 0.5}, 0.5),
        ((), project(THIN), {"A": 0.15}, 0.15),
        ((), None, {"A": 0.15}, 0.15),
    ],
    ids=["asked for", "as today", "its class", "the usual one", "wider", "no least width", "no project"],
)
def test_no_net_is_drawn_below_the_board_s_least_track_width(
    items: tuple[str, ...], pro: str | None, widths: dict[str, float], width: float
) -> None:
    given = redraw_problem(board(*A, *items), pro, RULES, RedrawRequest(widths=widths))
    assert given.nets[0].width == width


def test_a_width_for_a_net_the_board_does_not_have_is_refused() -> None:
    assert "NOPE" in refused(RedrawReason.UNKNOWN_NET, *A, NOPE=0.5)


def test_a_width_for_a_net_that_is_not_drawn_is_refused() -> None:
    assert "GND" in refused(RedrawReason.NOT_DRAWN, *A, smd("GND", 5, 8), GND=0.5)


@pytest.mark.parametrize("width", [0.0, -0.2, math.inf, math.nan])
def test_a_width_no_track_can_have_is_refused(width: float) -> None:
    assert "A" in refused(RedrawReason.BAD_SIZE, *A, A=width)


def test_a_class_whose_via_has_no_copper_round_its_hole_is_refused() -> None:
    pro = project({"name": "Default", "via_diameter": 0.4, "via_drill": 0.4})
    with pytest.raises(RedrawError, match="net A") as error:
        problem(*A, pro=pro)
    assert error.value.reason is RedrawReason.BAD_SIZE


# --- the engine's rows


def test_every_pad_is_a_terminal_of_its_own_on_the_sides_it_has_copper() -> None:
    given = problem(smd("A", 2, 5), smd("A", 18, 5, layer="B.Cu"), tht("A", 10, 5)).engine_input
    assert given.nets == (
        (0.3, 0.6, 0.3, ((2, 5, True, False, 0), (18, 5, False, True, 1), (10, 5, True, True, 2)), GAP),
    )
    assert [row[:2] for row in given.pads] == [(0, FRONT), (0, BACK), (0, FRONT), (0, BACK)]


def test_a_track_meets_a_pad_whose_copper_lies_beside_its_position_on_the_copper() -> None:
    beside = smd("A", 10, 5).replace("(size 1 1)", "(size 1 1) (drill (offset 2 0))")
    given = problem(smd("A", 2, 5), beside).engine_input
    terminals = cast("tuple[tuple[object, ...], ...]", given.nets[0][3])
    assert terminals[1][:2] == (12, 5)


def test_pads_are_shapes_of_their_own_net() -> None:
    given = problem(*A, smd("B", 10, 2), smd("B", 10, 8), smd("ONE", 5, 2)).engine_input
    owners = [row[0] for row in given.shapes if row[-1]]
    assert owners == [0, 0, 1, 1, None]


def test_the_grid_starts_at_the_corner_of_the_outline_wherever_the_board_lies() -> None:
    items = (*A, tht("B", 10, 3), via("GND", 7, 7), screw(14, 5), keepout("tracks"))
    moved = (
        smd("A", 102.3, 55.7), smd("A", 118.3, 55.7), tht("B", 110.3, 53.7), via("GND", 107.3, 57.7),
        screw(114.3, 55.7), keepout("tracks", box=(109.3, 54.7, 111.3, 56.7)),
    )  # fmt: skip
    here = redraw_problem(board(*items), None, RULES)
    there = redraw_problem(board(*moved, outline=edge(100.3, 50.7, 120.3, 60.7)), None, RULES)
    assert there.engine_input == here.engine_input
    assert (there.grid.origin, there.grid.columns, there.grid.rows) == (Point(100.3, 50.7), 201, 101)


def test_the_last_cell_reaches_the_far_edge_of_a_board_that_is_no_multiple_of_the_step() -> None:
    drawn = redraw_problem(board(*A, outline=edge(0, 0, 20.04, 10)), None, RULES)
    assert (drawn.grid.columns, drawn.grid.rows) == (202, 101)


def test_the_prices_and_the_clearances_reach_the_engine_under_its_names() -> None:
    given = problem(*A, rules=replace(RULES, via=5.0, starts=(1.0, 2.0))).engine_input
    assert given.starts == (1.0, 2.0)
    assert given.options == {
        "slant": 2.5, "bend_45": 0.8, "bend_90": 9.0, "room": 1.0, "room_price": 3.0, "back": 1.6, "via": 5.0,
        "pad_zone": 0.5, "pad_slant": 6.0, "pad_bend": 1.0, "branch_run": 0.6, "branch_via": 0.3, "rounds": 40,
        "tidy": 4, "better": 1, "hole_gap": HOLE, "hole_to_hole": HOLES,
    }  # fmt: skip


def test_the_order_of_the_file_does_not_change_the_problem_s_nets() -> None:
    items = (*A, smd("B", 10, 2), smd("B", 10, 8))
    assert [n.name for n in problem(*items).nets] == [n.name for n in problem(*reversed(items)).nets] == ["A", "B"]


# --- the grid


@pytest.mark.parametrize(("fine", "step", "cells"), [(201 * 101, 0.1, (201, 101)), (201 * 101 - 1, 0.2, (101, 51))])
def test_a_board_with_more_cells_than_the_fine_grid_takes_is_drawn_on_the_coarse_one(
    fine: int, step: float, cells: tuple[int, int]
) -> None:
    grid = problem(*A, rules=replace(RULES, fine_cells=fine)).grid
    assert (grid.step, (grid.columns, grid.rows), grid.cells) == (step, cells, cells[0] * cells[1])


def test_a_board_too_large_for_the_grid_is_refused_with_its_cells_and_the_limit() -> None:
    assert problem(*A, rules=replace(RULES, most_cells=201 * 101)).grid.step == 0.1
    with pytest.raises(RedrawError, match=r"20301 .* 20300") as error:
        problem(*A, rules=replace(RULES, fine_cells=1, most_cells=201 * 101 - 1))
    assert error.value.reason is RedrawReason.TOO_LARGE


# --- boards that are not drawn


def test_a_board_with_more_than_two_copper_layers_is_refused() -> None:
    inner = LAYERS.replace('(2 "B.Cu"', '(4 "In1.Cu" signal) (2 "B.Cu"')
    with pytest.raises(RedrawError, match=r"In1\.Cu") as error:
        redraw_problem(board(*A, layers=inner), None, RULES)
    assert error.value.reason is RedrawReason.LAYERS


@pytest.mark.parametrize(
    "outline",
    [
        "",
        '\t(gr_line (start 0 0) (end 20 0) (layer "Edge.Cuts"))',
        edge() + '\n\t(gr_line (start 5 5) (end 6 5) (layer "Edge.Cuts"))',
    ],
    ids=["none", "one line", "a line beside a closed one"],
)
def test_a_board_without_a_closed_outline_is_refused(outline: str) -> None:
    with pytest.raises(RedrawError, match="outline") as error:
        redraw_problem(board(*A, outline=outline), None, RULES)
    assert error.value.reason is RedrawReason.NO_OUTLINE


@pytest.mark.parametrize("at", [(25, 5), (10, 5)], ids=["beside the board", "in a cut-out"])
def test_a_pad_off_the_board_is_refused_by_name(at: XY) -> None:
    said = refused(RedrawReason.OFF_BOARD, *A, edge(9, 4, 11, 6), smd("A", *at))
    assert f"R{at[0]}_{at[1]}" in said and "A" in said


def test_a_pad_off_the_board_that_no_track_goes_to_is_let_be() -> None:
    assert [net.name for net in problem(*A, smd("ONE", 25, 5)).nets] == ["A"]


def test_a_text_that_is_no_board_is_refused() -> None:
    with pytest.raises(BoardFileError):
        redraw_problem("(kicad_sch)", None, RULES)


# --- the answer on the board


def drawn(points: list[XY], *, layer: int = FRONT, vias: tuple[XY, ...] = ()) -> Way:
    return Way(found=True, price=1.0, lines=[(layer, points)], vias=vias)


NO_WAY = Way(found=False, price=0.0, lines=[], vias=[])


def test_the_answer_is_written_as_tracks_and_vias_of_their_nets_with_a_uuid_each() -> None:
    text = board(*A, outline=edge(0, 0, 20, 10))
    way = Way(True, 1.0, [(FRONT, [(2, 5), (6, 5), (7, 6)]), (BACK, [(7, 6), (18, 6)])], [(7, 6)])
    after = with_ways(text, redraw_problem(text, None, RULES, RedrawRequest(widths={"A": 0.4})), [way])
    seen = read_board(after)
    ends = [(t.net, t.layer, (t.start.x, t.start.y), (t.end.x, t.end.y), t.width) for t in seen.tracks]
    assert ends == [
        ("A", "F.Cu", (2, 5), (6, 5), 0.4),
        ("A", "F.Cu", (6, 5), (7, 6), 0.4),
        ("A", "B.Cu", (7, 6), (18, 6), 0.4),
    ]
    assert [(v.net, v.position, v.size, v.drill, v.layers) for v in seen.vias] == [
        ("A", Point(7, 6), 0.6, 0.3, ("F.Cu", "B.Cu"))
    ]
    ids = [line.rsplit('(uuid "', 1)[1] for line in after.splitlines() if "(uuid " in line]
    assert len(set(ids)) == 4 and not any(own.startswith("00000000") for own in ids)
    assert after == with_ways(text, redraw_problem(text, None, RULES, RedrawRequest(widths={"A": 0.4})), [way])


def test_the_answer_lands_where_the_board_lies() -> None:
    text = board(smd("A", 102.3, 55.7), smd("A", 118.3, 55.7), outline=edge(100.3, 50.7, 120.3, 60.7))
    after = with_ways(text, redraw_problem(text, None, RULES), [drawn([(2, 5), (18, 5)], vias=((10, 5),))])
    assert "(start 102.3 55.7) (end 118.3 55.7)" in after and "(at 110.3 55.7)" in after


def test_a_net_is_written_under_the_name_the_file_has() -> None:
    text = board(smd("PB0{slash}MOSI", 2, 5), smd("PB0{slash}MOSI", 18, 5))
    before = redraw_problem(text, None, RULES)
    assert before.nets[0].name == "PB0/MOSI"
    assert '(layer "F.Cu") (net "PB0{slash}MOSI")' in with_ways(text, before, [drawn([(2, 5), (18, 5)])])


def test_the_class_of_a_net_is_found_by_the_name_the_file_has() -> None:
    pro = project({"name": "Bus", "track_width": 0.9}, patterns={"PB0{slash}MOSI": "Bus"})
    assert problem(smd("PB0{slash}MOSI", 2, 5), smd("PB0{slash}MOSI", 18, 5), pro=pro).nets[0].width == 0.9


def test_a_net_without_a_way_gets_nothing() -> None:
    text = board(*A)
    assert with_ways(text, redraw_problem(text, None, RULES), [NO_WAY]) == insert_items(text, [])


def test_a_piece_without_length_is_not_written() -> None:
    text = board(*A)
    after = with_ways(text, redraw_problem(text, None, RULES), [drawn([(2, 5), (2, 5.0000001), (18, 5)])])
    assert len(read_board(after).tracks) == 1


def test_every_net_needs_an_answer() -> None:
    text = board(*A)
    with pytest.raises(ValueError, match="shorter"):
        with_ways(text, redraw_problem(text, None, RULES), [])


#: A pad of another net whose upper side is at y = 4, over the middle of the straight way of A at y = 5.
FOREIGN = smd("B", 10, 3, size=(2, 2))


@pytest.mark.parametrize(
    ("item", "way"),
    [
        (FOREIGN, drawn([(2, 5), (9, 4.34), (18, 5)])),
        (FOREIGN, drawn([(2, 5)], vias=((10, 4.49),))),
        (keepout("tracks", box=(9, 2, 11, 4)), drawn([(2, 5), (10, 4.15), (18, 5)])),
        (keepout("vias", box=(9, 2, 11, 4)), drawn([(2, 5)], vias=((10, 4.3),))),
        (screw(10, 1), drawn([(2, 5), (10, 4.5), (18, 5)])),
        (via("GND", 10, 5), drawn([(2, 5), (18, 5)], layer=BACK)),
        (edge(9, 4, 11, 6), drawn([(2, 5), (18, 5)])),
    ],
    ids=[
        "track at a pad",
        "via at a pad",
        "track in a keep-out",
        "via in a keep-out",
        "screw",
        "standing via",
        "cut-out",
    ],
)
def test_a_line_nearer_than_the_clearance_is_refused_by_net_and_place(item: str, way: Way) -> None:
    text = board(*A, item)
    with pytest.raises(RedrawError, match=r"net A (at|from) \d+, \d") as error:
        with_ways(text, redraw_problem(text, None, RULES), [way])
    assert error.value.reason is RedrawReason.TOO_NEAR


@pytest.mark.parametrize(
    ("item", "way"),
    [
        (FOREIGN, drawn([(2, 5), (9, 4.35), (18, 4.35)])),
        (FOREIGN, drawn([(2, 5)], vias=((10, 4.5),))),
        (keepout("vias", box=(9, 2, 11, 6)), drawn([(2, 5), (18, 5)])),
        (keepout("tracks", box=(9, 2, 11, 6)), drawn([(2, 5)], vias=((10, 5),))),
        (smd("A", 10, 5), drawn([(2, 5), (18, 5)])),
        (FOREIGN, drawn([(2, 5), (10, 3)], layer=BACK)),
    ],
    ids=["track", "via", "track over a via keep-out", "via in a track keep-out", "own pad", "the other side"],
)
def test_a_line_that_keeps_the_clearance_is_written(item: str, way: Way) -> None:
    text = board(*A, item)
    after = read_board(with_ways(text, redraw_problem(text, None, RULES), [way]))
    assert after.tracks or after.vias


def test_a_new_hole_too_near_to_a_hole_of_its_own_net_is_refused() -> None:
    text = board(tht("A", 2, 5, size=(1, 1)), tht("A", 18, 5, size=(1, 1)))
    before = redraw_problem(text, project(rules={"min_hole_to_hole": 0.9}), RULES)
    near, enough = (2 + 0.4 + gap + 0.15 for gap in (0.89, 0.9))
    with pytest.raises(RedrawError) as error:
        with_ways(text, before, [drawn([(2, 5)], vias=((near, 5),))])
    assert error.value.reason is RedrawReason.TOO_NEAR
    assert with_ways(text, before, [drawn([(2, 5)], vias=((enough, 5),))]).count("(via ") == 1


def test_two_new_holes_of_one_net_keep_the_gap_between_two_holes_and_no_more() -> None:
    text = board(*A)
    # a hole asks more of foreign copper than of the hole beside it; its own net's copper is not foreign
    before = redraw_problem(text, project(rules={"min_hole_to_hole": 0.6, "min_hole_clearance": 0.5}), RULES)
    near, enough = (8 + 0.3 + gap for gap in (0.59, 0.6))
    with pytest.raises(RedrawError, match=r"net A at 8\.89, 5") as error:
        with_ways(text, before, [drawn([(2, 5)], vias=((8, 5), (near, 5)))])
    assert error.value.reason is RedrawReason.TOO_NEAR
    assert with_ways(text, before, [drawn([(2, 5)], vias=((8, 5), (enough, 5)))]).count("(via ") == 2


def test_a_via_whose_hole_needs_more_than_its_copper_keeps_that_from_foreign_copper() -> None:
    text = board(*A, FOREIGN)
    before = redraw_problem(text, project(rules={"min_hole_clearance": 0.5}), RULES)
    with pytest.raises(RedrawError, match=r"net A at 10, 4\.64") as error:
        with_ways(text, before, [drawn([(2, 5)], vias=((10, 4.64),))])
    assert error.value.reason is RedrawReason.TOO_NEAR
    assert "(via " in with_ways(text, before, [drawn([(2, 5)], vias=((10, 4.65),))])


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (drawn([(2, 5), (18, 5)]), drawn([(2, 5.49), (18, 5.49)])),
        (drawn([(2, 5), (18, 5)]), drawn([(2, 9)], vias=((10, 5.64),))),
        (drawn([(2, 5)], vias=((10, 5.64),)), drawn([(2, 5), (18, 5)], layer=BACK)),
        (drawn([(2, 5)], vias=((10, 5.79),)), drawn([(2, 9)], vias=((10, 5),))),
    ],
    ids=["two tracks", "a via at a track", "a track at a via", "two vias"],
)
def test_two_new_nets_that_come_too_near_are_refused(first: Way, second: Way) -> None:
    text = board(*A, smd("B", 2, 9), smd("B", 18, 9))
    with pytest.raises(RedrawError, match="net B") as error:
        with_ways(text, redraw_problem(text, None, RULES), [first, second])
    assert error.value.reason is RedrawReason.TOO_NEAR


@pytest.mark.parametrize("to", [(25.0, 5.0), (math.nan, 5.0)])
def test_a_line_that_leaves_the_board_is_refused(to: XY) -> None:
    text = board(*A)
    with pytest.raises(RedrawError, match="net A") as error:
        with_ways(text, redraw_problem(text, None, RULES), [drawn([(2, 5), to])])
    assert error.value.reason is RedrawReason.OFF_BOARD


# --- copper that stays

LOCKED = track("A", (8, 5), (12, 5), width=0.5)[:-1] + " (locked yes))"


def rows(given: EngineInput, net: int = 0) -> list[tuple[object, ...]]:
    return list(cast("tuple[tuple[object, ...], ...]", given.nets[net][3]))


def test_both_ends_of_a_kept_track_are_terminals_of_one_group_on_its_layer() -> None:
    given = problem(*A, LOCKED.replace("F.Cu", "B.Cu")).engine_input
    assert rows(given)[2:] == [(8, 5, False, True, 2), (12, 5, False, True, 2)]
    assert [row[4] for row in rows(given)[:2]] == [0, 1]


def test_a_kept_track_and_the_pads_it_touches_are_one_group_and_a_via_ends_tracks_on_both_sides() -> None:
    end = track("A", (2, 5), (8, 5))[:-1] + " (locked yes))"
    hole = via("A", 8, 5)[:-1] + " (locked yes))"
    drawn_net = problem(*A, end, hole).nets[0]
    given = problem(*A, end, hole).engine_input
    assert rows(given) == [
        (2, 5, True, False, 0),
        (18, 5, True, False, 1),
        (2, 5, True, False, 0),
        (8, 5, True, False, 0),
        (8, 5, True, True, 0),
    ]
    assert not drawn_net.is_joined


def test_copper_that_goes_joins_nothing() -> None:
    assert [row[4] for row in rows(problem(*A, track("A", (2, 5), (18, 5))).engine_input)] == [0, 1]


def test_two_pads_of_a_net_that_touch_are_one_group() -> None:
    asked = problem(*A, smd("A", 2.8, 5))
    assert [row[4] for row in rows(asked.engine_input)] == [0, 1, 0]


def test_a_net_the_kept_copper_joins_as_a_whole_is_told() -> None:
    whole = track("A", (2, 5), (18, 5))[:-1] + " (locked yes))"
    asked = problem(*A, whole, smd("B", 2, 8), smd("B", 18, 8))
    assert [(net.name, net.is_joined) for net in asked.nets] == [("A", True), ("B", False)]


def test_a_net_is_drawn_when_it_is_asked_for_and_the_others_stand() -> None:
    old = track("B", (2, 8), (18, 8))
    asked = redraw_problem(board(*A, smd("B", 2, 8), smd("B", 18, 8), old), None, RULES, RedrawRequest(nets=("A",)))
    assert [net.name for net in asked.nets] == ["A"]
    assert track_room(asked.engine_input, (10, 7), FRONT) == pytest.approx(1 - 0.125 - 0.2)


def test_kept_copper_bars_other_nets_by_its_own_width_and_not_its_own() -> None:
    asked = problem(*A, smd("B", 2, 8), smd("B", 18, 8), LOCKED, A=1.0)
    given = asked.engine_input
    assert track_room(given, (10, 6), FRONT, net=1) == pytest.approx(1 - 0.25 - 0.2)
    assert track_room(given, (10, 5), FRONT, net=0) > 1
    assert (asked.nets[0].width, asked.kept.kept[0].view) == (1.0, read_board(board(LOCKED)).tracks[0])


def test_the_free_copper_of_a_ground_poured_on_both_sides_stands_no_more() -> None:
    free = (via("GND", 10, 5), track("GND", (5, 6), (15, 6)))
    given = problem(*A, pour("GND"), pour("GND", layer="B.Cu"), *free).engine_input
    assert track_room(given, (10, 5), FRONT) > 1


def test_a_ground_via_nearer_to_a_hole_than_the_project_allows_does_not_stay_in_its_pad() -> None:
    poured = (*A, pour("GND"), pour("GND", layer="B.Cu"), tht("GND", 10, 5, size=(6, 6), drill="3"))
    near = via("GND", 11.9, 5).replace("(via ", '(via (uuid "near") ', 1)
    wide = project(rules={"min_hole_to_hole": 0.5})
    assert len(problem(*poured, near).kept.taken) == 0
    assert len(problem(*poured, near, pro=wide).kept.taken) == 1


def test_the_answer_is_measured_against_kept_copper_too() -> None:
    text = board(*A, smd("B", 2, 8), smd("B", 18, 8), LOCKED)
    asked = redraw_problem(text, None, RULES)
    own = drawn([(2, 5), (8, 5)])
    with pytest.raises(RedrawError, match=r"net B .* from net A") as error:
        with_ways(asked.kept.text, asked, [own, drawn([(2, 8), (10, 5.5)])])
    assert error.value.reason is RedrawReason.TOO_NEAR
    assert LOCKED in with_ways(asked.kept.text, asked, [own, NO_WAY])


def test_a_board_with_other_copper_than_what_stays_does_not_take_the_answer() -> None:
    text = board(*A, LOCKED, track("A", (2, 5), (8, 5)))
    asked = redraw_problem(text, None, RULES)
    for other in (text, board(*A)):
        with pytest.raises(RedrawError, match="that stay") as error:
            with_ways(other, asked, [NO_WAY])
        assert error.value.reason is RedrawReason.OTHER_COPPER


def test_kept_copper_that_reaches_off_the_board_is_refused_by_net_and_place() -> None:
    assert "net A at 25, 5" in refused(RedrawReason.OFF_BOARD, *A, LOCKED.replace("12 5", "25 5"))
    assert "net A at 5, 12" in refused(RedrawReason.OFF_BOARD, *A, via("A", 5, 12)[:-1] + " (locked yes))")


# --- ground ways, and room at pads

#: Three pads of a ground poured on both sides, the third across the board from the others.
PADS = (smd("GND", 5, 2), smd("GND", 8, 2), smd("GND", 5, 8))
POURED = (*A, *PADS, pour("GND"), pour("GND", layer="B.Cu"))
FIRST, SECOND, THIRD = (BoardPad(f"R{x}_{y}", "1", Point(float(x), float(y))) for x, y in ((5, 2), (8, 2), (5, 8)))
CLASSES = project({"name": "Default", "track_width": 0.4, "via_diameter": 0.7, "via_drill": 0.35})


def linked(*items: str, **groups: int) -> RedrawProblem:
    """The board with ``items``, the ground pads in the groups given."""
    pads = {"first": FIRST, "second": SECOND, "third": THIRD}
    links = {"GND": {pads[name]: group for name, group in groups.items()}}
    return redraw_problem(board(*POURED, *items), CLASSES, RULES, RedrawRequest(links=links))


def test_a_ground_whose_pads_fall_apart_is_drawn_between_their_groups_at_its_class_s_width() -> None:
    old = (track("GND", (5, 2), (5, 8), width=1.5), via("GND", 12, 8, size=1.2, drill=0.6))
    given = linked(*old, first=7, second=7, third=3)
    assert [net.name for net in given.nets] == ["A", "GND"]
    ground = given.nets[1]
    assert (ground.width, ground.via) == (0.4, ViaSize(0.7, 0.35))
    groups = {(one.at.x, one.at.y): one.group for one in ground.terminals}
    assert groups[5, 2] == groups[8, 2] != groups[5, 8]
    # its own pads bar the others only
    assert (
        track_room(given.engine_input, (5, 2.6), FRONT, net=0)
        < 0
        < track_room(given.engine_input, (5, 2.6), FRONT, net=1)
    )


def test_ground_copper_that_stays_is_joined_as_its_pads_are_and_asks_for_no_way_of_its_own() -> None:
    at_a_pad = track("GND", (5, 8), (9, 8)).replace("(segment ", "(segment (locked yes) ")
    alone = via("GND", 14, 2).replace("(via ", "(via (locked yes) ")
    ground = linked(at_a_pad, alone, first=0, second=0, third=1).nets[1]
    groups = {(one.at.x, one.at.y): one.group for one in ground.terminals}
    assert groups[9, 8] == groups[5, 8]
    assert (14, 2) not in groups  # the pour joins it, or nothing asks for it
    assert len(set(groups.values())) == 2


def test_a_width_wanted_for_a_ground_holds_for_its_ways() -> None:
    request = RedrawRequest(widths={"GND": 0.9}, links={"GND": {FIRST: 0, SECOND: 0, THIRD: 1}})
    assert redraw_problem(board(*POURED), CLASSES, RULES, request).nets[1].width == 0.9


def test_a_way_between_ground_pads_is_not_below_the_board_s_least_track_width_either() -> None:
    request = RedrawRequest(links={"GND": {FIRST: 0, SECOND: 0, THIRD: 1}})
    given = redraw_problem(board(*POURED), project(THIN, rules=LEAST), RULES, request)
    assert [(net.name, net.width) for net in given.nets] == [("A", 0.35), ("GND", 0.35)]


def test_a_pad_that_needs_room_keeps_every_other_net_further_off() -> None:
    usual = redraw_problem(board(*POURED), None, RULES).engine_input
    roomy = redraw_problem(board(*POURED), None, RULES, RedrawRequest(room={SECOND: 0.5})).engine_input
    above, other = (8, 4), (5, 4)
    assert track_room(usual, above, FRONT) - track_room(roomy, above, FRONT) == pytest.approx(0.5)
    assert track_room(usual, other, FRONT) == track_room(roomy, other, FRONT)


@pytest.mark.parametrize("off", [1e-6, -1e-6])
def test_a_pad_a_save_moved_by_a_nanometre_is_the_same_one_for_its_way_and_its_room(off: float) -> None:
    """The asks are read from the board KiCad saved, the problem from the one before the save."""

    def saved(pad: BoardPad, by: float) -> BoardPad:
        return replace(pad, at=Point(pad.at.x + by, pad.at.y - by))

    asked = {FIRST: 0, SECOND: 0, THIRD: 1}
    given, moved = (
        redraw_problem(
            board(*POURED),
            CLASSES,
            RULES,
            RedrawRequest(
                links={"GND": {saved(pad, by): group for pad, group in asked.items()}}, room={saved(SECOND, by): 0.5}
            ),
        )
        for by in (0.0, off)
    )
    assert moved.nets == given.nets
    assert moved.engine_input == given.engine_input


def test_of_two_pads_of_one_number_the_room_goes_to_the_one_that_lies_there() -> None:
    twin = smd("GND", 8, 2)[:-1] + ' (pad "1" smd rect (at 6 0) (size 1 1) (layers "F.Cu") (net "GND")))'
    ground = (*A, twin, pour("GND"), pour("GND", layer="B.Cu"))
    usual, roomy = (
        redraw_problem(board(*ground), None, RULES, RedrawRequest(room=room)).engine_input
        for room in ({}, {replace(SECOND, at=Point(14 + 1e-6, 2)): 0.5})
    )
    assert track_room(usual, (14, 4), FRONT) - track_room(roomy, (14, 4), FRONT) == pytest.approx(0.5)
    assert track_room(usual, (8, 4), FRONT) == track_room(roomy, (8, 4), FRONT)


# --- the whole way: a real board, the engine, the board again, KiCad

THT = Path(__file__).parent / "fixtures" / "pwm_attiny_tht" / "pwm_attiny_tht.kicad_pcb"
#: A track of SRC_V, 8 mm long, both its ends away from every pad.
MIDDLE = "9c298b08-ad8a-495c-9742-29cb42dce884"
#: Its supply nets have no way at the 2.0 mm most of their length has.
SUPPLY = {"+5V": 1.05, "VIN": 1.55, "VIN_FUSED": 1.85, "VIN_RAW": 1.85}


@pytest.mark.krt
@pytest.mark.kicad
@pytest.mark.skipif(bool(cargo_missing()), reason=f"KiCadRoutingTools cannot be built: {cargo_missing()}")
@pytest.mark.skipif(not HAVE_KICAD_CLI, reason="kicad-cli missing")
def test_a_real_board_drawn_round_a_locked_track_has_no_drc_error_and_no_drawn_net_open(
    krt: KrtSettings, tmp_path: Path
) -> None:
    pro = THT.with_suffix(".kicad_pro").read_text(encoding="utf-8")
    text = lock_copper(THT.read_text(encoding="utf-8"), [MIDDLE])
    asked = redraw_problem(text, pro, replace(RULES, fine_cells=1, starts=(18.0,)), RedrawRequest(widths=SUPPLY))
    answer, _peak = call(provision(krt).installation, "calm_draw", *asked.engine_input)
    ways, touching, *_ = cast("tuple[list[list[object]], list[object], int, list[str]]", answer)
    assert ([way[0] for way in ways], touching) == ([True] * 20, [])
    ends = [terminal.group for net in asked.nets if net.name == "SRC_V" for terminal in net.terminals]
    assert ends.count(ends[-1]) == 2  # the locked track touches no pad: its two ends are a group of their own

    path = tmp_path / THT.name
    path.write_text(with_ways(asked.kept.text, asked, [_way(way) for way in ways]), encoding="utf-8")
    for suffix in (".kicad_pro", ".kicad_dru"):
        path.with_suffix(suffix).write_bytes(THT.with_suffix(suffix).read_bytes())
    report = drc(path, schematic_parity=False, refill_zones=True)
    assert [found for found in report.violations if found.severity.value == "error"] == []
    # a ground pad the pour does not reach gets its way in a later step
    named = [item.description for found in report.unconnected_items for item in found.items]
    assert all("[GND" in one for one in named), named
    after = path.read_text(encoding="utf-8")
    # one short track of the fixture's ground is locked
    assert {track.net for track in read_board(after).tracks} == {"GNDD", *(net.name for net in asked.nets)}
    assert _written(after, MIDDLE) == _written(text, MIDDLE)


def _written(text: str, uuid: str) -> str:
    """The track of that UUID as the board has it."""
    return next(
        text[i.start : i.end] for i in spans(text).items if i.is_list and i.head == "segment" and item_id(i) == uuid
    )


def _way(row: list[object]) -> Way:
    return Way(*cast("tuple[bool, float, list[tuple[int, list[XY]]], list[XY]]", tuple(row)))
